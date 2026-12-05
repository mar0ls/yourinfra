"""Passphrase encryption of backup files.

Format: magic, 16-byte scrypt salt, 8-byte nonce prefix, then records of one flag byte (1 on the last record),
a 4-byte length and an AES-256-GCM ciphertext of at most 64 KiB of data. The header and the flag are
authenticated, so a truncated or reordered file does not decrypt.
"""
import getpass
import os
import struct
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from django.core.management.base import CommandError

MAGIC = b'YIBACKUP1\n'
CHUNK = 64 * 1024
TAG = 16
MIN_PASSPHRASE = 12
ENVIRONMENT = 'YOURINFRA_BACKUP_PASSPHRASE'


class BackupError(Exception):
    pass


def _key(passphrase, salt):
    return Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(passphrase.encode())


def encrypt(source, target, passphrase):
    salt, prefix = os.urandom(16), os.urandom(8)
    header = MAGIC + salt + prefix
    cipher = AESGCM(_key(passphrase, salt))
    chunk = source.read(CHUNK)
    if not chunk:
        raise BackupError('There is nothing to encrypt.')
    target.write(header)
    counter = 0
    while chunk:
        following = source.read(CHUNK)
        flag = b'\x00' if following else b'\x01'
        sealed = cipher.encrypt(prefix + struct.pack('>I', counter), chunk, header + flag)
        target.write(flag + struct.pack('>I', len(sealed)) + sealed)
        chunk, counter = following, counter + 1


def decrypt(source, target, passphrase):
    header = source.read(len(MAGIC) + 24)
    if len(header) != len(MAGIC) + 24 or not header.startswith(MAGIC):
        raise BackupError('This is not an encrypted YourInfra backup.')
    salt, prefix = header[len(MAGIC):-8], header[-8:]
    cipher = AESGCM(_key(passphrase, salt))
    counter, flag = 0, b''
    while flag != b'\x01':
        record = source.read(5)
        if len(record) != 5:
            raise BackupError('The backup is incomplete.')
        flag, length = record[:1], struct.unpack('>I', record[1:])[0]
        if flag not in (b'\x00', b'\x01') or not TAG < length <= CHUNK + TAG:
            raise BackupError('The backup is damaged.')
        sealed = source.read(length)
        if len(sealed) != length:
            raise BackupError('The backup is incomplete.')
        try:
            target.write(cipher.decrypt(prefix + struct.pack('>I', counter), sealed, header + flag))
        except InvalidTag as exc:
            raise BackupError('Wrong passphrase, or the backup is damaged.') from exc
        counter += 1
    if source.read(1):
        raise BackupError('The backup has data after its end.')


def add_passphrase_argument(parser):
    parser.add_argument('--passphrase-file', help=f'File whose first line is the passphrase. Otherwise {ENVIRONMENT} '
                                                  'is used, or you are asked.')


def read_passphrase(path, *, new):
    """A new passphrase has a minimum length and, when typed, is asked for twice."""
    if path:
        try:
            with open(path, encoding='utf-8') as handle:
                passphrase = handle.readline().rstrip('\r\n')
        except (OSError, UnicodeError) as exc:
            raise CommandError(f'Cannot read the passphrase file: {exc}') from exc
    elif os.environ.get(ENVIRONMENT):
        passphrase = os.environ[ENVIRONMENT]
    elif sys.stdin.isatty():
        passphrase = getpass.getpass('Backup passphrase: ')
        if new and getpass.getpass('Repeat the passphrase: ') != passphrase:
            raise CommandError('The passphrases do not match.')
    else:
        raise CommandError(f'A passphrase is needed: set {ENVIRONMENT} or use --passphrase-file.')
    if not passphrase:
        raise CommandError('The passphrase is empty.')
    if new and len(passphrase) < MIN_PASSPHRASE:
        raise CommandError(f'Use a passphrase of at least {MIN_PASSPHRASE} characters.')
    return passphrase


@contextmanager
def private_file(destination):
    """Write to a temporary file with mode 0600 and move it into place only if the block succeeds."""
    handle, name = tempfile.mkstemp(prefix=destination.name + '.', suffix='.tmp', dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, 'wb') as target:
            yield target
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def check_destination(destination, force):
    if destination.exists() and not force:
        raise CommandError(f'{destination} already exists; use --force to replace it.')
    if not destination.parent.is_dir():
        raise CommandError(f'The directory {destination.parent} does not exist.')


def transform(function, source, destination, passphrase, force):
    """Run encrypt or decrypt between two paths; "-" is standard input or output."""
    if destination != '-':
        destination = Path(destination).expanduser()
        check_destination(destination, force)
        if source != '-' and destination.resolve() == Path(source).expanduser().resolve():
            raise CommandError('The source and the destination are the same file.')
    try:
        incoming = sys.stdin.buffer if source == '-' else open(Path(source).expanduser(), 'rb')
        try:
            if destination == '-':
                function(incoming, sys.stdout.buffer, passphrase)
                sys.stdout.buffer.flush()
            else:
                with private_file(destination) as outgoing:
                    function(incoming, outgoing, passphrase)
        finally:
            if source != '-':
                incoming.close()
    except (OSError, BackupError) as exc:
        raise CommandError(str(exc)) from exc
    return destination
