from ipaddress import ip_network

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from infra import throttle


class LoginThrottle(TestCase):
    def setUp(self):
        cache.clear()  # locmem cache persists across tests in the same run; isolate explicitly
        self.user = get_user_model().objects.create_user('operator', password='correct-password-123')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))

    def fail(self, n, **extra):
        for _ in range(n):
            self.client.post('/login/', {'username': 'operator', 'password': 'wrong'}, **extra)

    def test_under_the_threshold_login_still_works_normally(self):
        self.fail(4)
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'}, follow=True)
        self.assertContains(response, 'Infrastructure overview')

    def test_hitting_the_threshold_locks_out_even_a_correct_password(self):
        self.fail(5)
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'})
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, 'Too many failed sign-ins', status_code=429)
        self.assertFalse(self.client.session.get('_auth_user_id'))

    def test_the_form_stays_available_so_another_account_can_sign_in(self):
        get_user_model().objects.create_user('colleague', password='correct-password-123')
        self.fail(5)
        self.assertEqual(self.client.get('/login/').status_code, 200)
        response = self.client.post('/login/', {'username': 'colleague', 'password': 'correct-password-123'})
        self.assertEqual(response.status_code, 302)

    def test_signing_in_to_an_own_account_does_not_reset_guesses_at_another(self):
        get_user_model().objects.create_user('attacker', password='correct-password-123')
        evaluated = 0
        for _ in range(10):
            for _ in range(4):
                response = self.client.post('/login/', {'username': 'operator', 'password': 'wrong'})
                evaluated += response.status_code != 429
            self.client.post('/login/', {'username': 'attacker', 'password': 'correct-password-123'})
            self.client.logout()
        self.assertEqual(evaluated, 5)

    def test_one_address_trying_many_accounts_is_blocked(self):
        statuses = [self.client.post('/login/', {'username': f'user{i}', 'password': 'wrong'}).status_code
                    for i in range(22)]
        self.assertEqual(statuses.count(429), 2)

    def test_one_account_tried_from_many_addresses_is_blocked(self):
        statuses = [self.client.post('/login/', {'username': 'Operator ', 'password': 'wrong'},
                                     REMOTE_ADDR=f'198.51.100.{i}').status_code for i in range(22)]
        self.assertEqual(statuses.count(429), 2)

    def test_attempts_count_before_the_password_is_checked(self):
        attempt = throttle.keys('192.0.2.1', 'operator')
        waits = [throttle.reserve(attempt)[0] for _ in range(6)]  # none of them has finished yet
        self.assertEqual(waits[:5], [0] * 5)
        self.assertGreater(waits[5], 0)

    def test_valid_sign_ins_never_lock_a_shared_address(self):
        for _ in range(30):
            response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'})
            self.assertEqual(response.status_code, 302)
            self.client.logout()

    def test_a_forwarded_address_is_ignored_without_a_trusted_proxy(self):
        self.fail(5, HTTP_X_FORWARDED_FOR='198.51.100.1')
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'},
                                    HTTP_X_FORWARDED_FOR='198.51.100.2')
        self.assertEqual(response.status_code, 429)

    @override_settings(TRUSTED_PROXIES=[ip_network('127.0.0.1/32')])
    def test_behind_a_trusted_proxy_each_client_has_its_own_counter(self):
        self.fail(5, HTTP_X_FORWARDED_FOR='203.0.113.9, 198.51.100.1')  # the left entry is the client's claim
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'},
                                    HTTP_X_FORWARDED_FOR='198.51.100.2')
        self.assertEqual(response.status_code, 302)
        request = RequestFactory().get('/', HTTP_X_FORWARDED_FOR='203.0.113.9, 198.51.100.1')
        self.assertEqual(throttle.client_address(request), '198.51.100.1')

    def test_failed_and_blocked_sign_ins_are_logged_without_the_password(self):
        with self.assertLogs('infra.auth', 'INFO') as logs:
            self.fail(6)
        text = '\n'.join(logs.output)
        self.assertIn("sign-in failed user='operator' address=127.0.0.1", text)
        self.assertIn('sign-in blocked', text)
        self.assertNotIn('wrong', text)

    def test_a_successful_login_resets_the_failure_counter(self):
        self.fail(4)
        self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'})
        self.client.logout()
        self.fail(4)  # another 4 failures right after a reset must not trip the lockout yet
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'}, follow=True)
        self.assertContains(response, 'Infrastructure overview')

    def test_a_second_lockout_round_is_a_longer_duration_than_the_first(self):
        key = throttle.keys('127.0.0.1', 'operator')['pair']

        before_first = timezone.now().timestamp()
        self.fail(5)
        state_after_first = cache.get(key)
        self.assertEqual(state_after_first['lockouts'], 1)
        duration_first = state_after_first['locked_until'] - before_first

        # Force the first lockout to have already expired so the next 5 failures trigger round 2.
        state_after_first['locked_until'] = 0
        cache.set(key, state_after_first)
        before_second = timezone.now().timestamp()
        self.fail(5)
        state_after_second = cache.get(key)
        self.assertEqual(state_after_second['lockouts'], 2)
        duration_second = state_after_second['locked_until'] - before_second

        self.assertGreater(duration_second, duration_first * 1.5)  # doubling, with slack for test jitter

    def test_different_ip_addresses_are_throttled_independently(self):
        self.fail(5, REMOTE_ADDR='10.0.0.9')
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'},
                                    follow=True, REMOTE_ADDR='10.0.0.10')
        self.assertContains(response, 'Infrastructure overview')
