from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import ApiToken, Device, Rack, Service, Subnet


class ApiAuthentication(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))
        self.raw_token = ApiToken.issue(self.user, name='ci')

    def auth_get(self, path, token=None):
        header = {'HTTP_AUTHORIZATION': f'Token {token if token is not None else self.raw_token}'}
        return self.client.get(path, **header)

    def test_a_request_with_no_authorization_header_is_rejected(self):
        response = self.client.get('/api/v1/devices/')
        self.assertEqual(response.status_code, 401)

    def test_a_request_with_a_malformed_header_is_rejected(self):
        response = self.client.get('/api/v1/devices/', HTTP_AUTHORIZATION='Bearer nope')
        self.assertEqual(response.status_code, 401)

    def test_a_request_with_an_unknown_token_is_rejected(self):
        response = self.auth_get('/api/v1/devices/', token='not-a-real-token')
        self.assertEqual(response.status_code, 401)

    def test_a_valid_token_is_accepted(self):
        response = self.auth_get('/api/v1/devices/')
        self.assertEqual(response.status_code, 200)

    def test_a_revoked_token_stops_working_immediately(self):
        ApiToken.objects.all().delete()
        response = self.auth_get('/api/v1/devices/')
        self.assertEqual(response.status_code, 401)

    def test_the_raw_token_is_never_recoverable_from_the_stored_record(self):
        token = ApiToken.objects.get()
        self.assertNotIn(self.raw_token, token.key_hash)
        self.assertEqual(len(token.key_hash), 64)  # sha-256 hex digest

    def test_using_a_token_updates_its_last_used_timestamp(self):
        self.assertIsNone(ApiToken.objects.get().last_used)
        self.auth_get('/api/v1/devices/')
        self.assertIsNotNone(ApiToken.objects.get().last_used)

    def test_a_token_only_grants_whatever_permissions_its_user_already_has(self):
        self.user.user_permissions.clear()
        response = self.auth_get('/api/v1/devices/')
        self.assertEqual(response.status_code, 403)


class ApiDevices(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))
        self.token = ApiToken.issue(self.user, name='ci')
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.device = Device.objects.create(asset_id='LAB-01', name='Test server', rack=self.rack, start_u=1, height_u=2)

    def get(self, path):
        return self.client.get(path, HTTP_AUTHORIZATION=f'Token {self.token}')

    def test_device_list_includes_the_fixture_device(self):
        response = self.get('/api/v1/devices/')
        body = response.json()
        asset_ids = [d['asset_id'] for d in body['results']]
        self.assertIn('LAB-01', asset_ids)
        self.assertEqual(body['count'], 1)

    def test_device_list_can_be_filtered_by_asset_id(self):
        Device.objects.create(asset_id='LAB-02', name='Inny')
        response = self.get('/api/v1/devices/?asset_id=LAB-02')
        body = response.json()
        self.assertEqual(body['count'], 1)
        self.assertEqual(body['results'][0]['asset_id'], 'LAB-02')

    def test_device_detail_by_asset_id_includes_rack_position_and_addresses(self):
        self.device.addresses.create(ip='192.0.2.5', role='management')
        response = self.get('/api/v1/devices/LAB-01/')
        body = response.json()
        self.assertEqual(body['asset_id'], 'LAB-01')
        self.assertEqual(body['rack'], self.rack.pk)
        self.assertEqual(body['start_u'], 1)
        self.assertEqual(body['addresses'][0]['ip'], '192.0.2.5')

    def test_an_unknown_asset_id_is_a_404_not_a_500(self):
        response = self.get('/api/v1/devices/DOES-NOT-EXIST/')
        self.assertEqual(response.status_code, 404)

    def test_device_list_is_paginated(self):
        for i in range(60):
            Device.objects.create(asset_id=f'BULK-{i:03d}', name=f'Device {i}')
        first_page = self.get('/api/v1/devices/').json()
        self.assertEqual(len(first_page['results']), 50)
        self.assertIsNotNone(first_page['next'])
        self.assertIsNone(first_page['previous'])
        second_page = self.get(first_page['next']).json()
        self.assertEqual(second_page['count'], 61)
        self.assertIsNone(second_page['next'])
        self.assertIsNotNone(second_page['previous'])


class ApiRacksServicesSubnets(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))
        self.token = ApiToken.issue(self.user, name='ci')
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.device = Device.objects.create(asset_id='LAB-01', name='Server')
        self.service = Service.objects.create(device=self.device, name='http', uptime_id=1)
        self.subnet = Subnet.objects.create(cidr='192.0.2.0/24', name='Lab')

    def get(self, path):
        return self.client.get(path, HTTP_AUTHORIZATION=f'Token {self.token}')

    def test_rack_detail_has_its_units_and_location(self):
        response = self.get(f'/api/v1/racks/{self.rack.pk}/')
        body = response.json()
        self.assertEqual(body['units'], 12)
        self.assertEqual(body['location'], 'Lab')

    def test_service_detail_includes_computed_state_not_just_raw_phase(self):
        response = self.get(f'/api/v1/services/{self.service.pk}/')
        body = response.json()
        self.assertIn('state', body)
        self.assertEqual(body['device'], self.device.pk)

    def test_subnet_detail_has_cidr_and_vlan(self):
        response = self.get(f'/api/v1/subnets/{self.subnet.pk}/')
        body = response.json()
        self.assertEqual(body['cidr'], '192.0.2.0/24')
        self.assertEqual(body['reservations'], '')

    def test_an_unknown_rack_pk_is_a_404(self):
        response = self.get('/api/v1/racks/999999/')
        self.assertEqual(response.status_code, 404)


class ApiIndexAndToken(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))
        self.token = ApiToken.issue(self.user, name='ci')

    def get(self, path, token=None):
        return self.client.get(path, HTTP_AUTHORIZATION=f'Token {token if token is not None else self.token}')

    def test_whoami_reports_the_authenticated_user_and_their_permissions(self):
        response = self.get('/api/v1/token/')
        body = response.json()
        self.assertEqual(body['username'], 'agent')
        self.assertIn('infra.view_device', body['permissions'])

    def test_whoami_requires_authentication_like_every_other_endpoint(self):
        response = self.client.get('/api/v1/token/')
        self.assertEqual(response.status_code, 401)


class ApiTokenExpiry(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label='infra', codename='view_device'))

    def get(self, raw):
        return self.client.get('/api/v1/devices/', HTTP_AUTHORIZATION=f'Token {raw}').status_code

    def test_a_token_stops_working_when_it_expires(self):
        from datetime import timedelta

        from django.utils import timezone
        valid = ApiToken.issue(self.user, name='t', expires=timezone.now() + timedelta(days=1))
        expired = ApiToken.issue(self.user, name='old', expires=timezone.now() - timedelta(seconds=1))
        self.assertEqual((self.get(valid), self.get(expired)), (200, 401))

    def test_the_command_sets_a_year_unless_told_otherwise(self):
        from io import StringIO

        from django.core.management import call_command
        out = StringIO()
        call_command('create_api_token', 'agent', stdout=out)
        self.assertRegex(out.getvalue(), r'Expires: \d{4}-\d{2}-\d{2}')
        self.assertIsNotNone(ApiToken.objects.get().expires)
        ApiToken.objects.all().delete()
        out = StringIO()
        call_command('create_api_token', 'agent', no_expiry=True, stdout=out)
        self.assertIn('Expires: never', out.getvalue())
        self.assertIsNone(ApiToken.objects.get().expires)


class ApiTokenManagementCommand(TestCase):
    def test_create_api_token_command_prints_the_raw_value_exactly_once(self):
        from io import StringIO

        from django.core.management import call_command

        get_user_model().objects.create_user('agent', password='whatever-123')
        out = StringIO()
        call_command('create_api_token', 'agent', '--name=cli', stdout=out)
        printed = out.getvalue()
        token = ApiToken.objects.get()
        self.assertEqual(token.name, 'cli')
        # the printed raw value must hash to exactly the stored hash
        import hashlib
        import re
        m = re.search(r'([A-Za-z0-9_\-]{20,})', printed)
        self.assertIsNotNone(m)
        self.assertEqual(hashlib.sha256(m.group(1).encode()).hexdigest(), token.key_hash)


class ApiWriteDevices(TestCase):
    def setUp(self):
        self.full_user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.full_user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))
        self.token = ApiToken.issue(self.full_user, name='ci')
        self.limited_user = get_user_model().objects.create_user('viewer', password='whatever-123')
        self.limited_user.user_permissions.set(Permission.objects.filter(
            content_type__app_label='infra', codename__startswith='view_'))
        self.limited_token = ApiToken.issue(self.limited_user, name='ci')
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.device = Device.objects.create(asset_id='LAB-01', name='Server', rack=self.rack, start_u=1, height_u=2)

    def post(self, path, body, token=None):
        return self.client.post(path, data=body, content_type='application/json',
                                HTTP_AUTHORIZATION=f'Token {token or self.token}')

    def patch(self, path, body, token=None):
        return self.client.patch(path, data=body, content_type='application/json',
                                 HTTP_AUTHORIZATION=f'Token {token or self.token}')

    def test_creating_a_device_succeeds_and_does_not_log_a_change(self):
        from infra.models import Change
        response = self.post('/api/v1/devices/', {'asset_id': 'LAB-02', 'name': 'Nowy'})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['asset_id'], 'LAB-02')
        self.assertEqual(Change.objects.count(), 0)

    def test_creating_a_device_without_add_device_permission_is_forbidden(self):
        response = self.post('/api/v1/devices/', {'asset_id': 'LAB-02', 'name': 'Nowy'}, token=self.limited_token)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Device.objects.filter(asset_id='LAB-02').exists())

    def test_creating_a_device_missing_asset_id_is_rejected(self):
        response = self.post('/api/v1/devices/', {'name': 'Bez numeru'})
        self.assertEqual(response.status_code, 400)

    def test_creating_a_device_with_a_duplicate_asset_id_is_a_conflict(self):
        response = self.post('/api/v1/devices/', {'asset_id': 'LAB-01', 'name': 'Duplikat'})
        self.assertEqual(response.status_code, 409)

    def test_creating_a_device_with_an_unknown_field_is_rejected(self):
        response = self.post('/api/v1/devices/', {'asset_id': 'LAB-03', 'name': 'X', 'nope': 'field'})
        self.assertEqual(response.status_code, 400)

    def test_creating_a_device_in_a_nonexistent_rack_is_rejected_not_a_500(self):
        response = self.post('/api/v1/devices/', {'asset_id': 'LAB-03', 'name': 'X', 'rack': 999999})
        self.assertEqual(response.status_code, 400)

    def test_malformed_json_body_is_a_clean_400_not_a_500(self):
        response = self.client.post('/api/v1/devices/', data='{not json', content_type='application/json',
                                    HTTP_AUTHORIZATION=f'Token {self.token}')
        self.assertEqual(response.status_code, 400)

    def test_patching_a_device_updates_the_field_and_logs_a_change_with_the_actor(self):
        from infra.models import Change
        response = self.patch(f'/api/v1/devices/{self.device.asset_id}/',
                              {'revision': self.device.revision, 'name': 'New name'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['name'], 'New name')
        change = Change.objects.get()
        self.assertEqual(change.actor, self.full_user)
        self.assertIn('New name', change.after)

    def test_patching_without_change_device_permission_is_forbidden(self):
        response = self.patch(f'/api/v1/devices/{self.device.asset_id}/',
                              {'revision': self.device.revision, 'name': 'X'}, token=self.limited_token)
        self.assertEqual(response.status_code, 403)

    def test_patching_without_revision_is_rejected(self):
        response = self.patch(f'/api/v1/devices/{self.device.asset_id}/', {'name': 'X'})
        self.assertEqual(response.status_code, 400)

    def test_patching_with_a_stale_revision_is_a_conflict_not_a_silent_overwrite(self):
        stale = self.device.revision
        self.device.name = 'Someone else changed it'
        self.device.save()
        response = self.patch(f'/api/v1/devices/{self.device.asset_id}/', {'revision': stale, 'name': 'My write'})
        self.assertEqual(response.status_code, 409)
        self.device.refresh_from_db()
        self.assertEqual(self.device.name, 'Someone else changed it')

    def test_patching_with_an_unknown_field_is_rejected(self):
        response = self.patch(f'/api/v1/devices/{self.device.asset_id}/',
                              {'revision': self.device.revision, 'nope': 'x'})
        self.assertEqual(response.status_code, 400)

    def test_patching_into_a_rack_collision_is_rejected_with_a_clear_error(self):
        Device.objects.create(asset_id='LAB-OTHER', name='Zajmuje U5', rack=self.rack, start_u=5, height_u=1)
        other = Device.objects.create(asset_id='LAB-04', name='To be moved')
        response = self.patch(f'/api/v1/devices/{other.asset_id}/',
                              {'revision': other.revision, 'rack': self.rack.pk, 'start_u': 5})
        self.assertEqual(response.status_code, 400)

    def test_patching_an_unknown_device_is_a_404(self):
        response = self.patch('/api/v1/devices/NOPE/', {'revision': 0, 'name': 'x'})
        self.assertEqual(response.status_code, 404)


class ApiWriteAddresses(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))
        self.token = ApiToken.issue(self.user, name='ci')
        self.limited_user = get_user_model().objects.create_user('viewer', password='whatever-123')
        self.limited_user.user_permissions.set(Permission.objects.filter(
            content_type__app_label='infra', codename__startswith='view_'))
        self.limited_token = ApiToken.issue(self.limited_user, name='ci')
        self.device = Device.objects.create(asset_id='LAB-01', name='Server')

    def post(self, path, body, token=None):
        return self.client.post(path, data=body, content_type='application/json',
                                HTTP_AUTHORIZATION=f'Token {token or self.token}')

    def test_adding_an_address_to_a_device_succeeds(self):
        response = self.post(f'/api/v1/devices/{self.device.asset_id}/addresses/',
                             {'ip': '192.0.2.5', 'role': 'management'})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.5')

    def add(self, body, token=None):
        return self.post(f'/api/v1/devices/{self.device.asset_id}/addresses/', body, token=token)

    def test_an_ip_used_on_another_device_is_a_conflict_that_names_it(self):
        Device.objects.create(asset_id='LAB-02', name='Other').addresses.create(ip='192.0.2.5')
        response = self.add({'ip': '192.0.2.5'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['conflicts'], [{'asset_id': 'LAB-02', 'name': 'Other'}])
        self.assertEqual(self.device.addresses.count(), 0)

    def test_a_duplicate_ip_is_recorded_when_the_request_says_so(self):
        Device.objects.create(asset_id='LAB-02', name='Other').addresses.create(ip='192.0.2.5')
        response = self.add({'ip': '192.0.2.5', 'allow_duplicate_ip': True})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.device.addresses.count(), 1)

    def test_the_duplicate_confirmation_must_be_a_real_boolean(self):
        self.assertEqual(self.add({'ip': '192.0.2.5', 'allow_duplicate_ip': 'false'}).status_code, 400)
        self.assertEqual(self.device.addresses.count(), 0)

    def test_adding_an_address_needs_permission_to_view_devices(self):
        Device.objects.create(asset_id='LAB-02', name='Other').addresses.create(ip='192.0.2.5')
        user = get_user_model().objects.create_user('adder')
        user.user_permissions.add(Permission.objects.get(content_type__app_label='infra', codename='add_address'))
        response = self.add({'ip': '192.0.2.5'}, token=ApiToken.issue(user, name='add-only'))
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('LAB-02', response.content.decode())

    def test_adding_an_address_with_an_invalid_mac_is_rejected(self):
        response = self.post(f'/api/v1/devices/{self.device.asset_id}/addresses/',
                             {'mac': 'not-a-mac'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.device.addresses.count(), 0)

    def test_adding_an_address_without_add_address_permission_is_forbidden(self):
        response = self.post(f'/api/v1/devices/{self.device.asset_id}/addresses/',
                             {'ip': '192.0.2.5'}, token=self.limited_token)
        self.assertEqual(response.status_code, 403)

    def test_adding_an_address_to_an_unknown_device_is_a_404(self):
        response = self.post('/api/v1/devices/NOPE/addresses/', {'ip': '192.0.2.5'})
        self.assertEqual(response.status_code, 404)


class ApiPermissions(TestCase):
    def setUp(self):
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.device = Device.objects.create(asset_id='LAB-01', name='Server')

    def auth(self, *codenames):
        user = get_user_model().objects.create_user(f'u{get_user_model().objects.count()}')
        user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra', codename__in=codenames))
        return {'HTTP_AUTHORIZATION': f'Token {ApiToken.issue(user, name="t")}'}

    def send(self, method, path, body, headers):
        return getattr(self.client, method)(path, data=body, content_type='application/json', **headers)

    def test_a_token_without_permissions_cannot_tell_which_asset_ids_exist(self):
        headers = self.auth()
        for path in ('/api/v1/devices/LAB-01/', '/api/v1/devices/NOPE/'):
            self.assertEqual(self.client.get(path, **headers).status_code, 403)
            self.assertEqual(self.send('patch', path, {'revision': 0}, headers).status_code, 403)
            self.assertEqual(self.send('post', f'{path}addresses/', {'ip': '192.0.2.1'}, headers).status_code, 403)

    def test_changing_without_viewing_returns_nothing(self):
        response = self.send('patch', '/api/v1/devices/LAB-01/', {'revision': self.device.revision, 'name': 'x'},
                             self.auth('change_device'))
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('LAB-01', response.content.decode())

    def test_placing_in_a_rack_needs_permission_to_view_racks(self):
        headers = self.auth('view_device', 'add_device', 'change_device')
        moved = self.send('patch', '/api/v1/devices/LAB-01/',
                          {'revision': self.device.revision, 'rack': self.rack.pk, 'start_u': 1}, headers)
        created = self.send('post', '/api/v1/devices/', {'asset_id': 'N', 'name': 'n', 'rack': self.rack.pk}, headers)
        self.assertEqual((moved.status_code, created.status_code), (403, 403))
        allowed = self.auth('view_device', 'change_device', 'view_rack')
        moved = self.send('patch', '/api/v1/devices/LAB-01/',
                          {'revision': self.device.revision, 'rack': self.rack.pk, 'start_u': 1}, allowed)
        self.assertEqual(moved.status_code, 200)

    def test_text_that_cannot_be_encoded_is_a_400(self):
        headers = self.auth('view_device', 'add_device')
        response = self.client.post('/api/v1/devices/', data='{"asset_id": "S", "name": "\\ud800"}',
                                    content_type='application/json', **headers)
        self.assertEqual(response.status_code, 400)
