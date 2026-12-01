import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from infra.topology import apply_link_plan, match_device_by_identifier, plan_link, resolve_device_or_raise

LINE_RE = re.compile(r'^lldp\.([^.]+)\.(.+)=(.*)$')


class Command(BaseCommand):
    help = ('Import discovered topology from `lldpcli show neighbors -f keyvalue` output, captured from a '
            'device already in the inventory (local_asset_id identifies that device). Preview by default.')

    def add_arguments(self, parser):
        parser.add_argument('local_asset_id')
        parser.add_argument('keyvalue_path')
        parser.add_argument('--apply', action='store_true', help='Write the connections; default is preview only.')

    def handle(self, *args, **options):
        neighbors = self.read_neighbors(Path(options['keyvalue_path']))
        with transaction.atomic():
            devices = {}
            local_device = resolve_device_or_raise(devices, 'Local device', options['local_asset_id'])
            seen_at = {}
            plan = []
            unmatched = []
            for local_iface, remote_name, remote_port in neighbors:
                label = f'Interface {local_iface}'
                remote_device = match_device_by_identifier(remote_name)
                if remote_device is None:
                    unmatched.append((local_iface, remote_name, remote_port))
                    continue
                plan.append(plan_link(seen_at, label, local_device, local_iface, remote_device, remote_port))
            new_count = sum(1 for item in plan if item['status'] == 'new')
            unchanged_count = len(plan) - new_count
            summary = (f'New links: {new_count}. Unchanged: {unchanged_count}. '
                      f'Unmatched: {len(unmatched)}.')
            if not options['apply']:
                self.stdout.write('Preview. ' + summary)
                for local_iface, remote_name, remote_port in unmatched:
                    self.stdout.write(f'  Unmatched: {local_iface} -> {remote_name} ({remote_port})')
                return
            apply_link_plan(plan)
            self.stdout.write(summary)

    @staticmethod
    def read_neighbors(path):
        try:
            raw = path.read_text(encoding='utf-8')
        except OSError as exc:
            raise CommandError(f'Cannot read the file: {exc}') from exc
        groups = {}
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            match = LINE_RE.match(line)
            if not match:
                continue
            local_iface, path_key, value = match.groups()
            group = groups.setdefault(local_iface, {})
            if path_key in ('chassis.name', 'port.descr'):
                group[path_key] = value
        if not groups:
            raise CommandError('The file has no lines in the lldpcli show neighbors -f keyvalue format.')
        neighbors = []
        for local_iface, fields in groups.items():
            if 'chassis.name' not in fields or 'port.descr' not in fields:
                raise CommandError(f'Interface {local_iface}: incomplete neighbour entry '
                                   '(chassis.name or port.descr is missing).')
            neighbors.append((local_iface, fields['chassis.name'], fields['port.descr']))
        return neighbors
