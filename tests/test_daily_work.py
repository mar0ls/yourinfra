"""Removing records, export, API tokens, port ranges, notes and moving a device from the rack view."""
import csv
import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from infra.importer import apply_csv, parse_csv, plan_csv
from infra.models import (Address, ApiToken, AuditEntry, Change, Device, NetworkLink, NetworkPort, Observation,
                          Rack, Service)

User = get_user_model()
PASSWORD = 'correct-password-123'


def perms(*codenames):
    return Permission.objects.filter(codename__in=codenames)


class RemovingRecords(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password=PASSWORD)
        self.client.force_login(self.admin)
        self.rack = Rack.objects.create(name='R1', location='Lab', units=10)
        self.server = Device.objects.create(asset_id='SRV-1', name='server', rack=self.rack, start_u=1)
        self.switch = Device.objects.create(asset_id='SW-1', name='switch')
        self.server.addresses.create(ip='192.0.2.10')
        a = NetworkPort.objects.create(device=self.server, name='eno1')
        b = NetworkPort.objects.create(device=self.switch, name='ge1')
        NetworkLink.objects.create(port_a=a, port_b=b)
        service = Service.objects.create(device=self.server, name='ssh', uptime_id=1)
        Observation.objects.create(service=service, timestamp=timezone.now(), up=True, latency_ms=1)
        Change.objects.create(device=self.server, actor=self.admin, before='a', after='b')

    def confirm(self, url):
        return self.client.post(url, {'state': self.client.get(url).context['state']})

    def test_a_device_with_history_cables_and_services_can_be_removed(self):
        page = self.client.get(f'/devices/{self.server.pk}/delete/')
        self.assertContains(page, '1 cable, also from the other device')
        self.assertContains(page, '1 timeline entry')
        self.assertRedirects(self.confirm(f'/devices/{self.server.pk}/delete/'), '/devices/')
        self.assertFalse(Device.objects.filter(pk=self.server.pk).exists())
        self.assertFalse(NetworkLink.objects.exists())
        self.assertFalse(Address.objects.exists())
        self.assertEqual(list(NetworkPort.objects.values_list('name', flat=True)), ['ge1'])
        self.assertTrue(Change.objects.filter(device=self.switch, after__startswith='Cable removed').exists())
        self.assertTrue(AuditEntry.objects.filter(kind='device', action='removed', label__contains='SRV-1').exists())

    def test_a_stale_confirmation_removes_nothing(self):
        url = f'/devices/{self.server.pk}/delete/'
        state = self.client.get(url).context['state']
        self.server.addresses.create(ip='192.0.2.11')
        self.assertEqual(self.client.post(url, {'state': state}).status_code, 409)
        self.assertTrue(Device.objects.filter(pk=self.server.pk).exists())

    def test_removing_needs_the_permissions_for_everything_that_goes(self):
        user = User.objects.create_user('op', password=PASSWORD)
        user.user_permissions.set(perms('view_device', 'delete_device'))
        self.client.force_login(user)
        self.assertEqual(self.client.get(f'/devices/{self.server.pk}/delete/').status_code, 403)
        self.assertEqual(self.client.get(f'/devices/{self.switch.pk}/delete/').status_code, 403)
        lone = Device.objects.create(asset_id='LONE', name='lone')
        self.assertEqual(self.client.get(f'/devices/{lone.pk}/delete/').status_code, 200)

    def test_only_an_empty_rack_is_removed(self):
        url = f'/racks/{self.rack.pk}/delete/'
        self.assertContains(self.client.get(url), 'still in this rack')
        self.assertEqual(self.confirm(url).status_code, 409)
        self.server.rack, self.server.start_u = None, None
        self.server.save()
        self.assertRedirects(self.confirm(url), '/racks/')
        self.assertFalse(Rack.objects.exists())


class Export(TestCase):
    def setUp(self):
        rack = Rack.objects.create(name='R1', location='Lab', units=10)
        self.device = Device.objects.create(asset_id='SRV-1', name='=HYPERLINK("http://x")', rack=rack, start_u=3,
                                            warranty_until='2027-01-31', notes='line one\nline two')
        self.device.addresses.create(ip='192.0.2.10', mac='aa:bb:cc:dd:ee:ff')

    def test_csv_download_round_trips_and_is_safe_in_a_spreadsheet(self):
        admin = User.objects.create_superuser('admin', password=PASSWORD)
        self.client.force_login(admin)
        response = self.client.get('/export/', {'format': 'csv'})
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        payload = response.content.decode('utf-8-sig')
        rows = list(csv.DictReader(io.StringIO(payload)))
        self.assertEqual(rows[0]['name'], '\'=HYPERLINK("http://x")')
        self.assertEqual((rows[0]['rack'], rows[0]['start_u'], rows[0]['mac']), ('Lab / R1', '3', 'aa:bb:cc:dd:ee:ff'))
        Device.objects.all().delete()
        imported = parse_csv(io.BytesIO(response.content))
        apply_csv(imported, plan_csv(imported))
        device = Device.objects.get()
        self.assertEqual((device.name, device.start_u, str(device.warranty_until)),
                         ('=HYPERLINK("http://x")', 3, '2027-01-31'))
        self.assertEqual(device.notes, 'line one\nline two')
        self.assertEqual(device.addresses.get().mac, 'aa:bb:cc:dd:ee:ff')

    def test_json_needs_every_view_permission(self):
        reader = User.objects.create_user('sam', password=PASSWORD)
        reader.user_permissions.set(perms('view_device'))
        self.client.force_login(reader)
        self.assertNotContains(self.client.get('/export/'), 'Download JSON')
        self.assertEqual(self.client.get('/export/', {'format': 'json'}).status_code, 400)
        self.assertEqual(self.client.get('/export/', {'format': 'csv'}).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get('/export/', {'format': 'csv'}).status_code, 302)


class ApiTokens(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('alex', password=PASSWORD)
        self.user.user_permissions.set(perms('view_device', 'add_apitoken'))
        self.client.force_login(self.user)

    def test_a_token_is_shown_once_and_works(self):
        response = self.client.post('/tokens/', {'action': 'issue', 'name': 'sync', 'lifetime': '30',
                                                 'password': PASSWORD})
        raw = response.context['issued']
        token = ApiToken.objects.get(user=self.user)
        self.assertAlmostEqual(token.expires, timezone.now() + timedelta(days=30), delta=timedelta(minutes=1))
        self.assertEqual(self.client.get('/api/v1/token/', HTTP_AUTHORIZATION=f'Token {raw}').status_code, 200)
        self.assertNotContains(self.client.get('/tokens/'), raw)

    def test_the_password_is_asked_for(self):
        response = self.client.post('/tokens/', {'action': 'issue', 'name': 'sync', 'lifetime': '30',
                                                 'password': 'wrong'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ApiToken.objects.exists())

    def test_without_the_permission_nothing_is_issued(self):
        self.user.user_permissions.remove(*perms('add_apitoken'))
        self.client.post('/tokens/', {'action': 'issue', 'name': 'sync', 'lifetime': '30', 'password': PASSWORD})
        self.assertFalse(ApiToken.objects.exists())

    def test_only_own_tokens_are_revoked(self):
        other = User.objects.create_user('other')
        ApiToken.issue(other, name='theirs')
        ApiToken.issue(self.user, name='mine')
        for token in ApiToken.objects.all():
            self.client.post('/tokens/', {'action': 'revoke', 'token': token.pk})
        self.assertEqual(list(ApiToken.objects.values_list('name', flat=True)), ['theirs'])


class CsvColumns(TestCase):
    def setUp(self):
        self.rack = Rack.objects.create(name='R1', location='Lab', units=10)

    def parse(self, text):
        return parse_csv(io.BytesIO(text.encode()))

    def test_placement_warranty_and_mac_are_imported(self):
        rows = self.parse('asset_id,name,rack,start_u,height_u,face,warranty_until,mac\n'
                          'A-1,a,R1,4,2,front,31.12.2027,AABB.CCDD.EEFF\n')
        apply_csv(rows, plan_csv(rows))
        device = Device.objects.get()
        self.assertEqual((device.rack, device.start_u, device.height_u, device.face), (self.rack, 4, 2, 'front'))
        self.assertEqual(str(device.warranty_until), '2027-12-31')
        self.assertEqual(device.addresses.get().mac, 'aa:bb:cc:dd:ee:ff')

    def test_unknown_rack_and_collisions_are_reported(self):
        Device.objects.create(asset_id='OLD', name='old', rack=self.rack, start_u=4)
        with self.assertRaisesRegex(ValueError, 'rack "R9": No rack has this name'):
            self.parse('asset_id,name,rack,start_u\nA-1,a,R9,1\n')
        with self.assertRaisesRegex(ValueError, 'Collides with old'):
            self.parse('asset_id,name,rack,start_u\nA-1,a,Lab / R1,4\n')
        rows = self.parse('asset_id,name,rack,start_u\nA-1,a,R1,1\nA-2,b,R1,1\n')
        with self.assertRaisesMessage(Exception, 'A-2: Collides with a'):
            apply_csv(rows, plan_csv(rows))
        self.assertFalse(Device.objects.filter(asset_id='A-1').exists())

    def test_reimporting_a_placed_device_is_not_a_collision_with_itself(self):
        Device.objects.create(asset_id='A-1', name='a', rack=self.rack, start_u=4)
        plan = plan_csv(self.parse('asset_id,name,rack,start_u\nA-1,a,R1,4\n'))
        self.assertEqual(plan[0]['action'], 'skip')

    def test_an_unplaced_device_is_placed_and_a_placed_one_kept(self):
        Device.objects.create(asset_id='A-1', name='a')
        Device.objects.create(asset_id='A-2', name='b', rack=self.rack, start_u=8)
        rows = self.parse('asset_id,name,rack,start_u\nA-1,a,R1,1\nA-2,b,R1,2\n')
        plan = plan_csv(rows)
        self.assertEqual(plan[0]['shown'], [['rack', 'Lab / R1'], ['start_u', 1]])
        self.assertEqual(plan[1]['kept'], ['start_u'])
        apply_csv(rows, plan)
        self.assertEqual(Device.objects.get(asset_id='A-1').start_u, 1)
        self.assertEqual(Device.objects.get(asset_id='A-2').start_u, 8)

    def test_the_import_page_previews_the_new_columns(self):
        self.client.force_login(User.objects.create_superuser('admin', password=PASSWORD))
        upload = SimpleUploadedFile('d.csv', b'asset_id,name,rack,start_u,mac\nA-1,a,R1,2,02:00:00:00:00:01\n')
        response = self.client.post('/import/', {'csv': upload})
        self.assertContains(response, 'Lab / R1')
        self.assertContains(response, '02:00:00:00:00:01')


class Ports(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password=PASSWORD))
        self.switch = Device.objects.create(asset_id='SW-1', name='switch')

    def test_a_range_adds_many_ports(self):
        response = self.client.post(f'/devices/{self.switch.pk}/ports/add/', {'name': 'ether[1-24]'}, follow=True)
        self.assertContains(response, '24 ports added, ether1 to ether24')
        self.assertEqual(NetworkPort.objects.filter(device=self.switch).count(), 24)
        response = self.client.post(f'/devices/{self.switch.pk}/ports/add/', {'name': 'Gi0/[01-03]'}, follow=True)
        self.assertTrue(NetworkPort.objects.filter(name='Gi0/02').exists())

    def test_a_range_refuses_existing_names_and_too_many(self):
        NetworkPort.objects.create(device=self.switch, name='ether3')
        self.assertContains(self.client.post(f'/devices/{self.switch.pk}/ports/add/', {'name': 'ether[1-4]'}),
                            'already has ether3', status_code=400)
        self.assertContains(self.client.post(f'/devices/{self.switch.pk}/ports/add/', {'name': 'p[1-200]'}),
                            'at most 96', status_code=400)
        self.assertEqual(NetworkPort.objects.count(), 1)

    def test_the_form_suggests_ports_of_the_other_device(self):
        NetworkPort.objects.create(device=self.switch, name='ether7')
        server = Device.objects.create(asset_id='SRV-1', name='server')
        response = self.client.get(f'/devices/{server.pk}/ports/add/')
        self.assertContains(response, 'id="peer-ports"')
        self.assertContains(response, 'ether7')


class NotesAndPlacing(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password=PASSWORD))
        self.rack = Rack.objects.create(name='R1', location='Lab', units=6)
        self.device = Device.objects.create(asset_id='SRV-1', name='server', notes='old', height_u=2,
                                            rack=self.rack, start_u=1)

    def test_a_note_is_appended_with_date_and_name(self):
        self.client.post(f'/devices/{self.device.pk}/note/', {'note': 'Fan  replaced'})
        self.device.refresh_from_db()
        lines = self.device.notes.splitlines()
        self.assertEqual(lines[0], 'old')
        self.assertTrue(lines[1].endswith('admin: Fan replaced'))
        self.assertTrue(Change.objects.filter(after='Note added').exists())

    def test_the_rack_view_offers_only_units_where_the_device_fits(self):
        Device.objects.create(asset_id='B', name='blocker', rack=self.rack, start_u=4)
        response = self.client.get(f'/racks/{self.rack.pk}/', {'place': self.device.pk})
        offered = [unit for unit in range(1, 7) if f'start_u={unit}&amp;' in response.content.decode()]
        self.assertEqual(offered, [5])  # 1 and 2 show the device itself; 3 would reach the blocker
        form = self.client.get(f'/devices/{self.device.pk}/edit/', {'rack': self.rack.pk, 'start_u': 5,
                                                                   'face': 'both'})
        self.assertContains(form, 'The position you picked on the rack view is filled in')
        self.assertEqual(form.context['form']['start_u'].value(), '5')


class AuditFilters(TestCase):
    def test_dates_limit_the_entries_and_devices_are_linked(self):
        self.client.force_login(User.objects.create_superuser('admin', password=PASSWORD))
        device = Device.objects.create(asset_id='SRV-1', name='server')
        AuditEntry.objects.filter(kind='device').update(timestamp=timezone.now() - timedelta(days=10))
        Device.objects.create(asset_id='SRV-2', name='new')
        today = timezone.localdate().isoformat()
        response = self.client.get('/audit/', {'from': today, 'kind': 'device'})
        self.assertContains(response, 'SRV-2')
        self.assertNotContains(response, 'SRV-1')
        response = self.client.get('/audit/', {'to': (timezone.localdate() - timedelta(days=5)).isoformat()})
        self.assertContains(response, f'href="/devices/{device.pk}/"')


class ApiQueries(TestCase):
    def test_unknown_parameters_and_bad_pages_are_refused(self):
        user = User.objects.create_superuser('admin', password=PASSWORD)
        auth = {'HTTP_AUTHORIZATION': f'Token {ApiToken.issue(user, name="t")}'}
        for path in ('/api/v1/devices/?name=x', '/api/v1/racks/?page=abc', '/api/v1/vlans/?page=0',
                     '/api/v1/links/?rack=1'):
            self.assertEqual(self.client.get(path, **auth).status_code, 400, path)
        self.assertEqual(self.client.get('/api/v1/devices/?asset_id=x&page=2', **auth).status_code, 200)


class Scanning(TestCase):
    def test_identifier_fields_offer_the_camera(self):
        self.client.force_login(User.objects.create_superuser('admin', password=PASSWORD))
        response = self.client.get('/devices/add/')
        self.assertContains(response, 'name="serial"')
        self.assertContains(response, 'data-scan', count=5)  # three identifiers, the MAC and its template row
        self.assertIn('camera=(self)', response['Permissions-Policy'])
