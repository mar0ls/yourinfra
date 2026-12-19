"""Two-factor sign-in: a one-time code or a recovery code after the password."""
import base64
import hashlib
import secrets

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from . import audit, totp
from .crypto import UnreadableSecret, seal, unseal
from .models import RecoveryCode, TwoFactor

SESSION_KEY = 'two_factor'
RECOVERY_CODES = 10


def enabled(user):
    return TwoFactor.objects.filter(user=user, confirmed__isnull=False).first()


def stamp(record):
    return f'{record.pk}:{record.confirmed.timestamp()}'


def start(user):
    """A new secret that has no effect until a code from it is confirmed."""
    with transaction.atomic():
        TwoFactor.objects.filter(user=user, confirmed__isnull=True).delete()
        return TwoFactor.objects.create(user=user, secret=seal(totp.new_secret()))


def use_one_time_code(record, code):
    try:
        secret = unseal(record.secret)
    except UnreadableSecret:
        return False
    step = totp.matching_step(secret, code.replace(' ', ''), timezone.now().timestamp())
    if step is None:
        return False
    # A code works once; the condition makes that hold for parallel requests too.
    return TwoFactor.objects.filter(pk=record.pk, last_step__lt=step).update(last_step=step) == 1


def _normalise(code):
    return ''.join(code.split()).replace('-', '').upper()


def _hash(code):
    return hashlib.sha256(_normalise(code).encode()).hexdigest()


def use_recovery_code(record, code):
    deleted, _ = RecoveryCode.objects.filter(two_factor=record, code_hash=_hash(code)).delete()
    return deleted == 1


def check(record, code):
    """'code', 'recovery' or '' when the value is neither."""
    code = code.strip()
    if use_one_time_code(record, code):
        return 'code'
    if len(_normalise(code)) == 16 and use_recovery_code(record, code):
        return 'recovery'
    return ''


def new_recovery_codes(record):
    """Replace the recovery codes. They carry 80 random bits and only their hashes are stored."""
    codes = []
    for _ in range(RECOVERY_CODES):
        raw = base64.b32encode(secrets.token_bytes(10)).decode()
        codes.append('-'.join(raw[i:i + 4] for i in range(0, 16, 4)))
    with transaction.atomic():
        record.recovery_codes.all().delete()
        RecoveryCode.objects.bulk_create(RecoveryCode(two_factor=record, code_hash=_hash(code)) for code in codes)
    return codes


def confirm(record):
    """Turn a pending secret on. Returns the recovery codes."""
    with transaction.atomic():
        record.confirmed = timezone.now()
        record.save(update_fields=['confirmed'])
        codes = new_recovery_codes(record)
        audit.record('created', record)
    return codes


def disable(user):
    record = enabled(user)
    with transaction.atomic():
        if record:
            audit.record('removed', record)
        TwoFactor.objects.filter(user=user).delete()
    return record is not None


class TwoFactorGate:
    """Ends sessions that did not pass the second step, and enforces YOURINFRA_REQUIRE_2FA."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # The API authenticates with tokens inside the view and ignores the session.
        if request.user.is_authenticated and not request.path_info.startswith('/api/'):
            record = enabled(request.user)
            if record:
                if request.session.get(SESSION_KEY) != stamp(record):
                    logout(request)
                    return redirect_to_login(request.get_full_path())
            # A session opened through single sign-on had its factors asked for by the provider.
            elif settings.REQUIRE_TWO_FACTOR and not request.session.get('sso') and request.path_info not in (
                    reverse('two_factor'), reverse('logout'), reverse('password_change')):
                return redirect('two_factor')
        return self.get_response(request)
