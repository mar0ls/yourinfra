"""Vendor of a MAC address prefix, looked up online when the person allows it.

Only the first three bytes (the OUI) leave the application. Locally administered
addresses, such as the random ones phones use, have no vendor and are not sent.
"""
import os
import re
import time

from django.core.cache import cache

from .transport import request_text

LOOKUP_URL = 'https://api.macvendors.com/'
CACHE_SECONDS = 30 * 24 * 3600
SPACING = 1.1  # the free service answers one request per second
_last = [0.0]


def enabled():
    return os.getenv('YOURINFRA_MAC_LOOKUP') == '1'


def oui(mac):
    digits = re.sub(r'[^0-9a-f]', '', str(mac).lower())
    if len(digits) != 12:
        raise ValueError('A MAC address has 12 hex digits.')
    return ':'.join(digits[index:index + 2] for index in (0, 2, 4)).upper()


def locally_administered(prefix):
    return bool(int(prefix[:2], 16) & 0x02)


def vendor(mac):
    """(prefix, vendor or None, note). Raises ValueError for a malformed MAC and OSError if the service fails."""
    prefix = oui(mac)
    if locally_administered(prefix):
        return prefix, None, 'locally administered (often random); it has no vendor and was not looked up'
    key = f'macvendor:{prefix}'
    cached = cache.get(key)
    if cached is not None:
        return prefix, cached or None, 'from the cache'
    wait = _last[0] + SPACING - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.monotonic()
    status, text = request_text(LOOKUP_URL + prefix, internet=True)
    if status == 404:
        name = ''
    elif status == 200:
        name = ''.join(char for char in text.strip() if char.isprintable())[:120]
    else:
        raise OSError(f'The vendor lookup answered {status}.')
    cache.set(key, name, CACHE_SECONDS)
    return prefix, name or None, 'looked up online'
