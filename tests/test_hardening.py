from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from infra.models import Address, ApiToken, Device, Rack


class AdminSignInThrottle(TestCase):
    def setUp(self):
        cache.clear()
        get_user_model().objects.create_superuser('root', password='correct-password-123')

    def test_admin_login_url_hands_over_to_the_throttled_sign_in_page(self):
        response = self.client.get('/admin/login/?next=/admin/')
        self.assertRedirects(response, '/login/?next=/admin/')

    def test_posting_credentials_to_the_admin_login_url_does_not_sign_in(self):
        self.client.post('/admin/login/?next=/admin/', {'username': 'root', 'password': 'correct-password-123'})
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_staff_reach_the_admin_through_the_shared_sign_in_page(self):
        response = self.client.post('/login/?next=/admin/',
                                    {'username': 'root', 'password': 'correct-password-123', 'next': '/admin/'},
                                    follow=True)
        self.assertEqual(response.request['PATH_INFO'], '/admin/')
        self.assertEqual(response.status_code, 200)

    def test_a_signed_in_non_staff_user_sees_the_form_instead_of_a_redirect_loop(self):
        self.client.force_login(get_user_model().objects.create_user('operator'))
        response = self.client.get('/admin/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request['PATH_INFO'], '/login/')


class ApiInputValidation(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser('agent')
        self.auth = {'HTTP_AUTHORIZATION': f'Token {ApiToken.issue(user, name="test")}'}
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.device = Device.objects.create(asset_id='LAB-01', name='Server', rack=self.rack, start_u=1)
        self.client.raise_request_exception = False

    def send(self, method, url, body):
        return getattr(self.client, method)(url, body, content_type='application/json', **self.auth)

    def test_wrong_types_are_a_400_and_write_nothing(self):
        cases = [
            {'rack': 'abc'}, {'rack': True}, {'rack': 10 ** 30}, {'rack': [1]},
            {'start_u': 'abc', 'rack': self.rack.pk}, {'start_u': 10 ** 30, 'rack': self.rack.pk},
            {'height_u': 'abc'}, {'height_u': None}, {'warranty_until': 5},
            {'name': None}, {'name': {'a': 1}}, {'vendor': None},
        ]
        for fields in cases:
            with self.subTest(create=fields):
                response = self.send('post', '/api/v1/devices/', {'asset_id': 'NEW-1', 'name': 'n', **fields})
                self.assertEqual(response.status_code, 400)
            with self.subTest(update=fields):
                response = self.send('patch', '/api/v1/devices/LAB-01/', {'revision': self.device.revision, **fields})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Device.objects.count(), 1)
        self.assertEqual(self.device.changes.count(), 0)

    def test_asset_id_and_revision_types_are_checked(self):
        for asset_id in (5, ['x'], None, ''):
            with self.subTest(asset_id=asset_id):
                self.assertEqual(self.send('post', '/api/v1/devices/', {'asset_id': asset_id, 'name': 'n'}).status_code, 400)
        for revision in ('abc', None, -1, True):
            with self.subTest(revision=revision):
                response = self.send('patch', '/api/v1/devices/LAB-01/', {'revision': revision, 'name': 'y'})
                self.assertEqual(response.status_code, 400)

    def test_values_the_api_returns_as_null_can_be_sent_back(self):
        response = self.send('patch', '/api/v1/devices/LAB-01/',
                             {'revision': self.device.revision, 'management_url': None, 'warranty_until': None})
        self.assertEqual(response.status_code, 200)
        response = self.send('post', '/api/v1/devices/LAB-01/addresses/', {'ip': '192.0.2.9', 'mac': None})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Address.objects.get().mac, '')

    def test_wrong_address_types_are_a_400(self):
        for body in ({'ip': 5}, {'mac': 5}, {'ip': '192.0.2.9', 'role': ['x']}, {'ip': ['192.0.2.9']}):
            with self.subTest(body=body):
                self.assertEqual(self.send('post', '/api/v1/devices/LAB-01/addresses/', body).status_code, 400)
        self.assertEqual(Address.objects.count(), 0)

    def test_a_body_that_is_not_utf8_is_a_400(self):
        response = self.client.post('/api/v1/devices/', b'\xff\xfe\xff', content_type='application/json', **self.auth)
        self.assertEqual(response.status_code, 400)

    def test_oversized_numbers_in_urls_do_not_crash(self):
        huge = 10 ** 30
        self.assertEqual(self.client.get(f'/api/v1/devices/?page={huge}', **self.auth).status_code, 400)
        self.assertEqual(self.client.get('/api/v1/devices/?page=1000000', **self.auth).status_code, 200)
        for resource in ('racks', 'services', 'subnets'):
            with self.subTest(resource=resource):
                self.assertEqual(self.client.get(f'/api/v1/{resource}/{huge}/', **self.auth).status_code, 404)


class ApiAssetIdWithSlash(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser('agent')
        self.auth = {'HTTP_AUTHORIZATION': f'Token {ApiToken.issue(user, name="test")}'}

    def test_a_device_with_a_slash_in_its_asset_id_can_be_read_changed_and_given_an_address(self):
        created = self.client.post('/api/v1/devices/', {'asset_id': 'IT/2026/001', 'name': 'Server'},
                                   content_type='application/json', **self.auth)
        self.assertEqual(created.status_code, 201)
        url = '/api/v1/devices/IT/2026/001/'
        self.assertEqual(self.client.get(url, **self.auth).json()['asset_id'], 'IT/2026/001')
        changed = self.client.patch(url, {'revision': created.json()['revision'], 'name': 'Renamed'},
                                    content_type='application/json', **self.auth)
        self.assertEqual(changed.status_code, 200)
        address = self.client.post(url + 'addresses/', {'ip': '192.0.2.7'},
                                   content_type='application/json', **self.auth)
        self.assertEqual(address.status_code, 201)

    def test_an_asset_id_that_would_collide_with_the_addresses_url_is_rejected(self):
        response = self.client.post('/api/v1/devices/', {'asset_id': 'LAB/addresses', 'name': 'n'},
                                    content_type='application/json', **self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Device.objects.exists())


class LongChangeEntries(TestCase):
    def test_a_change_summary_longer_than_the_column_is_truncated(self):
        # SQLite ignores VARCHAR lengths, PostgreSQL rejects the insert.
        user = get_user_model().objects.create_superuser('agent')
        auth = {'HTTP_AUTHORIZATION': f'Token {ApiToken.issue(user, name="test")}'}
        device = Device.objects.create(asset_id='LAB-01', name='Server')
        fields = {'vendor': 'v' * 80, 'model': 'm' * 80, 'serial': 's' * 100,
                  'service_tag': 't' * 80, 'location': 'l' * 160}
        response = self.client.patch('/api/v1/devices/LAB-01/', {'revision': device.revision, **fields},
                                     content_type='application/json', **auth)
        self.assertEqual(response.status_code, 200)
        change = device.changes.get()
        self.assertEqual(len(change.after), 350)
        self.assertTrue(change.after.endswith('…'))
