from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from infra.console import printable
from infra.models import Address, Change, Device
from infra.proxmox import fetch_guests
from infra.topology import match_device_by_identifier


class Command(BaseCommand):
    help = ('Sync VM/container inventory and NIC MAC addresses from a Proxmox VE cluster '
            '(read-only; needs YOURINFRA_PROXMOX_URL/_TOKEN/_FINGERPRINT). Preview by default.')

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Write the changes; default is preview only.')

    def handle(self, *args, **options):
        try:
            guests = fetch_guests()
        except (OSError, ValueError) as exc:
            raise CommandError(f'Could not read from Proxmox: {printable(exc)}') from exc
        with transaction.atomic():
            plan = self.build_plan(guests)
            counts = {status: sum(1 for item in plan if item['status'] == status)
                     for status in ('create', 'update', 'unchanged')}
            summary = (f"New devices: {counts['create']}. Updated: {counts['update']}. "
                      f"Unchanged: {counts['unchanged']}.")
            self.stdout.write(summary if options['apply'] else 'Preview. ' + summary)
            for item in plan:
                if item['status'] != 'unchanged':
                    self.stdout.write('  ' + printable(self.describe(item)))
            if not options['apply']:
                return
            for item in plan:
                if item['status'] == 'create':
                    device = Device.objects.create(
                        asset_id=item['asset_id'], name=item['name'],
                        notes=f"Proxmox: {item['node']}/{item['kind']} vmid={item['vmid']}, state={item['status_text']}",
                    )
                    for mac in item['new_macs']:
                        Address.objects.create(device=device, mac=mac, role=f"proxmox-{item['kind']}")
                elif item['status'] == 'update':
                    device = item['device']
                    for mac in item['new_macs']:
                        before = f'{device.name}: MAC {mac} missing'
                        Address.objects.create(device=device, mac=mac, role=f"proxmox-{item['kind']}")
                        Change.objects.create(device=device, actor=None, before=before,
                                              after=f'Proxmox — added MAC {mac} ({item["node"]}/{item["kind"]})')

    @staticmethod
    def describe(item):
        guest = f"{item['kind']} {item['vmid']} on {item['node']}"
        macs = ', '.join(item['new_macs']) or 'none'
        if item['status'] == 'create':
            return f"New device {item['asset_id']} {item['name']} ({guest}), MAC: {macs}"
        return f"Add to {item['device']}: MAC {macs} ({guest}, matched by {item['matched_by']})"

    def build_plan(self, guests):
        plan = []
        for guest in guests:
            asset_id = f'PVE-{guest["vmid"]}'
            device, matched_by = None, ''
            if guest['macs']:
                existing = (Address.objects.select_related('device')
                            .filter(mac__in=guest['macs']).first())
                if existing:
                    device, matched_by = existing.device, 'MAC'
            if device is None:
                device = Device.objects.filter(asset_id__iexact=asset_id).first()
                matched_by = 'asset ID'
            if device is None:
                device = match_device_by_identifier(guest['name'])
                matched_by = 'name'
            if device is None:
                plan.append({'status': 'create', 'asset_id': asset_id, 'name': guest['name'],
                            'node': guest['node'], 'kind': guest['kind'], 'vmid': guest['vmid'],
                            'status_text': guest['status'], 'new_macs': guest['macs']})
                continue
            known_macs = set(device.addresses.values_list('mac', flat=True))
            new_macs = [mac for mac in guest['macs'] if mac not in known_macs]
            plan.append({'status': 'update' if new_macs else 'unchanged', 'device': device, 'matched_by': matched_by,
                        'node': guest['node'], 'kind': guest['kind'], 'vmid': guest['vmid'],
                        'new_macs': new_macs})
        return plan
