import csv
import io
import json
import os
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from infra.export import CSV_FIELDS, CSV_MAX_BYTES, csv_rows, inventory_document


class Command(BaseCommand):
    help = 'Write the inventory as JSON, or as a CSV file that the import command accepts.'

    def add_arguments(self, parser):
        parser.add_argument('--format', choices=('json', 'csv'), default='json')
        parser.add_argument('--output', default='-', help='File to write, or - for standard output.')
        parser.add_argument('--indent', type=int, default=2, help='JSON indentation; 0 writes one line.')
        parser.add_argument('--force', action='store_true', help='Overwrite the output file.')

    def handle(self, *args, **options):
        if options['format'] == 'json':
            document = inventory_document()
            payload = json.dumps(document, ensure_ascii=False, indent=options['indent'] or None) + '\n'
            count = len(document['devices'])
        else:
            rows, warnings = csv_rows()
            for warning in warnings:
                self.stderr.write(f'Warning: {warning}')
            buffer = io.StringIO(newline='')
            writer = csv.writer(buffer, lineterminator='\n')
            writer.writerow(CSV_FIELDS)
            writer.writerows(rows)
            payload = buffer.getvalue()
            count = len(rows)
            if len(payload.encode()) > CSV_MAX_BYTES:
                self.stderr.write('Warning: the CSV is larger than 64 KiB; the import will refuse it.')
        self.write_payload(payload, options['output'], options['force'], count)

    def write_payload(self, payload, output, force, count):
        if output == '-':
            self.stdout.write(payload, ending='')
            self.stderr.write(f'Wrote {count} device(s) to standard output.')
            return
        path = Path(output).expanduser()
        if path.exists() and not force:
            raise CommandError(f'{path} already exists; use --force to replace it.')
        if not path.parent.exists():
            raise CommandError(f'The directory {path.parent} does not exist.')
        temporary = None
        try:
            # The export can contain notes about the network; it is never world-readable,
            # and a pre-existing symlink at the destination is replaced, not followed.
            handle, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
            temporary = Path(name)
            with os.fdopen(handle, 'w', encoding='utf-8') as stream:
                stream.write(payload)
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
            temporary = None
        except OSError as exc:
            raise CommandError(f'Cannot write {path}: {exc}') from exc
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        self.stderr.write(f'Wrote {count} device(s) to {path}.')
