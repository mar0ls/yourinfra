import os
import sqlite3
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from infra import backup_crypto


class Command(BaseCommand):
    help = 'Copy the SQLite database to a consistent backup file, encrypted with a passphrase.'

    def add_arguments(self, parser):
        parser.add_argument('destination', nargs='?', help='File to write; default is a timestamped file next to the database.')
        parser.add_argument('--force', action='store_true', help='Overwrite an existing backup file.')
        parser.add_argument('--plain', action='store_true', help='Write an unencrypted SQLite file.')
        backup_crypto.add_passphrase_argument(parser)

    def handle(self, *args, **options):
        engine = connection.settings_dict['ENGINE']
        if 'sqlite3' not in engine:
            raise CommandError('This command backs up SQLite only. With PostgreSQL use pg_dump and encrypt_backup, '
                               'for example: pg_dump -Fc "$POSTGRES_DB" | python manage.py encrypt_backup - '
                               'yourinfra.dump.enc')
        connection.ensure_connection()
        source = connection.connection
        if not isinstance(source, sqlite3.Connection):
            raise CommandError('The database connection is not an open SQLite connection.')

        database = connection.settings_dict['NAME']
        on_disk = bool(database) and database != ':memory:' and not str(database).startswith('file:')
        destination = self.destination(options['destination'], database, options['plain'])
        if on_disk and destination.resolve() == Path(database).resolve():
            raise CommandError('The backup cannot replace the database it is copying.')
        backup_crypto.check_destination(destination, options['force'])
        passphrase = None
        if not options['plain']:
            passphrase = backup_crypto.read_passphrase(options['passphrase_file'], new=True)

        try:
            # The unencrypted copy stays next to the database, never in the destination of an encrypted backup.
            folder = destination.parent if options['plain'] else Path(database).parent if on_disk else None
            with tempfile.TemporaryDirectory(prefix='.yourinfra-backup-', dir=folder) as scratch:
                copy = Path(scratch) / 'copy.sqlite3'
                self.copy(source, copy)
                if passphrase is None:
                    os.replace(copy, destination)
                else:
                    with open(copy, 'rb') as plain, backup_crypto.private_file(destination) as sealed:
                        backup_crypto.encrypt(plain, sealed, passphrase)
        except (OSError, sqlite3.Error, backup_crypto.BackupError) as exc:
            raise CommandError(f'Cannot write the backup: {exc}') from exc
        note = ('It is not encrypted and contains password hashes.' if passphrase is None
                else 'It is encrypted; without the passphrase it cannot be restored.')
        self.stdout.write(f'Backup written to {destination} ({destination.stat().st_size} bytes). {note}')

    @staticmethod
    def copy(source, path):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        target = sqlite3.connect(path)
        try:
            source.backup(target)
            # The live database uses WAL; the backup is one self-contained file.
            target.execute('PRAGMA journal_mode=DELETE')
        finally:
            target.close()
        check = sqlite3.connect(path)
        try:
            result = check.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            check.close()
        if result != 'ok':
            raise CommandError(f'The backup failed its integrity check: {result}')

    def destination(self, given, database, plain):
        if given:
            return Path(given).expanduser()
        if not database or database == ':memory:' or database.startswith('file:'):
            raise CommandError('Give a destination: this database has no file path to put a backup next to.')
        stamp = timezone.now().strftime('%Y%m%d-%H%M%S')
        suffix = '' if plain else '.enc'
        return Path(database).parent / f'yourinfra-backup-{stamp}.sqlite3{suffix}'
