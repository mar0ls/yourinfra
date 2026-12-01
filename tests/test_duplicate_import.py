from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Address, Device


class ImportWithDuplicateAddresses(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user('importer')
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(user)
        Device.objects.create(asset_id='LAB-01', name='Holder').addresses.create(ip='192.0.2.5')

    def preview(self, source):
        return self.client.post('/import/', {'csv': BytesIO(source.encode())})

    def test_the_preview_names_the_holder_and_approval_needs_confirmation(self):
        preview = self.preview('asset_id,name,ip\nLAB-02,Second,192.0.2.5\n')
        self.assertContains(preview, 'Holder [LAB-01]')
        self.assertContains(preview, 'name="allow_duplicate"')
        refused = self.client.post('/import/', {'approval': preview.context['approval']})
        self.assertContains(refused, 'Nothing was imported', status_code=409)
        self.assertEqual(Device.objects.count(), 1)
        accepted = self.client.post('/import/', {'approval': refused.context['approval'], 'allow_duplicate': 'on'})
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(Address.objects.filter(ip='192.0.2.5').count(), 2)

    def test_two_rows_with_one_ip_are_flagged(self):
        preview = self.preview('asset_id,name,ip\nLAB-02,Second,192.0.2.9\nLAB-03,Third,192.0.2.9\n')
        self.assertContains(preview, 'row for LAB-02 in this file')
        self.assertEqual(preview.context['rows'][0]['shared_with'], [])

    def test_an_address_taken_after_the_preview_stops_the_import(self):
        preview = self.preview('asset_id,name,ip\nLAB-02,Second,192.0.2.9\n')
        Device.objects.get(asset_id='LAB-01').addresses.create(ip='192.0.2.9')
        response = self.client.post('/import/', {'approval': preview.context['approval']})
        self.assertContains(response, 'Conflict while saving', status_code=409)
        self.assertEqual(Device.objects.count(), 1)

    def test_a_device_keeping_its_own_ip_is_not_flagged(self):
        preview = self.preview('asset_id,name,ip\nLAB-01,Holder,192.0.2.5\n')
        self.assertFalse(preview.context['needs_confirmation'])
