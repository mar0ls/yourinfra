import base64
import json
import time
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TestCase, override_settings

from infra import two_factor
from infra.models import AuditEntry, SsoIdentity

User = get_user_model()
ISSUER = 'https://id.example.test/realms/it'
DISCOVERY = {'issuer': ISSUER, 'authorization_endpoint': f'{ISSUER}/auth', 'token_endpoint': f'{ISSUER}/token',
             'userinfo_endpoint': f'{ISSUER}/userinfo'}


def id_token(**claims):
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b'=').decode()
    return f'eyJhbGciOiJSUzI1NiJ9.{payload}.signature'


@override_settings(SSO_ISSUER=ISSUER, SSO_CLIENT_ID='yourinfra', SSO_CLIENT_SECRET='client-secret',
                   SSO_LABEL='Keycloak', SSO_ADMIN_GROUP='', SSO_NEW_ACCOUNTS='off', SSO_PASSWORDS='on')
class SingleSignOn(TestCase):
    def setUp(self):
        cache.clear()

    def sign_in(self, claims=None, userinfo=None, *, nonce=None, follow=False, **query):
        """Start the sign-in, then come back from the provider with `claims` in the ID token."""
        with mock.patch('infra.sso.request_json', return_value=DISCOVERY):
            start = self.client.get('/login/sso/', query)
        self.assertEqual(start.status_code, 302, start.content)
        params = parse_qs(urlsplit(start['Location']).query)
        self.authorize = params
        claims = {'iss': ISSUER, 'aud': 'yourinfra', 'sub': 'id-1', 'exp': time.time() + 300, 'auth_time': time.time(),
                  'nonce': nonce or params['nonce'][0], 'preferred_username': 'operator', **(claims or {})}
        self.calls = []

        def provider(url, **kwargs):
            self.calls.append((url, kwargs))
            if url.endswith('openid-configuration'):
                return DISCOVERY
            if url == DISCOVERY['token_endpoint']:
                return {'id_token': id_token(**claims), 'access_token': 'at'}
            return userinfo or {}
        with mock.patch('infra.sso.request_json', side_effect=provider):
            return self.client.get('/login/sso/callback/', {'state': params['state'][0], 'code': 'abc'}, follow=follow)

    def test_the_provider_is_asked_with_pkce_state_and_nonce(self):
        with mock.patch('infra.sso.request_json', return_value=DISCOVERY):
            response = self.client.get('/login/sso/', {'next': '/racks/', 'reauth': '1'})
        url = urlsplit(response['Location'])
        params = parse_qs(url.query)
        self.assertEqual(f'{url.scheme}://{url.netloc}{url.path}', DISCOVERY['authorization_endpoint'])
        self.assertEqual(params['code_challenge_method'], ['S256'])
        self.assertEqual(params['redirect_uri'], ['http://testserver/login/sso/callback/'])
        self.assertEqual((params['prompt'], params['max_age']), (['login'], ['0']))
        for name in ('state', 'nonce', 'code_challenge'):
            self.assertGreater(len(params[name][0]), 20)

    def test_an_existing_account_is_linked_by_name_and_later_found_by_subject(self):
        user = User.objects.create_user('Operator', password='correct-password-123')
        response = self.sign_in()
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)
        token_call = next(kwargs for url, kwargs in self.calls if url == DISCOVERY['token_endpoint'])
        self.assertEqual(token_call['form']['grant_type'], 'authorization_code')
        self.assertGreater(len(token_call['form']['code_verifier']), 40)
        self.assertTrue(token_call['headers']['Authorization'].startswith('Basic '))
        self.client.logout()
        # The name at the provider changed; the subject did not.
        self.sign_in({'preferred_username': 'renamed'})
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)
        self.assertEqual(SsoIdentity.objects.get().subject, 'id-1')

    def test_no_account_is_created_unless_allowed(self):
        response = self.sign_in()
        self.assertContains(response, 'There is no account named operator', status_code=403)
        self.assertFalse(User.objects.exists())

    @override_settings(SSO_NEW_ACCOUNTS='viewer')
    def test_a_new_account_can_only_look(self):
        self.sign_in({'email': 'op@example.test'})
        user = User.objects.get()
        self.assertFalse(user.has_usable_password())
        self.assertEqual(user.email, 'op@example.test')
        self.assertTrue(user.has_perm('infra.view_device'))
        self.assertFalse(user.has_perm('infra.change_device'))
        self.assertFalse(user.has_perm('infra.view_auditentry'))

    def test_tokens_that_are_not_for_this_application_are_refused(self):
        User.objects.create_user('operator')
        for claims, nonce in (({'aud': 'other-app'}, None), ({'iss': 'https://evil.example'}, None),
                              ({'exp': time.time() - 600}, None), ({}, 'another-nonce')):
            with self.subTest(claims=claims, nonce=nonce):
                response = self.sign_in(claims, nonce=nonce)
                self.assertContains(response, 'not valid for this application', status_code=403)
                self.assertNotIn('_auth_user_id', self.client.session)

    def test_a_callback_without_the_started_state_is_refused(self):
        User.objects.create_user('operator')
        with mock.patch('infra.sso.request_json', return_value=DISCOVERY):
            self.client.get('/login/sso/')
            response = self.client.get('/login/sso/callback/', {'state': 'forged', 'code': 'abc'})
        self.assertContains(response, 'Start it again', status_code=400)

    @override_settings(SSO_ADMIN_GROUP='yourinfra-admins')
    def test_the_admin_group_grants_and_withdraws_administration(self):
        User.objects.create_user('operator')
        self.sign_in(userinfo={'sub': 'id-1', 'groups': ['yourinfra-admins']})
        self.assertTrue(User.objects.get().is_superuser)
        self.client.logout()
        self.sign_in({'groups': ['staff']})
        self.assertFalse(User.objects.get().is_superuser)

    def test_a_turned_off_account_stays_out(self):
        User.objects.create_user('operator', is_active=False)
        self.assertContains(self.sign_in(), 'turned off', status_code=403)

    @override_settings(REQUIRE_TWO_FACTOR=True)
    def test_the_provider_stands_in_for_the_local_second_factor(self):
        user = User.objects.create_user('operator', password='correct-password-123')
        record = two_factor.start(user)
        two_factor.confirm(record)
        self.sign_in()
        self.assertEqual(self.client.get('/tokens/').status_code, 200)
        other = User.objects.create_user('second')
        SsoIdentity.objects.create(user=other, issuer=ISSUER, subject='id-2')
        self.client.logout()
        self.sign_in({'sub': 'id-2'})
        self.assertEqual(self.client.get('/tokens/').status_code, 200)  # not sent to set up an authenticator

    @override_settings(SSO_PASSWORDS='off')
    def test_passwords_can_be_kept_for_administrators_only(self):
        User.objects.create_user('operator', password='correct-password-123')
        User.objects.create_superuser('admin', password='correct-password-123')
        login = self.client.get('/login/')
        self.assertContains(login, 'Sign in with Keycloak')
        self.assertContains(login, 'Administrator sign-in with a password')
        response = self.client.post('/login/', {'username': 'operator', 'password': 'correct-password-123'})
        self.assertContains(response, 'Sign in with Keycloak. Passwords are kept for administrators.')
        self.assertNotIn('_auth_user_id', self.client.session)
        response = self.client.post('/login/', {'username': 'admin', 'password': 'correct-password-123'})
        self.assertEqual(response.status_code, 302)

    def test_an_account_without_a_password_confirms_by_signing_in_again(self):
        user = User.objects.create_user('operator')
        user.set_unusable_password()
        user.save()
        user.user_permissions.add(Permission.objects.get(codename='add_apitoken'))
        self.sign_in()
        session = self.client.session
        del session['password_confirmed']
        session.save()
        page = self.client.get('/tokens/')
        self.assertContains(page, 'sign in again with Keycloak')
        self.assertContains(page, '/login/sso/?next=/tokens/&amp;reauth=1')
        response = self.client.post('/tokens/', {'action': 'issue', 'name': 'cron', 'lifetime': '30'})
        self.assertContains(response, 'sign in again with Keycloak', status_code=400)
        # A provider that signs in from its own session, without asking, confirms nothing.
        self.sign_in({'auth_time': time.time() - 3600}, reauth='1', next='/tokens/')
        response = self.client.post('/tokens/', {'action': 'issue', 'name': 'cron', 'lifetime': '30'})
        self.assertEqual(response.status_code, 400)
        self.sign_in(reauth='1', next='/tokens/')
        self.assertEqual(self.authorize['prompt'], ['login'])
        response = self.client.post('/tokens/', {'action': 'issue', 'name': 'cron', 'lifetime': '30'})
        self.assertContains(response, 'yik_')
        self.assertNotContains(self.client.get('/tokens/'), 'Change password')
        self.assertRedirects(self.client.get('/password/'), '/', fetch_redirect_response=False)
        self.assertContains(self.client.get('/two-factor/'), 'Signed in with Keycloak')

    def test_without_settings_there_is_no_sso(self):
        with override_settings(SSO_ISSUER=''):
            self.assertRedirects(self.client.get('/login/sso/'), '/login/', fetch_redirect_response=False)
            self.assertNotContains(self.client.get('/login/'), 'Sign in with')


class UnlinkIdentity(TestCase):
    def test_an_account_manager_unlinks_a_wrong_link(self):
        admin = User.objects.create_superuser('admin', password='correct-password-123')
        account = User.objects.create_user('operator')
        identity = SsoIdentity.objects.create(user=account, issuer=ISSUER, subject='id-9')
        self.client.force_login(admin)
        self.assertContains(self.client.get(f'/accounts/{account.pk}/edit/'), 'id-9')
        response = self.client.post(f'/accounts/{account.pk}/edit/', {'unlink_identity': identity.pk})
        self.assertRedirects(response, f'/accounts/{account.pk}/edit/', fetch_redirect_response=False)
        self.assertFalse(SsoIdentity.objects.exists())
        self.assertTrue(AuditEntry.objects.filter(label__contains='identity unlinked').exists())
