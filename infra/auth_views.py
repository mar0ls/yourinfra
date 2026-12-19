import logging
import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from django.views.csrf import csrf_failure as default_csrf_failure

from . import audit, sso, throttle, totp, two_factor
from .crypto import UnreadableSecret, unseal
from .models import TwoFactor
from .views import qr_svg

log = logging.getLogger('infra.auth')
PENDING_KEY = 'two_factor_pending'
PENDING_SECONDS = 5 * 60


class ThrottledLoginView(LoginView):
    template_name = 'infra/login.html'

    def post(self, request, *args, **kwargs):
        address = throttle.client_address(request)
        username = request.POST.get('username', '')
        self.attempt = throttle.keys(address, username)
        wait, self.locked = throttle.reserve(self.attempt)
        if wait:
            log.warning('sign-in blocked user=%r address=%s', username[:150], address)
            return render(request, self.template_name, {
                'throttle_error': f'Too many failed sign-ins. Try again in {wait} s.',
                'next': request.GET.get('next', ''),
            }, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        throttle.succeeded(self.attempt, self.locked)
        user = form.get_user()
        if not sso.passwords_allowed(user):
            form.add_error(None, f'Sign in with {settings.SSO_LABEL}. Passwords are kept for administrators.')
            return self.form_invalid(form)
        if not two_factor.enabled(user):
            return super().form_valid(form)
        target = self.get_success_url()
        logout(self.request)
        self.request.session[PENDING_KEY] = {
            'user': user.pk, 'backend': user.backend, 'hash': user.get_session_auth_hash(), 'next': target,
            'at': timezone.now().timestamp(),
        }
        return redirect('login_code')


class PasswordChange(PasswordChangeView):
    template_name = 'infra/password_change.html'
    success_url = reverse_lazy('password_change')

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'label_suffix': ''}

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.has_usable_password():
            messages.info(request, f'Your account signs in with {settings.SSO_LABEL}, which keeps its password.')
            return redirect('dashboard')
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        # The form asks for the current password, so it needs the same protection against guessing.
        attempt = throttle.for_account('confirm', request.user)
        wait, _ = throttle.reserve(attempt)
        if wait:
            messages.error(request, f'Too many attempts. Try again in {wait} s.')
            return redirect('password_change')
        self.attempt = attempt
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        throttle.forget(self.attempt)
        response = super().form_valid(form)
        log.info('password changed user=%r address=%s', self.request.user.get_username(),
                 throttle.client_address(self.request))
        messages.success(self.request, 'Password changed. Your API tokens were revoked.')
        return response


def csrf_failure(request, reason=''):
    """A sign-in form left open in another tab fails once the session is renewed; the user is signed in by then."""
    if request.path_info == reverse('login') and request.user.is_authenticated:
        target = request.POST.get('next') or request.GET.get('next') or ''
        if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
            target = settings.LOGIN_REDIRECT_URL
        return redirect(target)
    return default_csrf_failure(request, reason=reason)


def _pending_user(request):
    """The account that gave a correct password and still owes a code, if that is recent and still true."""
    pending = request.session.get(PENDING_KEY)
    if not pending or timezone.now().timestamp() - pending['at'] > PENDING_SECONDS:
        return None, None
    user = get_user_model().objects.filter(pk=pending['user'], is_active=True).first()
    if user is None or not constant_time_compare(pending['hash'], user.get_session_auth_hash()):
        return None, None
    return user, pending


@sensitive_post_parameters('code')
@never_cache
@require_http_methods(['GET', 'HEAD', 'POST'])
def login_code(request):
    user, pending = _pending_user(request)
    record = two_factor.enabled(user) if user else None
    if record is None:
        request.session.pop(PENDING_KEY, None)
        messages.info(request, 'Sign in with your password first.')
        return redirect('login')
    context, status = {}, 200
    if request.method == 'POST':
        attempt = throttle.for_account('code', user)
        wait, _ = throttle.reserve(attempt)
        if wait:
            context['throttle_error'], status = f'Too many wrong codes. Try again in {wait} s.', 429
        else:
            used = two_factor.check(record, request.POST.get('code', '')[:64])
            if used:
                throttle.forget(attempt)
                login(request, user, backend=pending['backend'])
                request.session.pop(PENDING_KEY, None)
                request.session[two_factor.SESSION_KEY] = two_factor.stamp(record)
                if used == 'recovery':
                    left = record.recovery_codes.count()
                    messages.warning(request, f'Signed in with a recovery code. {left} left.')
                target = pending['next']
                if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                       require_https=request.is_secure()):
                    target = settings.LOGIN_REDIRECT_URL
                return redirect(target)
            log.warning('sign-in code refused user=%r address=%s', user.get_username(),
                        throttle.client_address(request))
            context['code_error'], status = 'That code is not valid.', 400
    return render(request, 'infra/login_code.html', context, status=status)


CONFIRMED_KEY = 'password_confirmed'
CONFIRMED_SECONDS = 15 * 60


def password_recent(request):
    """Whether this session gave the current password a short while ago."""
    given = request.session.get(CONFIRMED_KEY)
    return bool(given) and 0 <= time.time() - given['at'] < CONFIRMED_SECONDS \
        and constant_time_compare(given['hash'], request.user.get_session_auth_hash())


def _confirmed_password(request):
    """Returns an error message, or None when the password is right or was given a short while ago."""
    if password_recent(request):
        return None
    if not request.user.has_usable_password():
        return f'Confirm who you are: sign in again with {settings.SSO_LABEL}.'
    attempt = throttle.for_account('confirm', request.user)
    wait, _ = throttle.reserve(attempt)
    if wait:
        return f'Too many attempts. Try again in {wait} s.'
    if not request.user.check_password(request.POST.get('password', '')):
        return 'The password is not correct.'
    throttle.forget(attempt)
    request.session[CONFIRMED_KEY] = {'at': time.time(), 'hash': request.user.get_session_auth_hash()}
    return None


def _checked_code(request, check):
    attempt = throttle.for_account('code', request.user)
    wait, _ = throttle.reserve(attempt)
    if wait:
        return f'Too many wrong codes. Try again in {wait} s.'
    if not check(request.POST.get('code', '')[:64]):
        return 'That code is not valid.'
    throttle.forget(attempt)
    return None


@sensitive_post_parameters('password', 'code')
@never_cache
@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
def two_factor_settings(request):
    if not request.user.has_usable_password():
        return render(request, 'infra/two_factor.html', {'sso_only': True})
    record = TwoFactor.objects.filter(user=request.user).first()
    active = record is not None and record.confirmed is not None
    context, error = {}, None
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'start' and not active:
            error = _confirmed_password(request)
            if not error:
                two_factor.start(request.user)
                return redirect('two_factor')
        elif action == 'cancel' and record and not active:
            record.delete()
            return redirect('two_factor')
        elif action == 'confirm' and record and not active:
            error = _checked_code(request, lambda code: two_factor.use_one_time_code(record, code.strip()))
            if not error:
                context['recovery_codes'] = two_factor.confirm(record)
                request.session[two_factor.SESSION_KEY] = two_factor.stamp(record)
                log.info('two-factor sign-in turned on user=%r', request.user.get_username())
                active = True
        elif action in ('codes', 'disable') and active:
            if action == 'disable' and settings.REQUIRE_TWO_FACTOR:
                error = 'This installation requires two-factor sign-in.'
            else:
                error = _confirmed_password(request) or _checked_code(
                    request, lambda code: two_factor.check(record, code))
            if not error and action == 'codes':
                context['recovery_codes'] = two_factor.new_recovery_codes(record)
                audit.record('changed', record)
            elif not error:
                two_factor.disable(request.user)
                request.session.pop(two_factor.SESSION_KEY, None)
                log.info('two-factor sign-in turned off user=%r', request.user.get_username())
                messages.success(request, 'Two-factor sign-in is off.')
                return redirect('two_factor')
        else:
            return redirect('two_factor')
    if active:
        context['remaining'] = record.recovery_codes.count()
        context['actions'] = [{'name': 'codes', 'title': 'New recovery codes', 'button': 'Show new codes',
                               'style': 'primary', 'text': 'The codes you have now stop working.'}]
        if not settings.REQUIRE_TWO_FACTOR:
            context['actions'].append({'name': 'disable', 'title': 'Turn off', 'button': 'Turn off',
                                       'style': 'danger', 'text': 'The password alone will open a session again.'})
    elif record:
        try:
            secret = unseal(record.secret)
        except UnreadableSecret:
            record.delete()
            return redirect('two_factor')
        context['secret'] = ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4))
        context['otpauth'] = totp.provisioning_uri(secret, request.user.get_username())
        context['secret_raw'] = secret
        context['qr_svg'] = qr_svg(context['otpauth'])
    context.update(active=active, pending=record is not None and not active, error=error,
                   password_recent=password_recent(request),
                   required=settings.REQUIRE_TWO_FACTOR, action_url=reverse('two_factor'))
    return render(request, 'infra/two_factor.html', context, status=400 if error else 200)
