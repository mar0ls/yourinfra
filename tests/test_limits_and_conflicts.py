from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import MD5PasswordHasher, make_password
from django.core.cache import cache, caches
from django.core.management import call_command
from django.db import IntegrityError, OperationalError
from django.test import RequestFactory, TestCase, override_settings

from infra import ratelimit
from infra.models import ApiToken, AuditEntry, Device

User = get_user_model()
PASSWORD = 'operator-password-123'


class Base(TestCase):
    def setUp(self):
        for store in (cache, caches['limits']):
            store.clear()
            self.addCleanup(store.clear)
        self.user = User.objects.create_superuser('operator', password=PASSWORD)
        # Fixed time, so that a test never straddles two counting windows.
        patcher = patch('infra.ratelimit.time.time', return_value=1_800_000_010.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def api(self, token, path='/api/v1/token/', **extra):
        return self.client.get(path, HTTP_AUTHORIZATION=f'Token {token}', **extra)


class RateLimits(Base):
    @override_settings(RATE_LIMIT=3)
    def test_requests_per_address_are_limited_but_not_the_health_check(self):
        for _ in range(3):
            self.assertEqual(self.client.get('/login/').status_code, 200)
        response = self.client.get('/login/')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response['Retry-After'], '51')
        self.assertEqual(self.client.get('/healthz/').status_code, 200)
        self.assertEqual(self.client.get('/login/', REMOTE_ADDR='192.0.2.9').status_code, 200)

    @override_settings(API_RATE_LIMIT=2)
    def test_api_calls_are_limited_per_account_from_any_address(self):
        token = ApiToken.issue(self.user, 'one')
        second = ApiToken.issue(self.user, 'two')
        self.assertEqual(self.api(token).status_code, 200)
        self.assertEqual(self.api(second, REMOTE_ADDR='192.0.2.9').status_code, 200)
        response = self.api(token)
        self.assertEqual(response.status_code, 429)
        self.assertIn('Too many', response.json()['detail'])

    @override_settings(API_FAILURE_LIMIT=3)
    def test_refused_tokens_block_the_address_for_a_while(self):
        token = ApiToken.issue(self.user, 'one')
        for _ in range(3):
            self.assertEqual(self.api('yik_wrong').status_code, 401)
        self.assertEqual(self.api('yik_wrong').status_code, 429)
        self.assertEqual(self.api(token).status_code, 429)
        self.assertEqual(self.api(token, REMOTE_ADDR='192.0.2.9').status_code, 200)

    @override_settings(API_FAILURE_LIMIT=2)
    def test_valid_calls_and_calls_without_a_token_do_not_count_as_refused(self):
        token = ApiToken.issue(self.user, 'one')
        for _ in range(4):
            self.assertEqual(self.api(token).status_code, 200)
            self.assertEqual(self.client.get('/api/v1/token/').status_code, 401)

    @override_settings(ASSISTANT_RATE_LIMIT=1)
    def test_questions_to_the_assistant_are_limited_per_account(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.post('/assistant/', {'question': 'status'}).status_code, 200)
        self.assertEqual(self.client.post('/assistant/', {'question': 'status'}).status_code, 429)
        self.assertEqual(self.client.get('/assistant/').status_code, 200)

    def test_ipv6_clients_are_counted_by_their_network(self):
        factory = RequestFactory()
        first = ratelimit.identity(factory.get('/', REMOTE_ADDR='2001:db8:1:2:aaaa::1'))
        second = ratelimit.identity(factory.get('/', REMOTE_ADDR='2001:db8:1:2:bbbb::2'))
        self.assertEqual(first, second)
        self.assertEqual(ratelimit.identity(factory.get('/', REMOTE_ADDR='192.0.2.7')), '192.0.2.7')

    def test_guessing_the_current_password_on_the_password_page_is_locked_out(self):
        self.client.force_login(self.user)
        data = {'old_password': 'wrong', 'new_password1': 'new-password-4567', 'new_password2': 'new-password-4567'}
        for _ in range(5):
            self.assertEqual(self.client.post('/password/', data).status_code, 200)
        response = self.client.post('/password/', {**data, 'old_password': PASSWORD}, follow=True)
        self.assertContains(response, 'Too many attempts')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))


class TokensAndPasswords(Base):
    def setUp(self):
        super().setUp()
        self.token = ApiToken.issue(self.user, 'script')
        self.other = User.objects.create_user('other', password=PASSWORD)
        self.other_token = ApiToken.issue(self.other, 'theirs')

    def assert_revoked(self):
        self.assertFalse(ApiToken.objects.filter(user=self.user).exists())
        self.assertEqual(self.api(self.token).status_code, 401)
        self.assertEqual(self.api(self.other_token).status_code, 200)
        self.assertTrue(AuditEntry.objects.filter(kind='API token', action='removed').exists())

    def test_changing_your_own_password_revokes_your_tokens(self):
        self.client.force_login(self.user)
        self.client.post('/password/', {'old_password': PASSWORD, 'new_password1': 'new-password-4567',
                                        'new_password2': 'new-password-4567'})
        self.assert_revoked()

    def test_a_password_set_on_the_accounts_page_revokes_them(self):
        admin = User.objects.create_superuser('admin', password=PASSWORD)
        self.client.force_login(admin)
        response = self.client.post(f'/accounts/{self.user.pk}/edit/', {
            'username': 'operator', 'is_active': 'on', 'is_superuser': 'on',
            'password1': 'new-password-4567', 'password2': 'new-password-4567'})
        self.assertEqual(response.status_code, 302)
        self.assert_revoked()

    def test_disabling_the_password_revokes_them(self):
        self.user.set_unusable_password()
        self.user.save()
        self.assert_revoked()

    def test_other_changes_to_the_account_keep_them(self):
        self.user.first_name = 'New'
        self.user.save()
        self.client.login(username='operator', password=PASSWORD)
        self.assertEqual(self.api(self.token).status_code, 200)

    @override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.PBKDF2PasswordHasher',
                                         'django.contrib.auth.hashers.MD5PasswordHasher'])
    def test_a_hash_upgraded_at_sign_in_keeps_them(self):
        old = make_password(PASSWORD, hasher=MD5PasswordHasher())
        User.objects.filter(pk=self.user.pk).update(password=old)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))
        self.user.refresh_from_db()
        self.assertNotEqual(self.user.password, old)
        self.assertEqual(self.api(self.token).status_code, 200)

    def test_the_changepassword_command_revokes_them(self):
        with patch('django.contrib.auth.management.commands.changepassword.Command._get_pass',
                   return_value='new-password-4567'):
            call_command('changepassword', 'operator', stdout=__import__('io').StringIO())
        self.assert_revoked()


class LostRaces(Base):
    def post_device(self, error):
        token = ApiToken.issue(self.user, 'script')
        with patch.object(Device, 'save', side_effect=error):
            return self.client.post('/api/v1/devices/', {'asset_id': 'A-1', 'name': 'n'},
                                    content_type='application/json', HTTP_AUTHORIZATION=f'Token {token}')

    def test_a_busy_database_answers_503_with_retry(self):
        with self.assertLogs('infra.writes', 'WARNING'):
            response = self.post_device(OperationalError('database is locked'))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response['Retry-After'], '1')

    def test_a_constraint_met_by_another_writer_answers_409(self):
        with self.assertLogs('infra.writes', 'WARNING'):
            response = self.post_device(IntegrityError('duplicate key'))
        self.assertEqual(response.status_code, 409)

    def test_other_database_errors_stay_errors(self):
        with self.assertRaises(OperationalError), self.assertLogs('django.request', 'ERROR'):
            self.post_device(OperationalError('no such table: infra_device'))

    def test_a_web_form_gets_a_page_not_a_server_error(self):
        self.client.force_login(self.user)
        with patch('infra.accounts_views.permission_groups', side_effect=IntegrityError('duplicate key')), \
                self.assertLogs('infra.writes', 'WARNING'):
            response = self.client.get('/accounts/add/')
        self.assertContains(response, 'Nothing was saved', status_code=409)

    def test_a_username_taken_in_the_meantime_is_a_form_error(self):
        self.client.force_login(self.user)
        with patch('infra.account_forms.AccountForm.save', side_effect=IntegrityError('duplicate key')):
            response = self.client.post('/accounts/add/', {
                'username': 'late', 'password1': 'very-secret-123', 'password2': 'very-secret-123'})
        self.assertContains(response, 'already exists', status_code=400)
