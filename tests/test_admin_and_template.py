from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.importer import parse_csv
from infra.models import Device
from infra.views import IMPORT_TEMPLATE


class ImportTemplate(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser('operator'))

    def test_the_shipped_template_imports_as_it_is(self):
        preview = self.client.post('/import/', {'csv': BytesIO(IMPORT_TEMPLATE.read_bytes())})
        self.assertEqual(preview.status_code, 200)
        self.assertFalse(preview.context['needs_confirmation'])
        rows = len(preview.context['rows'])
        self.assertEqual(self.client.post('/import/', {'approval': preview.context['approval']}).status_code, 302)
        self.assertEqual(Device.objects.count(), rows)

    def test_the_template_uses_only_documentation_addresses(self):
        for row in parse_csv(BytesIO(IMPORT_TEMPLATE.read_bytes())):
            self.assertTrue(not row['ip'] or row['ip'].startswith('192.0.2.'), row['ip'])

    def test_download_is_an_attachment_and_needs_a_sign_in(self):
        response = self.client.get('/import/template.csv')
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertEqual(response.content, IMPORT_TEMPLATE.read_bytes())
        self.assertContains(self.client.get('/import/'), '/import/template.csv')
        self.client.logout()
        self.assertEqual(self.client.get('/import/template.csv').status_code, 302)

    def test_a_semicolon_file_from_a_spreadsheet_is_read(self):
        rows = parse_csv(BytesIO('\ufeffasset_id;name;location\r\nA-1;Ruter;Piwnica, regał\r\n'.encode()))
        self.assertEqual(rows, [{'asset_id': 'A-1', 'name': 'Ruter', 'location': 'Piwnica, regał'}])

    def test_a_semicolon_inside_a_comma_file_stays_in_the_value(self):
        rows = parse_csv(BytesIO(b'asset_id,name\nA-1,one; two\n'))
        self.assertEqual(rows[0]['name'], 'one; two')


class Administration(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('operator')
        self.client.force_login(self.user)

    def test_the_index_groups_records_and_leads_back_to_the_app(self):
        response = self.client.get('/admin/')
        for text in ('People and access', 'Removing records', 'Also editable in the application', 'Back to the app'):
            self.assertContains(response, text)
        self.assertNotContains(response, 'Other records')

    def test_only_permitted_records_are_listed(self):
        staff = get_user_model().objects.create_user('helper', is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename='view_rack', content_type__app_label='infra'))
        self.client.force_login(staff)
        response = self.client.get('/admin/')
        self.assertContains(response, '/admin/infra/rack/')
        self.assertNotContains(response, '/admin/auth/user/')
        self.assertNotContains(response, 'People and access')

    def test_every_listed_page_renders_with_readable_labels(self):
        device = Device.objects.create(asset_id='A', name='A')
        for url in ('/admin/auth/user/', '/admin/infra/device/', f'/admin/infra/device/{device.pk}/change/',
                    '/admin/infra/rack/add/', '/admin/infra/subnet/', '/admin/password_change/'):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'infra/admin-theme.css')
                self.assertNotContains(response, 'Addresss')
        self.assertContains(self.client.get(f'/admin/infra/device/{device.pk}/change/'), 'Lowest U')
