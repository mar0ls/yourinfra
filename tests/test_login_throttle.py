from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TestCase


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

    def test_locked_out_also_blocks_a_plain_get_with_the_message(self):
        self.fail(5)
        response = self.client.get('/login/')
        self.assertContains(response, 'Too many failed sign-ins', status_code=429)

    def test_a_successful_login_resets_the_failure_counter(self):
        self.fail(4)
        self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'})
        self.client.logout()
        self.fail(4)  # another 4 failures right after a reset must not trip the lockout yet
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'}, follow=True)
        self.assertContains(response, 'Infrastructure overview')

    def test_a_second_lockout_round_is_a_longer_duration_than_the_first(self):
        from django.utils import timezone

        from infra.auth_views import throttle_key
        request_like = type('R', (), {'META': {'REMOTE_ADDR': '127.0.0.1'}})()
        key = throttle_key(request_like)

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
