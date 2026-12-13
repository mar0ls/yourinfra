"""Inventory serialisation for the export command."""
from django.utils import timezone

from .importer import COLUMNS, FORMULA_START
from .models import Device, NetworkLink, Rack, Subnet, Vlan

CSV_FIELDS = COLUMNS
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
        'subnets': [{'cidr': subnet.cidr, 'name': subnet.name, 'vlan': subnet.vlan_id,
                     'reservations': subnet.reservations}
                    for subnet in Subnet.objects.order_by('cidr')],
        'devices': [_device(device) for device in devices],
        'links': [{'a': _link_end(link.port_a), 'b': _link_end(link.port_b)} for link in links],
    }


def spreadsheet_safe(value):
    """Keep a spreadsheet from evaluating a cell; the importer removes the apostrophe again."""
    value = '' if value is None else str(value)
    return f"'{value}" if value.startswith(FORMULA_START) else value


def csv_rows():
    """Rows in the importer's format, plus what that format cannot carry."""
    rows, warnings = [], []
    serials, service_tags = {}, {}
    multiple = 0
    for device in Device.objects.select_related('rack').prefetch_related('addresses').order_by('asset_id', 'pk'):
        addresses = sorted(device.addresses.all(), key=lambda row: row.pk)
        if len(addresses) > 1:
            multiple += 1
        # The management address first, then the first one with an IP.
        preferred = min(addresses, key=lambda row: (row.role != 'management', not row.ip, row.pk), default=None)
        for value, seen in ((device.serial, serials), (device.service_tag, service_tags)):
            if value:
                seen[value] = seen.get(value, 0) + 1
        placed = device.rack_id is not None
        values = {
            'asset_id': device.asset_id, 'name': device.name, 'vendor': device.vendor, 'model': device.model,
            'serial': device.serial, 'service_tag': device.service_tag, 'location': device.location,
            'rack': str(device.rack) if placed else '', 'start_u': device.start_u if placed else '',
            'height_u': device.height_u, 'face': device.face,
            'warranty_until': device.warranty_until.isoformat() if device.warranty_until else '',
            'management_url': device.management_url, 'notes': device.notes,
            'ip': preferred.ip if preferred and preferred.ip else '', 'mac': preferred.mac if preferred else '',
            'role': preferred.role if preferred else '',
        }
        rows.append([spreadsheet_safe(values[column]) for column in CSV_FIELDS])
    if len(rows) > CSV_MAX_ROWS:
        warnings.append(f'CSV import accepts at most {CSV_MAX_ROWS} rows; this file has {len(rows)}.')
    if multiple:
        warnings.append(f'{multiple} device(s) have more than one address; the CSV keeps one.')
    duplicates = sorted({value for value, count in serials.items() if count > 1}
                        | {value for value, count in service_tags.items() if count > 1})
    if duplicates:
        warnings.append(f'Serial numbers or Service Tags are shared by several devices: {", ".join(duplicates)}.')
    return rows, warnings
