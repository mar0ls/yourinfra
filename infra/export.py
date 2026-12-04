"""Inventory serialisation for the export command."""
from django.utils import timezone

from .models import Device, NetworkLink, Rack, Subnet, Vlan

CSV_FIELDS = ('asset_id', 'name', 'vendor', 'model', 'serial', 'service_tag', 'location', 'ip', 'role')
CSV_MAX_BYTES = 64 * 1024
CSV_MAX_ROWS = 200


def _rack(rack):
    return None if rack is None else {'name': rack.name, 'location': rack.location}


def _address(address):
    return {'ip': address.ip, 'mac': address.mac or None, 'role': address.role}


def _port(port):
    return {'name': port.name, 'vlan': port.vlan_id, 'revision': port.revision}


def _service(service):
    return {'name': service.name, 'uptime_id': service.uptime_id, 'interval': service.interval}


def _device(device):
    return {
        'asset_id': device.asset_id,
        'name': device.name,
        'vendor': device.vendor,
        'model': device.model,
        'serial': device.serial,
        'service_tag': device.service_tag,
        'location': device.location,
        'rack': _rack(device.rack),
        'start_u': device.start_u,
        'height_u': device.height_u,
        'face': device.face,
        'notes': device.notes,
        'management_url': device.management_url or None,
        'warranty_until': device.warranty_until.isoformat() if device.warranty_until else None,
        'revision': device.revision,
        'addresses': [_address(address) for address in sorted(device.addresses.all(), key=lambda row: row.pk)],
        'ports': [_port(port) for port in device.network_ports.all()],
        'services': [_service(service) for service in device.services.all()],
    }


def _link_end(port):
    return {'asset_id': port.device.asset_id, 'port': port.name}


def inventory_document():
    """Everything the application records, except accounts, tokens and history."""
    devices = (Device.objects.select_related('rack')
               .prefetch_related('addresses', 'network_ports', 'services')
               .order_by('asset_id', 'pk'))
    links = NetworkLink.objects.select_related('port_a__device', 'port_b__device').order_by('pk')
    return {
        'format': 'yourinfra-inventory',
        'version': 1,
        'generated_at': timezone.now().isoformat(),
        'racks': [{'name': rack.name, 'location': rack.location, 'units': rack.units}
                  for rack in Rack.objects.order_by('location', 'name')],
        'vlans': [{'id': vlan.pk, 'name': vlan.name, 'revision': vlan.revision}
                  for vlan in Vlan.objects.order_by('id')],
        'subnets': [{'cidr': subnet.cidr, 'name': subnet.name, 'vlan': subnet.vlan_id}
                    for subnet in Subnet.objects.order_by('cidr')],
        'devices': [_device(device) for device in devices],
        'links': [{'a': _link_end(link.port_a), 'b': _link_end(link.port_b)} for link in links],
    }


def csv_rows():
    """Rows in the importer's format, plus what that format cannot carry."""
    rows, warnings = [], []
    serials, service_tags = {}, {}
    multiple_ips = mac_only = 0
    for device in Device.objects.prefetch_related('addresses').order_by('asset_id', 'pk'):
        addresses = sorted(device.addresses.all(), key=lambda row: row.pk)
        ips = [address for address in addresses if address.ip]
        if len(ips) > 1:
            multiple_ips += 1
        if addresses and not ips:
            mac_only += 1
        preferred = next((address for address in ips if address.role == 'management'), None)
        if preferred is None and ips:
            preferred = ips[0]
        for value, seen in ((device.serial, serials), (device.service_tag, service_tags)):
            if value:
                seen[value] = seen.get(value, 0) + 1
        rows.append([device.asset_id, device.name, device.vendor, device.model, device.serial,
                     device.service_tag, device.location, preferred.ip if preferred else '',
                     preferred.role if preferred else ''])
    if len(rows) > CSV_MAX_ROWS:
        warnings.append(f'CSV import accepts at most {CSV_MAX_ROWS} rows; this file has {len(rows)}.')
    if multiple_ips:
        warnings.append(f'{multiple_ips} device(s) have more than one IP address; the CSV keeps one.')
    if mac_only:
        warnings.append(f'{mac_only} device(s) have only MAC addresses; the CSV leaves ip and role empty.')
    duplicates = sorted({value for value, count in serials.items() if count > 1}
                        | {value for value, count in service_tags.items() if count > 1})
    if duplicates:
        warnings.append(f'Serial numbers or Service Tags are shared by several devices: {", ".join(duplicates)}.')
    return rows, warnings
