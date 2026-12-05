"""Encryption of secrets kept in the database."""
import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings


class UnreadableSecret(Exception):
    """The stored value was sealed with another secret key, or was altered."""


def _fernet():
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b'yourinfra', info=b'database-secrets').derive(
        settings.SECRET_KEY.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def seal(text):
    return _fernet().encrypt(text.encode()).decode()


def unseal(value):
    try:
        return _fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise UnreadableSecret from exc
