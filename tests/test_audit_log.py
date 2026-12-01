from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Address, ApiToken, AuditEntry, Device, Rack, Service, Subnet
from infra.uptime import apply_snapshot


class AuditLog(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('operator', password='correct-password-123')

    def entries(self):
        return list(AuditEntry.objects.order_by('pk').values_list('actor_name', 'source', 'action', 'kind', 'label'))

    def test_a_write_outside_a_request_is_attributed_to_a_command(self):
        device = Device.objects.create(asset_id='A', name='Host')
        Address.objects.create(device=device, ip='192.0.2.1')
        self.assertEqual(self.entries(), [('', 'command', 'created', 'device', 'Host [A]'),
                                          ('', 'command', 'created', 'address', '192.0.2.1 on A')])

    def test_writes_in_the_application_name_the_account(self):
        self.client.force_login(self.user)
        self.client.post('/racks/add/', {'name': 'R', 'location': 'Room', 'units': 10})
        subnet = Subnet.objects.create(cidr='192.0.2.0/24')
        AuditEntry.objects.all().delete()
        rack = Rack.objects.get()
        state = self.client.get(f'/racks/{rack.pk}/edit/').context['state']
        self.client.post(f'/racks/{rack.pk}/edit/', {'name': 'R2', 'location': 'Room', 'units': 10, 'state': state})
        state = self.client.get(f'/ipam/networks/{subnet.pk}/delete/').context['state']
        self.client.post(f'/ipam/networks/{subnet.pk}/delete/', {'state': state})
        self.assertEqual(self.entries(), [('operator', 'web', 'changed', 'rack', 'Room / R2'),
                                          ('operator', 'web', 'removed', 'IP network', '192.0.2.0/24')])

    def test_api_writes_name_the_token_owner(self):
        headers = {'HTTP_AUTHORIZATION': f'Token {ApiToken.issue(self.user, name="t")}'}
        self.client.post('/api/v1/devices/', {'asset_id': 'A', 'name': 'Host'}, content_type='application/json',
                         **headers)
        self.client.post('/api/v1/devices/A/addresses/', {'ip': '192.0.2.1'}, content_type='application/json',
                         **headers)
        self.assertEqual(self.entries()[-2:], [('operator', 'api', 'created', 'device', 'Host [A]'),
                                               ('operator', 'api', 'created', 'address', '192.0.2.1 on A')])

    def test_removing_a_record_with_its_parts_is_recorded_and_outlives_the_account(self):
        device = Device.objects.create(asset_id='A', name='Host')
        Address.objects.create(device=device, ip='192.0.2.1')
        AuditEntry.objects.all().delete()
        self.client.force_login(self.user)
        self.client.post(f'/admin/infra/device/{device.pk}/delete/', {'post': 'yes'})
        self.assertEqual({entry[2:] for entry in self.entries()},
                         {('removed', 'device', 'Host [A]'), ('removed', 'address', '192.0.2.1 on A')})
        self.user.delete()
        self.assertEqual({entry.actor_name for entry in AuditEntry.objects.all()}, {'operator'})

    def test_an_administrator_can_remove_their_own_account_and_its_tokens(self):
        ApiToken.issue(self.user, name='t')
        self.client.force_login(self.user)
        response = self.client.post(f'/admin/auth/user/{self.user.pk}/delete/', {'post': 'yes'})
        self.assertEqual(response.status_code, 302)
        entry = AuditEntry.objects.filter(action='removed').get()
        self.assertEqual((entry.actor, entry.actor_name, entry.kind), (None, 'operator', 'API token'))

    def test_monitor_measurements_are_not_edits(self):
        device = Device.objects.create(asset_id='A', name='Host')
        Service.objects.create(device=device, name='web', uptime_id=1)
        before = AuditEntry.objects.count()
        apply_snapshot([{'monitor': {'id': 1, 'enabled': True}, 'phase': 'up', 'current': None}])
        self.assertEqual(AuditEntry.objects.count(), before)

    def test_the_log_is_read_only_in_administration(self):
        Device.objects.create(asset_id='A', name='Host')
        entry = AuditEntry.objects.get()
        self.client.force_login(self.user)
        self.assertContains(self.client.get('/admin/infra/auditentry/'), 'Host [A]')
        self.assertEqual(self.client.get('/admin/infra/auditentry/add/').status_code, 403)
        self.assertEqual(self.client.post(f'/admin/infra/auditentry/{entry.pk}/delete/', {'post': 'yes'}).status_code,
                         403)


class PasswordChange(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator', password='correct-password-123')
        self.user.user_permissions.set(Permission.objects.filter(codename='view_device'))

    def test_an_operator_without_staff_status_changes_their_own_password(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get('/'), 'href="/password/"')
        response = self.client.post('/password/', {
            'old_password': 'correct-password-123', 'new_password1': 'another-long-phrase-58',
            'new_password2': 'another-long-phrase-58'}, follow=True)
        self.assertContains(response, 'Password changed.')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('another-long-phrase-58'))
        self.assertEqual(self.client.get('/').status_code, 200)  # this session stays signed in

    def test_the_current_password_is_required(self):
        self.client.force_login(self.user)
        self.client.post('/password/', {'old_password': 'wrong', 'new_password1': 'another-long-phrase-58',
                                        'new_password2': 'another-long-phrase-58'})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('correct-password-123'))

    def test_signing_in_is_required(self):
        self.assertEqual(self.client.get('/password/').status_code, 302)
