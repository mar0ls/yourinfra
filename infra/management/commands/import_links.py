import csv
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from infra.topology import apply_link_plan, plan_link, resolve_device_or_raise

REQUIRED_HEADERS = {'asset_a', 'port_a', 'asset_b', 'port_b'}


class Command(BaseCommand):
    help = 'Import network port connections from a CSV file (asset_a,port_a,asset_b,port_b). Preview by default.'

    def add_arguments(self, parser):
        parser.add_argument('csv_path')
        parser.add_argument('--apply', action='store_true', help='Write the connections; default is preview only.')

    def handle(self, *args, **options):
        rows = self.read_rows(Path(options['csv_path']))
        with transaction.atomic():
            devices = {}
            seen_at = {}
            plan = []
            for index, row in rows:
                label = f'Row {index}'
                device_a = resolve_device_or_raise(devices, label, row['asset_a'])
                device_b = resolve_device_or_raise(devices, label, row['asset_b'])
                plan.append(plan_link(seen_at, label, device_a, row['port_a'], device_b, row['port_b']))
            new_count = sum(1 for item in plan if item['status'] == 'new')
            unchanged_count = len(plan) - new_count
            if not options['apply']:
                self.stdout.write(f'Preview: new links: {new_count}. Unchanged: {unchanged_count}.')
                return
            apply_link_plan(plan)
            self.stdout.write(f'New links: {new_count}. Unchanged: {unchanged_count}.')

    @staticmethod
    def read_rows(path):
        try:
            raw = path.read_text(encoding='utf-8-sig')
        except OSError as exc:
            raise CommandError(f'Cannot read the file: {exc}') from exc
        reader = csv.DictReader(raw.splitlines())
        if set(reader.fieldnames or []) != REQUIRED_HEADERS:
            raise CommandError('The CSV must contain only these columns: asset_a,port_a,asset_b,port_b.')
        rows = []
        for index, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise CommandError(f'Row {index}: wrong number of columns.')
            row = {key: value.strip() for key, value in row.items()}
            if not all(row.values()):
                raise CommandError(f'Row {index}: all fields are required.')
            rows.append((index, row))
        if not rows:
            raise CommandError('The CSV contains no data.')
        return rows
