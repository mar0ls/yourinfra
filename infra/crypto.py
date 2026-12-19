"""Encryption of secrets kept in the database."""
import base64

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings


class UnreadableSecret(Exception):
    """The stored value was sealed with another secret key, or was altered."""


def _key(secret):
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b'yourinfra', info=b'database-secrets').derive(secret.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def _fernet():
    """Seals with the current key and also opens what an earlier key in SECRET_KEY_FALLBACKS sealed."""
    return MultiFernet([_key(settings.SECRET_KEY), *(_key(secret) for secret in settings.SECRET_KEY_FALLBACKS)])


def seal(text):
    return _fernet().encrypt(text.encode()).decode()


def unseal(value):
    try:
        return _fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise UnreadableSecret from exc


def reseal(value):
    """The value sealed again with the current key. Raises UnreadableSecret if no known key opens it."""
    try:
        return _fernet().rotate(value.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise UnreadableSecret from exc
