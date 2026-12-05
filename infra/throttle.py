"""Sign-in throttling.

Failures are counted for the account and address together, for the address and for the account. An attempt is
counted before the password is checked, so parallel requests cannot all pass the same counter.
"""
import hashlib
from contextlib import contextmanager
from ipaddress import ip_address
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.core.files import locks
from django.utils import timezone

# Failures before a lockout. The wider two are higher so that a few typos by several people do not trip them.
LIMITS = {'pair': 5, 'address': 20, 'account': 20, 'code': 5, 'confirm': 5}
BASE_LOCKOUT_SECONDS = 30
MAX_LOCKOUT_SECONDS = 15 * 60
STATE_TTL_SECONDS = MAX_LOCKOUT_SECONDS * 4


def client_address(request):
    """The connecting address, or the one a trusted proxy reports in X-Forwarded-For."""
    remote = request.META.get('REMOTE_ADDR') or 'unknown'
    if not _trusted(remote):
        return remote
    for hop in reversed(request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')):
        try:
            hop = str(ip_address(hop.strip()))
        except ValueError:
            break
        if not _trusted(hop):
            return hop
    return remote


def _trusted(address):
    try:
        parsed = ip_address(address)
    except ValueError:
        return False
    return any(parsed in network for network in settings.TRUSTED_PROXIES)


def _account(username):
    return hashlib.sha256(username.strip().casefold().encode('utf-8', 'replace')).hexdigest()


def keys(address, username):
    account = _account(username)
    # Bumped by unlock(); the counters of earlier generations are no longer read.
    generation = cache.get(f'signin:generation:{account}', 0)
    return {'pair': f'signin:pair:{address}:{account}:{generation}', 'address': f'signin:address:{address}',
            'account': f'signin:account:{account}:{generation}'}


def unlock(username):
    """Lift a lockout of this account from every address, after someone set it a new password."""
    key = f'signin:generation:{_account(username)}'
    with exclusive():
        cache.set(key, cache.get(key, 0) + 1, None)


@contextmanager
def exclusive(name='signin'):
    """One counter update at a time, across all worker processes."""
    folder = Path(settings.CACHE_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f'{name}.lock', 'ab') as handle:
        locks.lock(handle, locks.LOCK_EX)
        try:
            yield
        finally:
            locks.unlock(handle)


def _state(key):
    return cache.get(key) or {'attempts': 0, 'lockouts': 0, 'locked_until': 0}


def reserve(attempt):
    """Count an attempt. Returns (seconds to wait, scopes it locked); a wait of 0 means it may proceed."""
    now = timezone.now().timestamp()
    with exclusive():
        states = {scope: _state(key) for scope, key in attempt.items()}
        wait = max(state['locked_until'] for state in states.values()) - now
        if wait > 0:
            return int(wait) + 1, []
        locked = []
        for scope, state in states.items():
            state['attempts'] += 1
            if state['attempts'] >= LIMITS[scope]:
                seconds = min(BASE_LOCKOUT_SECONDS * 2 ** min(state['lockouts'], 10), MAX_LOCKOUT_SECONDS)
                state.update(attempts=0, lockouts=state['lockouts'] + 1, locked_until=now + seconds)
                locked.append(scope)
            cache.set(attempt[scope], state, STATE_TTL_SECONDS)
    return 0, locked


def succeeded(attempt, locked):
    """Forget this account at this address; elsewhere only take back the attempt that turned out to be valid.

    The address and account counters are not cleared, otherwise signing in to one account would allow unlimited
    guesses at others.
    """
    with exclusive():
        cache.delete(attempt['pair'])
        for scope in ('address', 'account'):
            state = _state(attempt[scope])
            if scope in locked:
                state.update(attempts=LIMITS[scope] - 1, lockouts=max(state['lockouts'] - 1, 0), locked_until=0)
            else:
                state['attempts'] = max(state['attempts'] - 1, 0)
            cache.set(attempt[scope], state, STATE_TTL_SECONDS)


def forget(attempt):
    """Clear counters that belong to one account only, after it proved itself."""
    with exclusive():
        for key in attempt.values():
            cache.delete(key)


def for_account(scope, user):
    """A counter for guesses made from within one account: one-time codes and password confirmations."""
    return {scope: f'signin:{scope}:{user.pk}'}
