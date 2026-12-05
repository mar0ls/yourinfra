"""Time-based one-time passwords (RFC 6238) as authenticator apps expect them: SHA-1, 6 digits, 30 seconds."""
import base64
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote, urlencode

STEP_SECONDS = 30
DIGITS = 6
# Steps accepted either side of the current one, for clocks that drift.
WINDOW = 1


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret, step):
    digest = hmac.new(base64.b32decode(secret), struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def matching_step(secret, code, now):
    """The time step the code belongs to, or None."""
    if len(code) != DIGITS or not (code.isascii() and code.isdigit()):
        return None
    current = int(now // STEP_SECONDS)
    for step in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def provisioning_uri(secret, account, issuer='YourInfra'):
    label = quote(f'{issuer}:{account}')
    return f'otpauth://totp/{label}?{urlencode({"secret": secret, "issuer": issuer})}'
