import os
import sqlite3
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone


class Command(BaseCommand):
    help = 'Copy the SQLite database to a consistent backup file.'

    def add_arguments(self, parser):
        parser.add_argument('destination', nargs='?', help='File to write; default is a timestamped file next to the database.')
        parser.add_argument('--force', action='store_true', help='Overwrite an existing backup file.')

    def handle(self, *args, **options):
        engine = connection.settings_dict['ENGINE']
        if 'sqlite3' not in engine:
            raise CommandError('This command backs up SQLite only. With PostgreSQL use pg_dump, '
                               'for example: pg_dump -Fc "$POSTGRES_DB" > yourinfra.dump')
        connection.ensure_connection()
        source = connection.connection
        if not isinstance(source, sqlite3.Connection):
            raise CommandError('The database connection is not an open SQLite connection.')

        database = connection.settings_dict['NAME']
        destination = self.destination(options['destination'], database)
        if database not in ('', ':memory:') and not database.startswith('file:') \
                and destination.resolve() == Path(database).resolve():
            raise CommandError('The backup cannot replace the database it is copying.')
        if destination.exists() and not options['force']:
            raise CommandError(f'{destination} already exists; use --force to replace it.')
        if not destination.parent.exists():
            raise CommandError(f'The directory {destination.parent} does not exist.')

        temporary = None
        try:
            # mkstemp gives an unpredictable name with mode 0600, before SQLite opens it.
            handle, name = tempfile.mkstemp(prefix=destination.name + '.', suffix='.tmp',
                                            dir=destination.parent)
            os.close(handle)
            temporary = Path(name)
            target = sqlite3.connect(temporary)
            try:
                source.backup(target)
            finally:
                target.close()
            check = sqlite3.connect(temporary)
            try:
                result = check.execute('PRAGMA integrity_check').fetchone()[0]
            finally:
                check.close()
            if result != 'ok':
                raise CommandError(f'The backup failed its integrity check: {result}')
            os.chmod(temporary, 0o600)
            os.replace(temporary, destination)
            temporary = None
        except (OSError, sqlite3.Error) as exc:
            raise CommandError(f'Cannot write the backup: {exc}') from exc
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        self.stdout.write(f'Backup written to {destination} ({destination.stat().st_size} bytes). '
                          'It contains password hashes and is not encrypted.')

    def destination(self, given, database):
        if given:
            return Path(given).expanduser()
        if not database or database == ':memory:' or database.startswith('file:'):
            raise CommandError('Give a destination: this database has no file path to put a backup next to.')
        stamp = timezone.now().strftime('%Y%m%d-%H%M%S')
        return Path(database).parent / f'yourinfra-backup-{stamp}.sqlite3'
