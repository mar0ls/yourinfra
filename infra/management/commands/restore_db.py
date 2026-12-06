import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from infra import backup_crypto

from .backup_db import Command as Backup


class Command(BaseCommand):
    help = ('Replace the SQLite database with a backup made by backup_db. The current database is copied next to '
            'it first. "-" reads the backup from stdin.')

    def add_arguments(self, parser):
        parser.add_argument('source')
        parser.add_argument('--plain', action='store_true', help='The backup is an unencrypted SQLite file.')
        parser.add_argument('--replace', action='store_true',
                            help='Required: confirms that everything recorded since the backup is replaced.')
        backup_crypto.add_passphrase_argument(parser)

    def handle(self, *args, **options):
        if 'sqlite3' not in connection.settings_dict['ENGINE']:
            raise CommandError('This command restores SQLite only. With PostgreSQL use decrypt_backup and pg_restore.')
        database = connection.settings_dict['NAME']
        if not database or database == ':memory:' or str(database).startswith('file:'):
            raise CommandError('This database has no file to replace.')
        if not options['replace']:
            raise CommandError('Restoring replaces everything recorded since the backup. Add --replace to go on.')
        database = Path(database)
        passphrase = None if options['plain'] else backup_crypto.read_passphrase(options['passphrase_file'], new=False)

        with tempfile.TemporaryDirectory(prefix='.yourinfra-restore-', dir=database.parent) as scratch:
            candidate = Path(scratch) / 'restore.sqlite3'
            self.unpack(options['source'], candidate, passphrase)
            self.verify(candidate)
            previous = self.free_name(database)
            connection.ensure_connection()
            try:
                Backup.copy(connection.connection, previous)
                connection.close()
                source, target = sqlite3.connect(candidate), sqlite3.connect(database)
                try:
                    # Copied page by page under SQLite's own lock, so a running application sees either database.
                    source.backup(target)
                finally:
                    source.close()
                    target.close()
            except (OSError, sqlite3.Error) as exc:
                raise CommandError(f'Cannot replace the database: {exc}') from exc
        self.stdout.write(f'Restored. The previous database is in {previous}. '
                          'Restart the application so that it migrates the restored data if needed.')

    @staticmethod
    def free_name(database):
        # Two restores within one second would otherwise ask for the same name, and the copy refuses to overwrite.
        stem = f'{database.name}.before-restore-{timezone.now().strftime("%Y%m%d-%H%M%S")}'
        previous, number = database.with_name(stem), 1
        while previous.exists():
            number += 1
            previous = database.with_name(f'{stem}-{number}')
        return previous

    @staticmethod
    def unpack(source, candidate, passphrase):
        try:
            with open(candidate, 'xb') as target:
                candidate.chmod(0o600)
                stream = sys.stdin.buffer if source == '-' else open(Path(source).expanduser(), 'rb')
                with stream:
                    if passphrase is None:
                        shutil.copyfileobj(stream, target)
                    else:
                        backup_crypto.decrypt(stream, target, passphrase)
        except backup_crypto.BackupError as exc:
            raise CommandError(f'Nothing was changed. {exc}') from exc
        except OSError as exc:
            raise CommandError(f'Nothing was changed. Cannot read the backup: {exc}') from exc

    @staticmethod
    def verify(candidate):
        try:
            check = sqlite3.connect(f'file:{candidate}?mode=ro', uri=True)
            try:
                result = check.execute('PRAGMA integrity_check').fetchone()[0]
                tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            finally:
                check.close()
        except sqlite3.Error as exc:
            raise CommandError(f'Nothing was changed. The backup is not a SQLite database: {exc}') from exc
        if result != 'ok':
            raise CommandError(f'Nothing was changed. The backup failed its integrity check: {result}')
        if not {'infra_device', 'django_migrations'} <= tables:
            raise CommandError('Nothing was changed. The file is not a YourInfra database.')
