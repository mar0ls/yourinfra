from datetime import datetime, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from infra import totp, two_factor
from infra.crypto import UnreadableSecret, seal, unseal
from infra.models import AuditEntry, RecoveryCode, TwoFactor

User = get_user_model()
PASSWORD = 'operator-password-123'
NOW = datetime(2026, 6, 1, 12, 0, 5, tzinfo=dt_timezone.utc)


class Totp(SimpleTestCase):
    # RFC 6238, appendix B (SHA-1), cut to six digits.
    SECRET = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'

    def test_published_vectors(self):
        for moment, code in ((59, '287082'), (1111111109, '081804'), (1111111111, '050471'),
                             (1234567890, '005924'), (2000000000, '279037'), (20000000000, '353130')):
            self.assertEqual(totp.code_at(self.SECRET, moment // 30), code)

    def test_one_step_of_drift_is_accepted_and_no_more(self):
        code = totp.code_at(self.SECRET, 1000)
        for step in (999, 1000, 1001):
            self.assertEqual(totp.matching_step(self.SECRET, code, step * 30 + 3), 1000)
        self.assertIsNone(totp.matching_step(self.SECRET, code, 1002 * 30))
        self.assertIsNone(totp.matching_step(self.SECRET, '12345', 1000 * 30))
        self.assertIsNone(totp.matching_step(self.SECRET, '１２３４５６', 1000 * 30))

    def test_secrets_are_unreadable_with_another_key(self):
        sealed = seal('value')
        self.assertNotIn('value', sealed)
        self.assertEqual(unseal(sealed), 'value')
        with override_settings(SECRET_KEY='another-key-of-sufficient-length-000000'):
            with self.assertRaises(UnreadableSecret):
                unseal(sealed)


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user('operator', password=PASSWORD)
        patcher = patch('django.utils.timezone.now', side_effect=lambda: self.now)
        self.now = NOW
        patcher.start()
        self.addCleanup(patcher.stop)

    def later(self, seconds=30):
        self.now = self.now + timezone.timedelta(seconds=seconds)

    def code(self, user=None):
        record = TwoFactor.objects.get(user=user or self.user)
        return totp.code_at(unseal(record.secret), int(self.now.timestamp() // 30))

    def enable(self, user=None):
        record = two_factor.start(user or self.user)
        codes = two_factor.confirm(record)
        return record, codes

    def password_step(self, **extra):
        return self.client.post('/login/', {'username': 'operator', 'password': PASSWORD, **extra})

    def signed_in(self):
        return '_auth_user_id' in self.client.session


class SettingUp(Base):
    def test_set_up_needs_the_password_then_a_code_and_shows_recovery_codes_once(self):
        self.client.force_login(self.user)
        refused = self.client.post('/two-factor/', {'action': 'start', 'password': 'wrong'})
        self.assertContains(refused, 'password is not correct', status_code=400)
        self.assertFalse(TwoFactor.objects.exists())

        self.client.post('/two-factor/', {'action': 'start', 'password': PASSWORD})
        page = self.client.get('/two-factor/')
        self.assertContains(page, '<svg')
        self.assertIsNone(two_factor.enabled(self.user))  # nothing changes before a code is confirmed
        self.assertNotIn(unseal(TwoFactor.objects.get().secret), TwoFactor.objects.get().secret)

        refused = self.client.post('/two-factor/', {'action': 'confirm', 'code': '000000'})
        self.assertContains(refused, 'not valid', status_code=400)
        done = self.client.post('/two-factor/', {'action': 'confirm', 'code': self.code()})
        codes = done.context['recovery_codes']
        self.assertEqual(len(set(codes)), 10)
        self.assertContains(done, codes[0])
        self.assertNotContains(self.client.get('/two-factor/'), codes[0])
        self.assertFalse(RecoveryCode.objects.filter(code_hash__in=codes).exists())
        self.assertEqual(self.client.get('/password/').status_code, 200)  # this session stays signed in
        self.assertTrue(AuditEntry.objects.filter(kind='two-factor sign-in', action='created').exists())

    def test_turning_off_needs_password_and_code(self):
        record, codes = self.enable()
        self.client.force_login(self.user)
        session = self.client.session
        session[two_factor.SESSION_KEY] = two_factor.stamp(record)
        session.save()
        for data in ({'password': 'wrong', 'code': codes[0]}, {'password': PASSWORD, 'code': '000000'}):
            self.assertEqual(self.client.post('/two-factor/', {'action': 'disable', **data}).status_code, 400)
        with override_settings(REQUIRE_TWO_FACTOR=True):
            response = self.client.post('/two-factor/', {'action': 'disable', 'password': PASSWORD, 'code': codes[0]})
            self.assertContains(response, 'requires', status_code=400)
        response = self.client.post('/two-factor/', {'action': 'disable', 'password': PASSWORD, 'code': codes[1]})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(TwoFactor.objects.exists())

    def test_a_session_opened_before_set_up_ends(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/password/').status_code, 200)
        self.enable()
        response = self.client.get('/password/')
        self.assertRedirects(response, '/login/?next=/password/', fetch_redirect_response=False)
        self.assertFalse(self.signed_in())

    @override_settings(REQUIRE_TWO_FACTOR=True)
    def test_when_required_only_set_up_password_and_sign_out_are_open(self):
        self.client.force_login(self.user)
        for path in ('/', '/devices/', '/accounts/', '/admin/'):
            self.assertRedirects(self.client.get(path), '/two-factor/', fetch_redirect_response=False)
        self.assertContains(self.client.get('/two-factor/'), 'requires two-factor')
        self.assertEqual(self.client.get('/password/').status_code, 200)
        self.assertEqual(self.client.post('/logout/').status_code, 302)


class SigningIn(Base):
    def test_the_password_alone_does_not_sign_in(self):
        self.enable()
        response = self.password_step(next='/devices/')
        self.assertRedirects(response, '/login/code/', fetch_redirect_response=False)
        self.assertFalse(self.signed_in())
        self.assertEqual(self.client.get('/').status_code, 302)
        response = self.client.post('/login/code/', {'code': self.code()})
        self.assertRedirects(response, '/devices/', fetch_redirect_response=False)
        self.assertTrue(self.signed_in())
        self.assertEqual(self.client.get('/password/').status_code, 200)

    def test_the_code_page_needs_the_password_step(self):
        self.enable()
        response = self.client.post('/login/code/', {'code': self.code()})
        self.assertRedirects(response, '/login/', fetch_redirect_response=False)
        self.assertFalse(self.signed_in())

    def test_the_password_step_expires_and_a_new_password_voids_it(self):
        self.enable()
        self.password_step()
        self.later(301)
        self.client.post('/login/code/', {'code': self.code()})
        self.assertFalse(self.signed_in())
        self.password_step()
        self.user.set_password('another-password-123')
        self.user.save()
        self.client.post('/login/code/', {'code': self.code()})
        self.assertFalse(self.signed_in())

    def test_a_code_works_once(self):
        self.enable()
        self.password_step()
        code = self.code()
        self.client.post('/login/code/', {'code': code})
        self.client.post('/logout/')
        self.password_step()
        self.assertEqual(self.client.post('/login/code/', {'code': code}).status_code, 400)
        self.later()
        self.assertEqual(self.client.post('/login/code/', {'code': self.code()}).status_code, 302)

    def test_a_recovery_code_works_once_however_it_is_typed(self):
        _, codes = self.enable()
        typed = codes[0].replace('-', ' ').lower()
        self.password_step()
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label='infra',
                                                              codename='view_device'))
        response = self.client.post('/login/code/', {'code': typed}, follow=True)
        self.assertContains(response, '9 left')
        self.client.post('/logout/')
        self.password_step()
        self.assertEqual(self.client.post('/login/code/', {'code': codes[0]}).status_code, 400)

    def test_guessing_codes_is_locked_out_even_across_new_password_steps(self):
        self.enable()
        self.password_step()
        for _ in range(5):
            self.assertEqual(self.client.post('/login/code/', {'code': '000000'}).status_code, 400)
        self.password_step()
        response = self.client.post('/login/code/', {'code': self.code()})
        self.assertContains(response, 'Too many wrong codes', status_code=429)
        self.assertFalse(self.signed_in())

    def test_an_outside_address_is_not_followed_after_sign_in(self):
        self.enable()
        self.password_step(next='https://example.org/')
        response = self.client.post('/login/code/', {'code': self.code()})
        self.assertEqual(response['Location'], '/')

    def test_recovery_codes_still_work_after_the_secret_key_changes(self):
        _, codes = self.enable()
        with override_settings(SECRET_KEY='another-key-of-sufficient-length-000000'):
            record = two_factor.enabled(self.user)
            self.assertEqual(two_factor.check(record, '123456'), '')
            self.assertEqual(two_factor.check(record, codes[0]), 'recovery')


class Recovering(Base):
    def test_the_command_turns_it_off(self):
        self.enable()
        call_command('reset_2fa', 'operator', stdout=__import__('io').StringIO())
        self.assertFalse(TwoFactor.objects.exists())

    def test_an_account_manager_can_turn_it_off_for_another_account(self):
        self.enable()
        admin = User.objects.create_superuser('admin', password='admin-password-123')
        self.client.force_login(admin)
        self.assertContains(self.client.get('/accounts/'), '>2FA<')
        url = f'/accounts/{self.user.pk}/edit/'
        self.assertContains(self.client.get(url), 'Turn off two-factor sign-in')
        self.client.post(url, {'username': 'operator', 'is_active': 'on', 'reset_two_factor': 'on'})
        self.assertFalse(TwoFactor.objects.exists())

    def test_nobody_turns_their_own_off_through_the_accounts_page(self):
        manager = User.objects.create_user('manager', password=PASSWORD)
        manager.user_permissions.set(Permission.objects.filter(content_type__app_label='auth',
                                                               codename__in=('view_user', 'change_user')))
        record, _ = self.enable(manager)
        self.client.force_login(manager)
        session = self.client.session
        session[two_factor.SESSION_KEY] = two_factor.stamp(record)
        session.save()
        url = f'/accounts/{manager.pk}/edit/'
        self.assertNotContains(self.client.get(url), 'Turn off two-factor sign-in')
        self.client.post(url, {'username': 'manager', 'is_active': 'on', 'reset_two_factor': 'on'})
        self.assertTrue(TwoFactor.objects.filter(user=manager).exists())
