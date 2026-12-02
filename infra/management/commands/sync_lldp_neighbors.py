import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from infra.console import printable
from infra.topology import apply_link_plan, match_device_by_identifier, plan_link, resolve_device_or_raise

LINE_RE = re.compile(r'^lldp\.([^.]+)\.(.+)=(.*)$')


class Command(BaseCommand):
    help = ('Import discovered topology from `lldpcli show neighbors -f keyvalue` output, captured from a '
            'device already in the inventory (local_asset_id identifies that device). Preview by default.')

    def add_arguments(self, parser):
        parser.add_argument('local_asset_id')
        parser.add_argument('keyvalue_path')
        parser.add_argument('--apply', action='store_true', help='Write the connections; default is preview only.')
        parser.add_argument('--trust-names', action='store_true',
                            help='Link neighbours to the device whose asset ID or name they announce. Neighbours '
                                 'choose their own names, so without this the links are only reported.')

    def handle(self, *args, **options):
        neighbors = self.read_neighbors(Path(options['keyvalue_path']))
        with transaction.atomic():
            devices = {}
            local_device = resolve_device_or_raise(devices, 'Local device', options['local_asset_id'])
            seen_at = {}
            plan = []
            conflicts = []
            untrusted = []
            unmatched = []
            for local_iface, remote_name, remote_port in neighbors:
                remote_device = match_device_by_identifier(remote_name)
                if remote_device is None:
                    unmatched.append(f'Unmatched: {local_iface} -> {remote_name} ({remote_port})')
                    continue
                if not options['trust_names']:
                    untrusted.append(f'Not linked, names are not trusted: {local_iface} -> {remote_device} '
                                     f'({remote_port}); use --trust-names')
                    continue
                try:
                    plan.append(plan_link(seen_at, f'Interface {local_iface}', local_device, local_iface,
                                          remote_device, remote_port))
                except CommandError as exc:
                    conflicts.append(f'Conflict, skipped: {exc}')
            new = [item for item in plan if item['status'] == 'new']
            summary = (f'New links: {len(new)}. Unchanged: {len(plan) - len(new)}. '
                       f'Unmatched: {len(unmatched)}. Conflicts: {len(conflicts)}. Not trusted: {len(untrusted)}.')
            self.stdout.write(summary if options['apply'] else 'Preview. ' + summary)
            links = [f"Link {item['device_a']} {item['port_a']} <-> {item['device_b']} {item['port_b']} "
                     '(matched by name)' for item in new]
            for line in links + untrusted + conflicts + unmatched:
                self.stdout.write('  ' + printable(line))
            if options['apply']:
                apply_link_plan(plan)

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
                raise CommandError(f'Interface {printable(local_iface)}: incomplete neighbour entry '
                                   '(chassis.name or port.descr is missing).')
            neighbors.append((local_iface, fields['chassis.name'], fields['port.descr']))
        return neighbors
