import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from infra.console import printable
from infra.models import Address, Change
from infra.topology import match_device_by_identifier

MAC_RE = re.compile(r'([0-9a-f]{2}:){5}[0-9a-f]{2}')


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
        leases = self.read_leases(Path(options['lease_path']))
        with transaction.atomic():
            plan = self.build_plan(leases, options['trust_hostnames'])
            counts = {status: sum(1 for item in plan if item['status'] == status)
                      for status in ('update', 'create', 'untrusted', 'unchanged', 'unmatched', 'conflict')}
            summary = (f"Updated: {counts['update']}. New: {counts['create']}. Unchanged: {counts['unchanged']}. "
                       f"Unmatched: {counts['unmatched']}. Conflicts: {counts['conflict']}. "
                       f"Not trusted: {counts['untrusted']}.")
            self.stdout.write(summary if options['apply'] else 'Preview. ' + summary)
            for item in plan:
                if item['status'] != 'unchanged':
                    self.stdout.write('  ' + printable(self.describe(item)))
            if options['apply']:
                self.apply(plan)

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
        if item['status'] == 'conflict':
            return f"Conflict, skipped: {mac} {ip}: {item['reason']}"
        return f"Unmatched: {mac} {ip} {item['hostname'] or '—'}"

    @staticmethod
    def apply(plan):
        for item in plan:
            if item['status'] == 'update':
                address = item['address']
                before = f'{address.role}: {address.mac} {address.ip}'
                address.ip = item['ip']
                address.save()
                after = f'{address.role}: {address.mac} {address.ip}'
                Change.objects.create(device=address.device, actor=None, before=f'DHCP — {before}', after=after)
            elif item['status'] == 'create':
                Address.objects.create(device=item['device'], ip=item['ip'], mac=item['mac'], role='dhcp')

    @staticmethod
    def read_leases(path):
        try:
            raw = path.read_text(encoding='utf-8')
        except OSError as exc:
            raise CommandError(f'Cannot read the file: {exc}') from exc
        leases = []
        for index, line in enumerate(raw.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            fields = line.split()
            if len(fields) < 3:
                raise CommandError(f'Row {index}: expected at least <expiry> <mac> <ip>.')
            mac = fields[1].lower()
            hostname = fields[3] if len(fields) > 3 and fields[3] != '*' else ''
            if not MAC_RE.fullmatch(mac):
                raise CommandError(f'Row {index}: invalid MAC address {fields[1]!r}.')
            try:
                address = Address(ip=fields[2])
                address.clean_fields(exclude=['device'])
            except Exception as exc:
                raise CommandError(f'Row {index}: invalid IP address {fields[2]!r}.') from exc
            leases.append({'mac': mac, 'ip': address.ip, 'hostname': hostname})
        return leases

    def build_plan(self, leases, trust_hostnames=False):
        plan = []
        claimed = {}  # IPs and MACs already planned for writing by an earlier lease
        for lease in leases:
            item = self.plan_lease(lease, trust_hostnames)
            if item['status'] in ('update', 'create'):
                repeated = claimed.get(lease['ip']) or claimed.get(lease['mac'])
                if repeated:
                    item = {**lease, 'status': 'conflict', 'reason': f'the file already lists it for {repeated}'}
                else:
                    claimed[lease['ip']] = claimed[lease['mac']] = lease['mac']
            plan.append(item)
        return plan

    @staticmethod
    def plan_lease(lease, trust_hostnames):
        mac, ip = lease['mac'], lease['ip']
        existing = Address.objects.select_related('device').select_for_update().filter(mac=mac).first()
        holders = Address.objects.select_related('device').filter(ip=ip)
        if existing:
            holders = holders.exclude(pk=existing.pk).exclude(device=existing.device)
        holder = holders.first()
        if holder:
            return {**lease, 'status': 'conflict', 'reason': f'the IP is already recorded on {holder.device}'}
        if existing:
            return {**lease, 'status': 'unchanged' if existing.ip == ip else 'update', 'address': existing}
        device = match_device_by_identifier(lease['hostname']) if lease['hostname'] else None
        status = 'unmatched' if device is None else 'create' if trust_hostnames else 'untrusted'
        return {**lease, 'status': status, 'device': device}
