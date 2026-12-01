import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from infra.models import Address, Change
from infra.topology import match_device_by_identifier

MAC_RE = re.compile(r'([0-9a-f]{2}:){5}[0-9a-f]{2}')


class Command(BaseCommand):
    help = ('Sync IP addresses from a dnsmasq-format DHCP lease file '
            '(<epoch> <mac> <ip> <hostname-or-*> <client-id-or-*>). Preview by default.')

    def add_arguments(self, parser):
        parser.add_argument('lease_path')
        parser.add_argument('--apply', action='store_true', help='Write the changes; default is preview only.')

    def handle(self, *args, **options):
        leases = self.read_leases(Path(options['lease_path']))
        with transaction.atomic():
            plan = self.build_plan(leases)
            counts = {status: sum(1 for item in plan if item['status'] == status)
                     for status in ('update', 'create', 'unchanged', 'unmatched')}
            summary = (f"Updated: {counts['update']}. New: {counts['create']}. "
                      f"Unchanged: {counts['unchanged']}. Unmatched: {counts['unmatched']}.")
            if not options['apply']:
                self.stdout.write('Preview. ' + summary)
                for item in plan:
                    if item['status'] == 'unmatched':
                        self.stdout.write(f"  Unmatched: {item['mac']} {item['ip']} {item['hostname'] or '—'}")
                return
            for item in plan:
                if item['status'] == 'update':
                    address = item['address']
                    before = f"{address.role}: {address.mac} {address.ip}"
                    address.ip = item['ip']
                    address.save()
                    after = f"{address.role}: {address.mac} {address.ip}"
                    Change.objects.create(device=address.device, actor=None,
                                          before=f'DHCP — {before}', after=after)
                elif item['status'] == 'create':
                    Address.objects.create(device=item['device'], ip=item['ip'], mac=item['mac'], role='dhcp')
            self.stdout.write(summary)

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
            mac, ip = fields[1].lower(), fields[2]
            hostname = fields[3] if len(fields) > 3 and fields[3] != '*' else ''
            if not MAC_RE.fullmatch(mac):
                raise CommandError(f'Row {index}: invalid MAC address {fields[1]!r}.')
            try:
                Address(ip=ip).clean_fields(exclude=['device'])
            except Exception as exc:
                raise CommandError(f'Row {index}: invalid IP address {ip!r}.') from exc
            leases.append({'mac': mac, 'ip': ip, 'hostname': hostname})
        return leases

    def build_plan(self, leases):
        plan = []
        for lease in leases:
            mac, ip, hostname = lease['mac'], lease['ip'], lease['hostname']
            existing = Address.objects.select_related('device').select_for_update().filter(mac=mac).first()
            if existing:
                conflict = Address.objects.exclude(pk=existing.pk).filter(ip=ip).exclude(device=existing.device).first()
                if conflict:
                    raise CommandError(f'{mac}: address {ip} is already assigned to another device in the inventory.')
                plan.append({'status': 'unchanged' if existing.ip == ip else 'update',
                            'mac': mac, 'ip': ip, 'hostname': hostname, 'address': existing})
                continue
            if Address.objects.filter(ip=ip).exists():
                raise CommandError(f'{mac}: address {ip} is already assigned to another device in the inventory.')
            device = None
            if hostname:
                device = match_device_by_identifier(hostname)
            plan.append({'status': 'create' if device else 'unmatched',
                        'mac': mac, 'ip': ip, 'hostname': hostname, 'device': device})
        return plan
