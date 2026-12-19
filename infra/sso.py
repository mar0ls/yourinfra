"""Sign-in through an OpenID Connect provider: authorization code flow with PKCE.

The ID token comes straight from the provider's token endpoint over verified TLS, which OpenID Connect
Core 3.1.3.7 accepts in place of checking its signature; its issuer, audience, expiry and nonce are checked.
"""
import base64
import hashlib
import json
import logging
import secrets
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.contrib.auth.models import Permission
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from . import two_factor
from .models import SsoIdentity
from .throttle import client_address
from .transport import request_json

log = logging.getLogger('infra.auth')
STATE_KEY = 'sso_state'
SESSION_KEY = 'sso'  # set on sessions opened through the provider
STATE_SECONDS = 10 * 60
CLOCK_SKEW = 60
DISCOVERY_SECONDS = 3600
BACKEND = 'django.contrib.auth.backends.ModelBackend'


class SsoError(Exception):
    """The sign-in failed; the message is safe to show."""


def enabled():
    return bool(settings.SSO_ISSUER and settings.SSO_CLIENT_ID)


def passwords_allowed(user):
    """With YOURINFRA_SSO_PASSWORDS=off only superusers sign in with a password, for when the provider is down."""
    return not enabled() or settings.SSO_PASSWORDS == 'on' or user.is_superuser


def context(request):
    return {'sso_enabled': enabled(), 'sso_label': settings.SSO_LABEL,
            'sso_passwords_hidden': enabled() and settings.SSO_PASSWORDS == 'off'}


def _secure(url):
    return url.startswith('https://') or (settings.DEBUG and url.startswith('http://'))


def discovery():
    key = f'sso:discovery:{settings.SSO_ISSUER}'
    document = cache.get(key)
    if document:
        return document
    try:
        document = request_json(f'{settings.SSO_ISSUER}/.well-known/openid-configuration', timeout=10, internet=True)
    except (OSError, ValueError) as exc:
        log.warning('sso discovery failed issuer=%s error=%r', settings.SSO_ISSUER, str(exc)[:200])
        raise SsoError('The sign-in provider cannot be reached. Try again, or sign in with a password.') from None
    if not isinstance(document, dict) or document.get('issuer', '').rstrip('/') != settings.SSO_ISSUER:
        raise SsoError('The sign-in provider describes another issuer than YOURINFRA_SSO_ISSUER.')
    for name in ('authorization_endpoint', 'token_endpoint'):
        if not isinstance(document.get(name), str) or not _secure(document[name]):
            raise SsoError(f'The sign-in provider gives no https {name}.')
    cache.set(key, document, DISCOVERY_SECONDS)
    return document


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _callback_url(request):
    return request.build_absolute_uri(reverse('sso_callback'))


def _safe_next(request, target):
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                  require_https=request.is_secure()):
        return target
    return settings.LOGIN_REDIRECT_URL


@never_cache
@require_safe
def start(request):
    if not enabled():
        return redirect('login')
    try:
        document = discovery()
    except SsoError as exc:
        return _failed(request, str(exc))
    verifier = secrets.token_urlsafe(48)
    state = {'state': secrets.token_urlsafe(24), 'nonce': secrets.token_urlsafe(24), 'verifier': verifier,
             'next': _safe_next(request, request.GET.get('next', '')), 'at': time.time()}
    request.session[STATE_KEY] = state
    query = {'response_type': 'code', 'client_id': settings.SSO_CLIENT_ID, 'redirect_uri': _callback_url(request),
             'scope': settings.SSO_SCOPES, 'state': state['state'], 'nonce': state['nonce'],
             'code_challenge': _b64(hashlib.sha256(verifier.encode()).digest()), 'code_challenge_method': 'S256'}
    # Confirming who is at the keyboard before a sensitive change, as the password does otherwise. With
    # max_age the provider must report auth_time, which the callback checks.
    query['max_age'] = '0' if request.GET.get('reauth') == '1' else str(30 * 24 * 3600)
    if request.GET.get('reauth') == '1':
        query['prompt'] = 'login'
    separator = '&' if urlsplit(document['authorization_endpoint']).query else '?'
    return redirect(document['authorization_endpoint'] + separator + urlencode(query))


def _failed(request, message, status=400):
    return render(request, 'infra/sso_failed.html', {'message': message}, status=status)


@never_cache
@require_safe
def callback(request):
    state = request.session.pop(STATE_KEY, None)
    if not enabled() or not state:
        return redirect('login')
    if time.time() - state['at'] > STATE_SECONDS or not constant_time_compare(request.GET.get('state', ''), state['state']):
        return _failed(request, 'The sign-in took too long or was started in another tab. Start it again.')
    if request.GET.get('error'):
        log.warning('sso refused by provider error=%r address=%s', request.GET['error'][:100], client_address(request))
        return _failed(request, 'The sign-in provider did not let you in: '
                       + (request.GET.get('error_description') or request.GET['error'])[:200])
    try:
        claims = _claims(request, state)
        user = _account(claims)
    except SsoError as exc:
        return _failed(request, str(exc), status=403)
    login(request, user, backend=BACKEND)
    request.session[SESSION_KEY] = True
    # The provider asked for its own factors; a local authenticator is not asked for again.
    record = two_factor.enabled(user)
    if record:
        request.session[two_factor.SESSION_KEY] = two_factor.stamp(record)
    # A provider that reused its own session did not see the person just now, so that is no confirmation.
    authenticated = claims.get('auth_time')
    if isinstance(authenticated, (int, float)) and authenticated >= state['at'] - CLOCK_SKEW:
        from .auth_views import CONFIRMED_KEY
        request.session[CONFIRMED_KEY] = {'at': time.time(), 'hash': user.get_session_auth_hash()}
    log.info('sso sign-in user=%r subject=%r address=%s', user.get_username(), claims['sub'], client_address(request))
    return redirect(state['next'])


def _claims(request, state):
    document = discovery()
    fields = {'grant_type': 'authorization_code', 'code': request.GET.get('code', '')[:2000],
              'redirect_uri': _callback_url(request), 'code_verifier': state['verifier'],
              'client_id': settings.SSO_CLIENT_ID}
    headers = {}
    if settings.SSO_CLIENT_SECRET:
        pair = f'{_form(settings.SSO_CLIENT_ID)}:{_form(settings.SSO_CLIENT_SECRET)}'
        headers['Authorization'] = 'Basic ' + base64.b64encode(pair.encode()).decode()
    try:
        tokens = request_json(document['token_endpoint'], form=fields, headers=headers, timeout=10,
                              max_bytes=200_000, internet=True)
    except HTTPError as exc:
        detail = exc.read(500).decode('utf-8', 'replace')
        log.warning('sso token endpoint answered HTTP %s: %s', exc.code, detail)
        raise SsoError('The sign-in provider refused the code. Start the sign-in again.') from None
    except (OSError, ValueError):
        raise SsoError('The sign-in provider cannot be reached. Try again.') from None
    claims = _id_token_claims(tokens.get('id_token') if isinstance(tokens, dict) else None, state['nonce'])
    userinfo = document.get('userinfo_endpoint')
    wanted = (settings.SSO_USERNAME_CLAIM, settings.SSO_GROUPS_CLAIM if settings.SSO_ADMIN_GROUP else None)
    if any(name and name not in claims for name in wanted) and isinstance(userinfo, str) and _secure(userinfo) \
            and tokens.get('access_token'):
        try:
            extra = request_json(userinfo, token=tokens['access_token'], timeout=10, internet=True)
        except (OSError, ValueError):
            extra = {}
        if isinstance(extra, dict) and extra.get('sub') == claims['sub']:
            claims = {**extra, **claims}
    return claims


def _form(value):
    """RFC 6749 2.3.1: the client ID and secret are form-encoded before they are joined."""
    return urlencode({'': value})[1:]


def _id_token_claims(token, nonce):
    try:
        payload = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
    except (AttributeError, IndexError, ValueError):
        raise SsoError('The sign-in provider returned no usable ID token.') from None
    if not isinstance(claims, dict):
        raise SsoError('The sign-in provider returned no usable ID token.')
    audience = claims.get('aud')
    audiences = audience if isinstance(audience, list) else [audience]
    now = time.time()
    problems = [
        str(claims.get('iss', '')).rstrip('/') != settings.SSO_ISSUER and 'issuer',
        settings.SSO_CLIENT_ID not in audiences and 'audience',
        len(audiences) > 1 and claims.get('azp') != settings.SSO_CLIENT_ID and 'authorized party',
        (not isinstance(claims.get('exp'), (int, float)) or claims['exp'] < now - CLOCK_SKEW) and 'expiry',
        (not isinstance(claims.get('sub'), str) or not claims['sub']) and 'subject',
        not constant_time_compare(str(claims.get('nonce', '')), nonce) and 'nonce',
    ]
    problems = [problem for problem in problems if problem]
    if problems:
        log.warning('sso id token refused: %s', ', '.join(problems))
        raise SsoError('The ID token from the sign-in provider is not valid for this application.')
    return claims


def _account(claims):
    """The account for these claims: linked before, matched by user name, or created when allowed."""
    User = get_user_model()
    username = claims.get(settings.SSO_USERNAME_CLAIM)
    with transaction.atomic():
        identity = SsoIdentity.objects.select_related('user').filter(
            issuer=settings.SSO_ISSUER, subject=claims['sub']).first()
        if identity:
            user = identity.user
        else:
            if not isinstance(username, str) or not username.strip():
                raise SsoError(f'The sign-in provider sent no {settings.SSO_USERNAME_CLAIM}, which names the account.')
            username = username.strip()
            matches = list(User.objects.filter(username__iexact=username)[:2])
            if len(matches) > 1:
                raise SsoError(f'More than one account is named {username}; an administrator must rename one.')
            user = matches[0] if matches else _new_account(username, claims)
            if user.sso_identities.filter(issuer=settings.SSO_ISSUER).exists():
                raise SsoError(f'The account {user.get_username()} is linked to another identity at the provider.')
            identity = SsoIdentity(user=user, issuer=settings.SSO_ISSUER, subject=claims['sub'])
            log.info('sso identity linked user=%r subject=%r', user.get_username(), claims['sub'])
        if not user.is_active:
            raise SsoError('This account is turned off. Ask an administrator.')
        identity.last_used = timezone.now()
        identity.save()
        if settings.SSO_ADMIN_GROUP:
            groups = claims.get(settings.SSO_GROUPS_CLAIM) or []
            admin = settings.SSO_ADMIN_GROUP in (groups if isinstance(groups, list) else [groups])
            if user.is_superuser != admin or user.is_staff != admin:
                user.is_superuser = user.is_staff = admin
                user.save(update_fields=['is_superuser', 'is_staff'])
                log.info('sso administrator %s user=%r', 'granted' if admin else 'withdrawn', user.get_username())
    return user


def _new_account(username, claims):
    if settings.SSO_NEW_ACCOUNTS != 'viewer':
        raise SsoError(f'There is no account named {username} here. Ask an administrator to add it.')
    try:
        UnicodeUsernameValidator()(username)
    except ValidationError:
        raise SsoError(f'"{username[:60]}" cannot be an account name here. Ask an administrator.') from None
    User = get_user_model()
    email = claims.get('email') if claims.get('email_verified', True) is not False else ''
    try:
        user = User(username=username[:150], email=email if isinstance(email, str) else '')
        user.set_unusable_password()
        user.save()
    except IntegrityError:
        raise SsoError('The account was being created by another sign-in. Try again.') from None
    # Read-only, like a new account in Accounts with only the "view" boxes ticked; the audit log is left out.
    from .account_forms import MANAGED_CODENAMES
    viewing = {name for name in MANAGED_CODENAMES if name.startswith('view_')} - {'view_auditentry'}
    user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra', codename__in=viewing))
    log.info('sso account created user=%r', user.get_username())
    return user

