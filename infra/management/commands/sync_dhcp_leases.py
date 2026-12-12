from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from infra.console import printable
from infra.dhcp import apply_plan, build_plan, parse_leases


class Command(BaseCommand):
    help = ('Sync IP addresses from a dnsmasq-format DHCP lease file '
            '(<epoch> <mac> <ip> <hostname-or-*> <client-id-or-*>). Preview by default.')

    def add_arguments(self, parser):
        parser.add_argument('lease_path')
        parser.add_argument('--apply', action='store_true', help='Write the changes; default is preview only.')
        parser.add_argument('--trust-hostnames', action='store_true',
                            help='Add unknown MAC addresses to the device named by the lease hostname. Hostnames are '
                                 'chosen by the devices themselves, so without this they are only reported.')

    def handle(self, *args, **options):
        try:
            leases = parse_leases(Path(options['lease_path']).read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        with transaction.atomic():
            plan = build_plan(leases, options['trust_hostnames'], lock=options['apply'])
            counts = {status: sum(1 for item in plan if item['status'] == status)
                      for status in ('update', 'create', 'untrusted', 'unchanged', 'unmatched', 'conflict', 'expired', 'duplicate')}
            summary = (f"Updated: {counts['update']}. New: {counts['create']}. Unchanged: {counts['unchanged']}. "
                       f"Unmatched: {counts['unmatched']}. Conflicts: {counts['conflict']}. "
                       f"Not trusted: {counts['untrusted']}. Expired: {counts['expired']}. "
                       f"Duplicate rows: {counts['duplicate']}.")
            self.stdout.write(summary if options['apply'] else 'Preview. ' + summary)
            for item in plan:
                if item['status'] != 'unchanged':
                    self.stdout.write('  ' + printable(self.describe(item)))
            if options['apply']:
                apply_plan(plan)

    @staticmethod
    def describe(item):
        mac, ip = item['mac'], item['ip']
        if item['status'] == 'update':
            return f"Update {item['address'].device}: {mac} {item['address'].ip} -> {ip} (matched by MAC)"
        if item['status'] == 'create':
            return f"Add to {item['device']}: {mac} {ip} (matched by hostname {item['hostname']})"
        if item['status'] == 'untrusted':
            return (f"Not added, hostnames are not trusted: {mac} {ip} would go to {item['device']} "
                    f"(hostname {item['hostname']}); use --trust-hostnames")
        if item['status'] == 'expired':
            return f"Expired, skipped: {mac} {ip}"
        if item['status'] == 'duplicate':
            return f"Duplicate row, skipped: {mac} {ip}"
        if item['status'] == 'conflict':
            return f"Conflict, skipped: {mac} {ip}: {item['reason']}"
        return f"Unmatched: {mac} {ip} {item['hostname'] or '—'}"
