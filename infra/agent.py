"""The assistant's agent: a model works through tools that read the inventory and propose changes.

The model never writes. A propose_* tool checks its arguments with the code the CSV import, the port
form and the move command use, and returns a signed proposal that the person saves from the chat.
Each turn is bounded by a number of steps and a time limit.
"""
import json
import logging
import re
import secrets
import time
from collections import Counter
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import urlsplit

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.db.models.functions import Upper

from . import arpssh, audit, busy, macvendor, metrics, netscan
from .assistant import ModelError, ReplyError, arp_sources, model_reply, parse_reply, time_limit, vision_config
from .evidence import (EVIDENCE_FIELDS, FIELD_LABELS, GROUNDED, MAC_TEXT, addresses_in, comparable_reading, grounded,
                       labeled_readings, pad_macs, proposal_evidence, unclear_photo_fields, unused_addresses)
from .forms import MAX_PORT_RANGE, expand_port_names
from .importer import COLUMNS, check_row, describe_errors, plan_csv, rack_lookup
from .ipam import address_capacity, free_addresses, occupants_by_network, reservation_ranges
from .models import Address, Device, Rack, Subnet
from .rules import free_rack_starts
from .search import clean_query, device_filter

log = logging.getLogger('infra.auth')
PROMPT_VERSION = 'agent-v1'
PROMPT = (Path(__file__).parent / 'prompts' / f'{PROMPT_VERSION}.txt').read_text(encoding='utf-8')
PHOTO_PROMPT = (Path(__file__).parent / 'prompts' / 'photo-v1.txt').read_text(encoding='utf-8')
PHOTO_LIMIT = 900 * 1024  # the browser shrinks photos; the whole request may not exceed 1 MiB
PROPOSAL_SALT = 'infra.agent-proposal.v1'
PROPOSAL_MAX_AGE = 15 * 60
MAX_STEPS = 10  # tool calls; reminders and one malformed reply come on top
EXTRA_REPLIES = 4
CALL_LIMIT = 60  # seconds for one model call, unless the time limit of a turn is raised
OBSERVATION_LIMIT = 4000
HISTORY_TURNS = 4
# Notes are left out: pasted text could carry a secret into them unseen.
DEVICE_ARGS = tuple(column for column in COLUMNS if column != 'notes')
ASSET_PREFIX = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,19}')
# A finish that claims a proposal the turn did not make, in the languages the prompt is likely to be answered in.
CLAIMED_PROPOSAL = re.compile(r'propos|zapropon|przygotow|dodał|added|saved|zapisa', re.I)
# A small model writes "ip=192.0.2.5" or "serial: X" as the query.
FIELD_PREFIX = re.compile(r'\A\s*(?:ip|mac|serial|service[ _]tag|asset[ _]id|name|vendor|model)\s*[=:]\s*', re.I)


class ToolError(Exception):
    pass


class Seen(str):
    """Everything the model was given in this question; `person` is the part the person wrote."""

    def __new__(cls, text, person, *, photo_text='', written=''):
        seen = super().__new__(cls, text)
        seen.person = person
        seen.photo_text = photo_text
        seen.written = written
        return seen


def resolve_rack(ident):
    ident = str(ident or '').strip()
    if ident.startswith('#') and ident[1:].isdigit() and len(ident) <= 19:
        rack = Rack.objects.filter(pk=int(ident[1:])).first()
    else:
        pk = rack_lookup().get(ident.casefold())
        rack = Rack.objects.filter(pk=pk).first() if pk else None
    if rack is None:
        raise ToolError('No such rack. Use "#<id>" from list_racks.')
    return rack


def find_device(asset_id):
    device = Device.objects.select_related('rack').filter(asset_id__iexact=str(asset_id or '').strip()).first()
    if device is None:
        raise ToolError(f'No device has the asset ID "{asset_id}". Use search_devices.')
    return device


def continues_issued(asset_id, seen):
    """A new asset ID in the series of a prefix that next_asset_id returned in this question."""
    prefixes = set(re.findall(r'"([A-Z][A-Z0-9_]{0,19})-\d+"', seen))
    match = re.fullmatch(r'([A-Za-z][A-Za-z0-9_]{0,19})-\d+', asset_id)
    return bool(match) and match[1].upper() in prefixes


def device_summary(device):
    return {'asset_id': device.asset_id, 'name': device.name, 'vendor': device.vendor, 'model': device.model,
            'serial': device.serial, 'service_tag': device.service_tag, 'position': device.position,
            'addresses': [{'ip': address.ip or '', 'mac': address.mac, 'role': address.role}
                          for address in device.addresses.all()]}


def search_devices(user, args, seen=''):
    if not isinstance(args.get('query'), str):
        raise ToolError('query is one string, such as an IP, a MAC or a serial number. Search one value per call.')
    query = clean_query(FIELD_PREFIX.sub('', args['query']))
    if not query:
        raise ToolError('Give a query.')
    devices = list(Device.objects.select_related('rack').prefetch_related('addresses')
                   .filter(device_filter(query, Address)).distinct().order_by('name', 'pk')[:11])
    result = {'devices': [device_summary(device) for device in devices[:10]], 'more': len(devices) > 10}
    if not devices:
        # "The serial of SRV-01 is X": a small model searches for X, finds nothing and gives up.
        named = named_devices(getattr(seen, 'person', seen))
        if named:
            result['named_by_the_person'] = [device_summary(device) for device in named]
    return result


def named_devices(text):
    words = {word.upper() for word in re.findall(r'\b[A-Za-z][A-Za-z0-9_]{0,19}-\d+\b', text)}
    if not words:
        return []
    return list(Device.objects.annotate(upper=Upper('asset_id')).filter(upper__in=list(words)[:5])
                .prefetch_related('addresses'))


def get_device(user, args, seen=''):
    device = find_device(args.get('asset_id'))
    result = device_summary(device)
    result.update(location=device.location, rack=f'#{device.rack_id}' if device.rack_id else '',
                  start_u=device.start_u, height_u=device.height_u, face=device.face,
                  warranty_until=device.warranty_until.isoformat() if device.warranty_until else '',
                  management_url=device.management_url)
    if user.has_perm('infra.view_networkport'):
        names = list(device.network_ports.values_list('name', flat=True)[:101])
        result['ports'] = names[:100]
        result['more_ports'] = len(names) > 100
    return result


def list_racks(user, args, seen=''):
    racks = Rack.objects.annotate(devices=Count('device')).order_by('location', 'name')[:100]
    return {'racks': [{'rack': f'#{rack.pk}', 'name': str(rack), 'units': rack.units, 'devices': rack.devices}
                      for rack in racks]}


def free_units(user, args, seen=''):
    rack = resolve_rack(args.get('rack'))
    try:
        height = int(args.get('height', 1))
    except (TypeError, ValueError):
        raise ToolError('height is a whole number of units.') from None
    face = args.get('face') or 'both'
    if face not in ('front', 'rear', 'both') or not 1 <= height <= rack.units:
        raise ToolError(f'height is 1 to {rack.units}; face is front, rear or both.')
    taken = list(rack.device_set.values_list('start_u', 'height_u', 'face'))
    starts = free_rack_starts(rack.units, height, face, taken)
    return {'rack': f'#{rack.pk}', 'name': str(rack), 'height': height, 'face': face,
            'free_start_units': starts[:40], 'more': len(starts) > 40}


def list_networks(user, args, seen=''):
    subnets = list(Subnet.objects.select_related('vlan')[:100])
    inside = occupants_by_network(Address.objects.filter(ip__isnull=False))
    networks = []
    for subnet in subnets:
        network = subnet.network
        capacity = address_capacity(network, inside(network), reservation_ranges(network, subnet.reservations))
        # A small model garbles a 20-digit IPv6 count, and reads 10¹⁹ as 10^9, so large counts go in plain text.
        reserved, available = (count if count < 1_000_000 else f'about {count:.1e}'.replace('e+', ' x 10^')
                               for count in (capacity['reserved'], capacity['available']))
        networks.append({'cidr': subnet.cidr, 'name': subnet.name, 'vlan': subnet.vlan_id,
                         'recorded_addresses': capacity['used'], 'reserved_addresses': reserved,
                         'available_addresses': available})
    return {'networks': networks}


def free_ips(user, args, seen=''):
    try:
        cidr = str(ip_network(str(args.get('network', '')).strip(), strict=True))
    except ValueError:
        raise ToolError('network is a CIDR from list_networks, e.g. 192.0.2.0/24.') from None
    subnet = Subnet.objects.filter(cidr=cidr).first()
    if subnet is None:
        raise ToolError('This network is not recorded. Use list_networks.')
    count = min(max(int(args.get('count', 5) or 5), 1), 10)
    inside = occupants_by_network(Address.objects.filter(ip__isnull=False))
    return {'network': cidr, 'unrecorded': free_addresses(subnet.network, inside(subnet.network), count,
                                                    reservations=reservation_ranges(subnet.network, subnet.reservations)),
            'note': 'These are only the lowest ones, not all. Recorded IPs and configured reservations are skipped. '
                    'Check for undocumented hosts and DHCP pools.'}


def next_asset_id(user, args, seen=''):
    prefix = str(args.get('prefix', '')).strip().rstrip('-').upper()
    if not ASSET_PREFIX.fullmatch(prefix):
        raise ToolError(f'prefix is letters and digits. Prefixes in use: {", ".join(prefixes_in_use()) or "none yet"}. '
                        'Example: {"tool": "next_asset_id", "args": {"prefix": "DEV", "count": 3}}')
    pattern = re.compile(rf'{re.escape(prefix)}-(\d+)', re.I)
    numbers = [match for match in (pattern.fullmatch(value) for value in
               Device.objects.filter(asset_id__istartswith=f'{prefix}-').values_list('asset_id', flat=True)) if match]
    highest = max((int(match[1]) for match in numbers), default=0)
    width = max([2, *(len(match[1]) for match in numbers)])
    count = min(max(int(args.get('count', 1) or 1), 1), MAX_DEVICES)
    result = {'asset_id': f'{prefix}-{highest + 1:0{width}d}'}
    if count > 1:
        result['asset_ids'] = [f'{prefix}-{highest + number:0{width}d}' for number in range(1, count + 1)]
    if not numbers:
        result['prefixes_in_use'] = prefixes_in_use()
        if result['prefixes_in_use']:
            result['note'] = 'No device uses this prefix yet. Prefer a prefix in use for the same kind of device.'
    return result


def prefixes_in_use():
    counts = Counter(match[1].upper() for match in (re.fullmatch(r'([A-Za-z][A-Za-z0-9_]{0,19})-\d+', value)
                     for value in Device.objects.values_list('asset_id', flat=True).iterator()) if match)
    return [prefix for prefix, _ in counts.most_common(20)]


MAX_DEVICES = 50


def prepare_row(args, seen, ignored):
    """One device from the model, checked like a CSV import row."""
    if not isinstance(args, dict):
        raise ToolError('Each device is an object with fields.')
    unknown = sorted(set(args) - set(DEVICE_ARGS))
    if unknown:
        raise ToolError(f'Unknown fields: {", ".join(unknown)}. Allowed: {", ".join(DEVICE_ARGS)}.')
    row = {key: str(value).strip() for key, value in args.items() if value not in (None, '')}
    if not row.get('asset_id'):
        raise ToolError('asset_id is missing. Use the one the person gave, or call next_asset_id first, e.g. '
                        '{"tool": "next_asset_id", "args": {"prefix": "DEV"}}.')
    existing = Device.objects.filter(asset_id__iexact=row.get('asset_id', '')).first()
    made_up = [key for key in GROUNDED if row.get(key) and not grounded(key, row[key], seen)]
    if not existing and row.get('asset_id') and not grounded('asset_id', row['asset_id'], seen) \
            and not continues_issued(row['asset_id'], seen):
        made_up.insert(0, 'asset_id (use the one the person gave or call next_asset_id)')
    person = getattr(seen, 'person', seen)
    photo_text = getattr(seen, 'photo_text', '')
    written = getattr(seen, 'written', '')
    if row.get('model'):
        model = row['model']
        # A partial model name can be expanded from one explicitly labeled value.
        # With multiple possible source values, require an exact choice.
        typed_models = {value.strip() for value in labeled_readings(written, 'model') if value.strip()}
        exact = [value for value in sorted(typed_models) if value.casefold() == model.casefold()]
        matches = [value for value in sorted(typed_models) if '?' not in value and grounded('model', model, value)]
        if exact and '?' not in model:
            row['model'] = exact[0]
        elif len(matches) == 1:
            row['model'] = matches[0]
        elif not grounded('model', model, person) or (typed_models and not photo_text):
            made_up.append('model (copy it from the supplied text)')
    if photo_text:
        for key in EVIDENCE_FIELDS:
            value = row.get(key)
            if not value or grounded(key, value, written):
                continue
            readings = {comparable_reading(key, entry) for entry in labeled_readings(photo_text, key)}
            if readings and readings != {comparable_reading(key, value)}:
                raise ToolError(f'The photo has an unclear or conflicting {key}. '
                                'Leave it blank or ask the person to confirm the exact value.')
    height = row.get('height_u', '1')
    if height != '1' and not re.search(rf'(?<!\d){re.escape(height)}\s?(?:u|ru|he)\b', seen, re.I):
        made_up.append(f'height_u (the text does not say {height}U)')
    host = urlsplit(row.get('management_url', '')).hostname or ''
    if row.get('management_url') and not grounded('ip', host or row['management_url'], seen):
        made_up.append('management_url (its address)')
    if made_up:
        raise ToolError(f'Not found in the person\'s text or a tool result: {", ".join(made_up)}. '
                        'Leave out values you do not have.')
    if host and not row.get('ip') and not row.get('mac'):
        try:
            row.update(ip=str(ip_address(host)), role='management')
        except ValueError:
            pass
    if row.get('rack') and row.get('location'):
        ignored.append(f'{row.get("asset_id", "?")}: location (a device in a rack takes its position from the rack)')
        del row['location']
    if existing and not row.get('name'):
        row['name'] = existing.name
    if not any(char.isalnum() for char in row.get('name', '')) and row.get('asset_id'):
        if row.get('name'):
            ignored.append(f'{row["asset_id"]}: name "{row["name"]}" (the asset ID is used instead)')
        row['name'] = row['asset_id']
    if not row.get('rack'):
        dropped = [key for key in ('start_u', 'face') if row.pop(key, None)]
        if dropped:
            ignored.append(f'{row["asset_id"]}: {", ".join(dropped)} (no rack was given)')
    if row.get('rack'):
        rack = resolve_rack(row['rack'])
        person = getattr(seen, 'person', seen)
        if not any(grounded('rack', name, person) for name in (rack.name, str(rack), f'#{rack.pk}')):
            raise ToolError(f'The person did not name rack {rack} for this device. Leave out rack, start_u and '
                            'height_u unless the person says where the device is.')
        row['rack'] = str(rack)
    try:
        return check_row(row, rack_lookup())
    except ValidationError as exc:
        raise ToolError(describe_errors(exc, row)) from None


def recorded_elsewhere(row):
    """For a row that names no existing device: the device that already has its MAC or IP."""
    if Device.objects.filter(asset_id__iexact=row['asset_id']).exists():
        return None
    address = None
    if row.get('mac'):
        address = Address.objects.select_related('device').filter(mac=row['mac']).first()
    if address is None and row.get('ip'):
        address = Address.objects.select_related('device').filter(ip=row['ip']).first()
    return address


def device_card(user, rows, ignored, seen, recorded=()):
    try:
        plan = plan_csv(rows)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if any(item['action'] == 'update' for item in plan) and not user.has_perm('infra.change_device'):
        raise ToolError('This account cannot change existing devices.')
    if any('rack' in item['fields'] for item in plan) and not user.has_perm('infra.view_rack'):
        raise ToolError('This account cannot place devices in racks.')
    changes = [item for item in plan if item['action'] != 'skip']
    if not changes:
        return {'result': 'These devices already have these values; nothing to propose.',
                'differs_from_stored': {item['asset_id']: item['kept'] for item in plan if item['kept']},
                'already_recorded': list(recorded)}
    # Addresses found on other devices count as handled, so they are not reported as left out.
    used = ' '.join([*(str(value) for row in rows for value in row.values()), *recorded])
    shared = [f'{item["asset_id"]}: {", ".join(item["shared_with"])}' for item in plan if item['shared_with']]
    kept = [f'{item["asset_id"]}: {", ".join(item["kept"])}' for item in plan if item['kept']]
    evidence = proposal_evidence(changes, seen)
    if len(plan) == 1:
        item = plan[0]
        lines = [(FIELD_LABELS.get(key, key.replace('_', ' ').capitalize()), value) for key, value in item['shown']]
        if item['ip'] or item['mac']:
            lines.append(('Address', ' · '.join(filter(None, (item['ip'], item['mac'], item['role'])))))
        create = item['action'] == 'create'
        title = f'New device {item["asset_id"]} ({item["name"]})' if create else f'Fill in {item["asset_id"]} ({item["name"]})'
        return {'ignored': ignored, 'already_recorded': list(recorded), 'proposal': {
            'used': used, 'kind': 'device', 'payload': {'rows': rows, 'plan': plan}, 'title': title, 'lines': lines,
            'kept': item['kept'], 'shared_with': item['shared_with'], 'evidence': evidence,
            'target': item['pk'] or item['asset_id'].casefold(), 'update': not create, 'single': True}}
    created = sum(item['action'] == 'create' for item in plan)
    lines = []
    for item in changes:
        what = 'new' if item['action'] == 'create' else 'fill in: ' + ', '.join(key for key, _ in item['shown'])
        parts = [what, item['name'], item['ip'], item['mac']]
        lines.append((item['asset_id'], ' · '.join(filter(None, parts))))
    lines += [('Already recorded', entry) for entry in recorded]
    return {'ignored': ignored, 'already_recorded': list(recorded), 'proposal': {
        'used': used, 'kind': 'device', 'payload': {'rows': rows, 'plan': plan},
        'title': f'{len(changes)} devices: {created} new, {len(changes) - created} filled in',
        'lines': lines, 'evidence': evidence, 'kept': kept, 'shared_with': shared, 'target': 'batch', 'update': False, 'single': False}}


def propose_device(user, args, seen=''):
    # A small model adds a pasted list one device at a time and without IDs. Its place among the MAC
    # addresses of the text gives each one a number of its own, the same if it is proposed again.
    macs = list(dict.fromkeys(re.sub(r'[^0-9a-f]', '', mac) for mac in
                              MAC_TEXT.findall(getattr(seen, 'person', seen).lower())))
    mac = re.sub(r'[^0-9a-f]', '', str(args.get('mac', '')).lower())
    if not args.get('asset_id') and len(macs) > 1 and mac in macs:
        [args], seen = with_asset_ids(user, [args], seen, skip=macs.index(mac))
    ignored = []
    return device_card(user, [prepare_row(args, seen, ignored)], ignored, seen)


def with_asset_ids(user, given, seen, *, skip=0):
    """Number the devices of a list that came without an asset ID; the card shows the IDs before saving."""
    missing = [index for index, device in enumerate(given) if isinstance(device, dict) and not device.get('asset_id')]
    if not missing:
        return given, seen
    found = next_asset_id(user, {'prefix': 'DEV', 'count': skip + len(missing)})
    asset_ids = (found.get('asset_ids') or [found['asset_id']])[skip:]
    given = list(given)
    for index, asset_id in zip(missing, asset_ids, strict=False):
        given[index] = {**given[index], 'asset_id': asset_id}
    issued = ' '.join(f'"{asset_id}"' for asset_id in asset_ids)
    return given, Seen(f'{seen}\n{issued}', getattr(seen, 'person', seen), photo_text=getattr(seen, 'photo_text', ''),
                       written=getattr(seen, 'written', ''))


def propose_devices(user, args, seen=''):
    given = args.get('devices')
    if not isinstance(given, list) or not 1 <= len(given) <= MAX_DEVICES:
        raise ToolError(f'devices is a list of 1 to {MAX_DEVICES} device objects.')
    rows, ignored, recorded, problems = [], [], [], []
    given, seen = with_asset_ids(user, given, seen)
    for index, device in enumerate(given, 1):
        try:
            row = prepare_row(device, seen, ignored)
        except ToolError as exc:
            problems.append(f'device {index}: {exc}')
            continue
        holder = recorded_elsewhere(row)
        if holder:
            recorded.append(f'{" ".join(filter(None, (row.get("ip"), row.get("mac"))))} is on {holder.device.asset_id}')
        else:
            rows.append(row)
    if problems:
        raise ToolError(' '.join(problems[:5]) + (f' And {len(problems) - 5} more.' if len(problems) > 5 else ''))
    if not rows:
        return {'result': 'Every address is already recorded; nothing to propose.', 'already_recorded': recorded}
    return device_card(user, rows, ignored, seen, recorded)


def propose_ports(user, args, seen=''):
    device = find_device(args.get('asset_id'))
    given = args.get('names')
    given = [given] if isinstance(given, str) else given
    if not isinstance(given, list) or not given or not all(isinstance(name, str) for name in given):
        raise ToolError('names is a port name, a range such as ether[1-24], or a list of names.')
    names = []
    try:
        for name in given:
            names.extend(expand_port_names(name.strip()))
    except forms.ValidationError as exc:
        raise ToolError(' '.join(exc.messages)) from None
    if not names or len(names) > MAX_PORT_RANGE or any(not name or len(name) > 80 for name in names):
        raise ToolError(f'Give 1 to {MAX_PORT_RANGE} port names of at most 80 characters.')
    odd = [name for name in names if re.search(r'[\[\],\s]', name)]
    if odd:
        raise ToolError(f'Not a port name: {", ".join(odd)}. Write a range as name[1-4], or list the names one by one.')
    folded = [name.casefold() for name in names]
    taken = {name.casefold() for name in device.network_ports.values_list('name', flat=True)}
    clashes = [name for name in names if name.casefold() in taken]
    if clashes or len(set(folded)) != len(folded):
        raise ToolError(f'Already on the device or repeated: {", ".join(clashes) or "repeated names"}.')
    shown = ', '.join(names) if len(names) <= 6 else f'{names[0]}, {names[1]} … {names[-1]}'
    return {'proposal': {
        'kind': 'ports', 'payload': {'device': device.pk, 'names': names},
        'title': f'Add {len(names)} port{"" if len(names) == 1 else "s"} to {device.asset_id} ({device.name})',
        'lines': [('Ports', shown)], 'kept': [], 'shared_with': [], 'target': device.pk}}


def propose_move(user, args, seen=''):
    from .views import move_draft  # the move command and the agent share its checks
    device = find_device(args.get('asset_id'))
    rack = resolve_rack(args.get('rack'))
    try:
        unit = int(args.get('unit'))
        draft = move_draft(user, {'query': device.asset_id, 'rack': f'#{rack.pk}', 'unit': unit})
    except (TypeError, ValueError):
        raise ToolError('unit is a whole number.') from None
    except ValidationError as exc:
        raise ToolError(' '.join(exc.messages)) from None
    return {'proposal': {
        'kind': 'move', 'approval': draft['approval'],
        'title': f'Move {device.asset_id} ({device.name})',
        'lines': [('From', draft['before']), ('To', draft['after'])], 'kept': [], 'shared_with': [],
        'target': device.pk}}


SCAN_PREFIX = 'NET'
SCAN_TOOL = 'scan_network'
SCAN_HINT = ('You cannot scan the network in this question. If the person asks for a scan, finish and tell them '
             'to tick "Scan the network" below the question (an administrator enables it in Assistant settings).')


def compare_with_records(hosts):
    """(hosts to propose, what no longer matches the records). Addresses move; a card only fills gaps."""
    records = list(Address.objects.select_related('device').filter(
        Q(ip__in=[host['ip'] for host in hosts]) | Q(mac__in=[host['mac'] for host in hosts if host['mac']])))
    new, notices = [], []
    for host in hosts:
        same_mac = [record for record in records if host['mac'] and record.mac == host['mac']]
        same_ip = [record for record in records if record.ip == host['ip']]
        if same_mac:
            if not any(record.ip == host['ip'] for record in same_mac):
                record = same_mac[0]
                notices.append(f'{record.device.asset_id} ({host["mac"]}) is recorded at {record.ip or "no IP"} '
                               f'and now answers at {host["ip"]}.')
            continue
        others = [record for record in same_ip if record.mac]
        if same_ip and not (host['mac'] and len(others) == len(same_ip)):
            continue  # nothing to tell the two apart
        if same_ip:
            notices.append(f'{host["ip"]} is recorded for {others[0].device.asset_id} ({others[0].mac}), '
                           f'but {host["mac"]} answers there: replaced hardware or another device.')
        new.append(host)
    return new, notices


def scan_network(user, args, seen=''):
    try:
        cidr = str(ip_network(str(args.get('network', '')).strip(), strict=True))
    except ValueError:
        raise ToolError('network is a CIDR from list_networks, e.g. 192.0.2.0/24.') from None
    subnet = Subnet.objects.filter(cidr=cidr).first()
    if subnet is None:
        raise ToolError('This network is not recorded. Only recorded networks are scanned; use list_networks.')
    if subnet.scan_policy == 'off':
        raise ToolError('Scanning is turned off for this network in its settings under Networks.')
    try:
        with busy.scan(), metrics.Timer('network_scans'):
            return scanned_hosts(user, subnet, cidr, seen)
    except busy.Busy as exc:
        metrics.observe('network_scans', None, 'busy')
        raise ToolError(str(exc)) from None


def scanned_hosts(user, subnet, cidr, seen):
    log.info('network scan network=%s user=%r', cidr, user.get_username())
    unread = []

    def read_sources():
        table, errors = arpssh.collect(arp_sources())
        unread.extend(errors)
        return table

    try:
        network = netscan.private_network(cidr)
        excluded = reservation_ranges(network, subnet.scan_exclude)
        hosts = netscan.scan(network, read_sources, excluded, subnet.scan_gently)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    audit.record('scanned', subnet, f'{len(hosts)} host(s) found')
    unread = ' '.join(f'Not read: {error}.' for error in unread)
    new, notices = compare_with_records(hosts)
    counted = f'{len(hosts)} host(s) found in {cidr}, {len(hosts) - len(new)} already recorded'
    if not new:
        return {'result': f'{counted}; nothing to propose. {unread}'.strip(), 'notices': notices}
    # The rows are built here rather than by the model, which garbles long lists of addresses.
    asset_ids = next_asset_id(user, {'prefix': SCAN_PREFIX, 'count': min(len(new), MAX_DEVICES)})
    asset_ids = asset_ids.get('asset_ids') or [asset_ids['asset_id']]
    found, unknown = {}, ''
    if subnet.scan_policy == 'services':
        found, unknown = netscan.services([host['ip'] for host in new[:MAX_DEVICES]], subnet.scan_gently,
                                          max(time_limit() // 2, 30))
    rows = []
    for asset_id, host in zip(asset_ids, new, strict=False):
        name = host['name'].split('.')[0][:120]
        row = {'asset_id': asset_id, 'name': name if any(char.isalnum() for char in name) else host['ip'],
               'ip': host['ip'], 'role': 'lan', **({'mac': host['mac']} if host['mac'] else {})}
        if host['ip'] in found:
            row['notes'] = f'Services seen by a scan: {", ".join(found[host["ip"]])}'
        try:
            rows.append(check_row(row, {}))
        except ValidationError:
            rows.append(check_row({**row, 'name': host['ip']}, {}))
    result = device_card(user, rows, [], seen)
    result['proposal']['evidence'] = []
    ports = [f'{host["ip"]}: {", ".join(map(str, host["ports"]))}' for host in new[:MAX_DEVICES] if host['ports']]
    if ports:
        result['proposal']['lines'].append(('Open ports', '; '.join(ports)))
    if len(rows) > 1:  # the card of a single device shows its notes
        result['proposal']['lines'] += [(f'Services on {ip}', ', '.join(entries)) for ip, entries in found.items()]
    if unknown:
        result['proposal']['lines'].append(('Services', f'incomplete: {unknown}'))
    more = f' Only the first {MAX_DEVICES} are on the card.' if len(new) > MAX_DEVICES else ''
    seen_by = {}
    for host in new[:MAX_DEVICES]:
        if host['seen_by']:
            seen_by.setdefault(host['seen_by'], []).append(host['ip'])
    result['proposal']['lines'] += [(f'In the ARP table of {name}', ', '.join(ips)) for name, ips in seen_by.items()]
    result['result'] = f'{counted}, {len(new)} new.{more} {unread}'.strip()
    result['notices'] = notices
    return result


MAC_LOOKUPS = 10  # per question


def mac_vendors(text):
    """Vendors of the MAC addresses in the person's text, looked up before the model starts."""
    found = []
    for mac in addresses_in(text):
        if ':' not in mac or len(mac) != 17 or len(found) >= MAC_LOOKUPS:
            continue
        try:
            prefix, name, note = macvendor.vendor(mac)
        except (ValueError, OSError):
            name, note = None, 'the lookup failed'
        found.append({'mac': mac, 'vendor': name or 'unknown', 'note': note})
    return found


TOOLS = {
    'search_devices': (('infra.view_device',), search_devices,
                       'Find devices by asset ID, name, serial, Service Tag, vendor, model, IP or MAC. args: {query}'),
    'get_device': (('infra.view_device',), get_device, 'One device with its fields, addresses and ports. args: {asset_id}'),
    'list_racks': (('infra.view_device', 'infra.view_rack'), list_racks, 'Racks with their IDs and sizes. args: {}'),
    'free_units': (('infra.view_device', 'infra.view_rack'), free_units,
                   'Start units where a device of this height fits. args: {rack, height, face?}'),
    'list_networks': (('infra.view_device', 'infra.view_subnet'), list_networks, 'Recorded IP networks with recorded, reserved and available address counts. args: {}'),
    'free_ips': (('infra.view_device', 'infra.view_subnet'), free_ips,
                 'Lowest unrecorded addresses of a network. args: {network, count?}'),
    'next_asset_id': (('infra.view_device',), next_asset_id,
                      'Next free asset IDs for a prefix; for a new prefix it lists the prefixes in use. '
                      'args: {prefix, count?}'),
    'propose_device': (('infra.view_device', 'infra.add_device', 'infra.add_address'), propose_device,
                       'Propose a new device, or filling empty fields of an existing one. args: {asset_id, name, '
                       'vendor?, model?, serial?, service_tag?, location?, rack?, start_u?, height_u? (default 1), face?, '
                       'warranty_until? (YYYY-MM-DD), management_url?, ip?, mac?, role?}'),
    'propose_devices': (('infra.view_device', 'infra.add_device', 'infra.add_address'), propose_devices,
                        'Propose several devices at once, e.g. from arp -a or a list; one card for all. '
                        'Devices whose MAC or IP is already recorded are left out and reported. '
                        f'args: {{devices: [up to {MAX_DEVICES} objects with the propose_device fields]}}'),
    'propose_ports': (('infra.view_device', 'infra.view_networkport', 'infra.add_networkport'), propose_ports,
                      'Propose adding ports to a device. args: {asset_id, names} (e.g. "ether[1-24]")'),
    'propose_move': (('infra.view_device', 'infra.change_device', 'infra.view_rack'), propose_move,
                     'Propose moving a device to a rack position. args: {asset_id, rack, unit}'),
    SCAN_TOOL: (('infra.view_device', 'infra.view_subnet', 'infra.add_device', 'infra.add_address'), scan_network,
                'Look for hosts in a recorded private network; the ones not recorded come back as a card. '
                'Call it once, then finish. args: {network}'),
}


def available_tools(user):
    return {name: tool for name, tool in TOOLS.items() if user.has_perms(tool[0])}


def sign(user, proposal):
    proposal['token'] = signing.dumps({'user': user.pk, 'kind': proposal['kind'], **proposal.pop('payload')},
                                      salt=PROPOSAL_SALT, compress=True)
    return proposal


def load_proposal(user, token):
    data = signing.loads(token, salt=PROPOSAL_SALT, max_age=PROPOSAL_MAX_AGE)
    if data.get('user') != user.pk:
        raise signing.BadSignature
    return data


CARDS_SESSION_KEY = 'agent_cards'
CARDS_KEPT = 30


def keep_cards(session, proposals):
    """Remember card tokens under short IDs, so that an edit link does not carry the record in its URL."""
    cards = session.get(CARDS_SESSION_KEY, {})
    for proposal in proposals:
        if proposal.get('token'):
            proposal['edit_id'] = secrets.token_urlsafe(8)
            cards[proposal['edit_id']] = proposal['token']
    session[CARDS_SESSION_KEY] = dict(list(cards.items())[-CARDS_KEPT:])


def card_rows(request, edit_id):
    """The planned rows of a device card from this session, or None."""
    token = request.session.get(CARDS_SESSION_KEY, {}).get(edit_id or '')
    try:
        data = load_proposal(request.user, token or '')
    except signing.BadSignature:
        return None
    return data['plan'] if data.get('kind') == 'device' else None


def photo_type(data):
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def read_photo(upload):
    """The text a vision model reads from an uploaded photo. Raises ValueError with a message for the person."""
    config = vision_config()
    if config is None:
        raise ValueError('Reading photos is not set up. Set YOURINFRA_VISION_MODEL.')
    data = upload.read(PHOTO_LIMIT + 1)
    if len(data) > PHOTO_LIMIT:
        raise ValueError(f'The photo is larger than {PHOTO_LIMIT // 1024} KiB.')
    mime = photo_type(data)
    if mime is None:
        raise ValueError('The photo must be a JPEG, PNG or WebP image.')
    try:
        content = model_reply(config, PHOTO_PROMPT, [{'role': 'user', 'content': 'Transcribe the text in this photo.'}],
                              images=[(mime, data)], max_tokens=800, timeout=60, context=8192)
        text = parse_reply(content).get('text', '')
    except ModelError as exc:
        raise ValueError(str(exc)) from None
    except OSError:
        raise ValueError('The model could not be reached to read the photo.') from None
    except (ValueError, AttributeError):
        raise ValueError('The model did not return the text of the photo.') from None
    text = str(text).strip()[:3000]
    if not text:
        raise ValueError('No text was found in the photo.')
    return text


def brief(observation):
    if 'error' in observation:
        return f'error: {observation["error"]}'[:160]
    if 'result' in observation and 'proposal' in observation:
        return observation['result'][:160]
    if 'proposal' in observation:
        return f'proposed: {observation["proposal"]["title"]}'
    if 'devices' in observation:
        return f'{len(observation["devices"])} device(s) found'
    if 'racks' in observation:
        return f'{len(observation["racks"])} rack(s)'
    if 'networks' in observation:
        return f'{len(observation["networks"])} network(s)'
    if 'free_start_units' in observation:
        return f'free units: {", ".join(map(str, observation["free_start_units"][:8])) or "none"}'
    if 'unrecorded' in observation:
        return f'unrecorded: {", ".join(observation["unrecorded"]) or "none"}'
    if 'result' in observation:
        return observation['result'][:160]
    if 'asset_ids' in observation:
        return f'{observation["asset_ids"][0]} … {observation["asset_ids"][-1]}'
    if 'asset_id' in observation and 'name' not in observation:
        return observation['asset_id']
    return 'done'


def history_messages(thread):
    messages = []
    for turn in [turn for turn in thread if turn.get('agent')][-HISTORY_TURNS:]:
        messages.append({'role': 'user', 'content': turn['question']})
        messages.append({'role': 'assistant', 'content': json.dumps(
            {'tool': 'finish', 'args': {'summary': turn['summary']}})})
    return messages


def run(config, user, question, thread=(), online=False, *, photo_text='', written='', scan=False):
    question, written = pad_macs(question), pad_macs(written)
    tools = available_tools(user)
    if not scan:
        tools.pop(SCAN_TOOL, None)
    system = PROMPT.replace('{tools}', '\n'.join(f'- {name}: {tool[2]}' for name, tool in tools.items()))
    if SCAN_TOOL not in tools:
        system += f'\n{SCAN_HINT}\n'
    messages = [*history_messages(thread), {'role': 'user', 'content': question}]
    seen = [message['content'] for message in messages if message['role'] == 'user']
    person = list(seen)
    written = written or (question if not photo_text else '')
    vendors = mac_vendors(question) if online else []
    if vendors:
        looked_up = 'MAC vendors looked up online by the person\'s choice: ' + json.dumps(vendors)
        messages[-1] = {'role': 'user', 'content': f'{question}\n\n{looked_up}'}
        seen.append(looked_up)
    result = {'summary': '', 'steps': [], 'proposals': [], 'stopped': '',
              'unclear_photo_fields': unclear_photo_fields(photo_text)}
    limit = time_limit()
    call_limit = max(CALL_LIMIT, limit * 2 // 3)
    deadline = time.monotonic() + limit
    repeats, malformed, nudged = Counter(), 0, set()
    failed = {}  # propose_* tools whose last call was refused
    notices = []
    scanned = ''  # what the scan found, once it has made the card for its hosts
    unscanned = ''  # why a scan the model asked for did not run
    for _ in range(MAX_STEPS + EXTRA_REPLIES):
        remaining = deadline - time.monotonic()
        if remaining < 5:
            result['stopped'] = 'The time limit for one question was reached.'
            break
        try:
            content = model_reply(config, system, messages, max_tokens=1500, timeout=min(remaining, call_limit), context=16384)
            action = parse_reply(content)
            if not isinstance(action, dict) or not isinstance(action.get('tool'), str) or \
                    not isinstance(action.get('args', {}), dict):
                raise ValueError
        except ModelError as exc:
            result['stopped'] = str(exc)
            break
        except OSError as exc:
            slow = isinstance(exc, TimeoutError) or isinstance(getattr(exc, 'reason', None), TimeoutError)
            result['stopped'] = ('The model did not answer in time. Use a faster model, or raise the time '
                                 'limit in Assistant settings.' if slow else 'The model could not be reached.')
            break
        except ValueError as exc:
            if malformed:
                reason = f' {exc}' if isinstance(exc, ReplyError) else ''
                result['stopped'] = f'The model did not return a usable answer.{reason}'
                break
            malformed += 1
            messages.append({'role': 'user', 'content': 'Reply with exactly one JSON object: {"tool": ..., "args": {...}}.'})
            continue
        name, args = action['tool'], action.get('args', {})
        if name == 'finish':
            leftover = unused_addresses(question, result['proposals']) if result['proposals'] else []
            reminder = ''
            if failed and 'failed' not in nudged:
                nudged.add('failed')
                reminder = ('Before finishing: nothing was proposed by ' + ', '.join(failed) + ' because it was refused '
                            f'({"; ".join(failed.values())}). Fix the arguments and call it again, '
                            'or finish and tell the person it could not be prepared.')
            elif not result['proposals'] and CLAIMED_PROPOSAL.search(str(args.get('summary', ''))) \
                    and 'claimed' not in nudged:
                nudged.add('claimed')
                reminder = ('Before finishing: no propose_* tool has succeeded in this question, so nothing was '
                            'proposed or saved. Call the tool now, or answer without claiming a proposal.')
            elif leftover and 'unused' not in nudged:
                nudged.add('unused')
                reminder = (f'Before finishing: the text also gives {", ".join(leftover)}, which no proposal records. '
                            'Propose the device again with them as ip/mac, or finish and say why they do not belong.')
            if reminder:
                messages.append({'role': 'assistant', 'content': content})
                messages.append({'role': 'user', 'content': reminder})
                continue
            result['summary'] = str(args.get('summary', '')).strip()[:2000]
            break
        if len(result['steps']) >= MAX_STEPS:
            result['stopped'] = 'The step limit for one question was reached.'
            break
        signature = name + json.dumps(args, sort_keys=True, default=str)
        repeats[signature] += 1
        if repeats[signature] > 2:
            result['stopped'] = 'The model repeated the same step; stopped.'
            break
        tool = tools.get(name)
        try:
            if scanned and name in ('propose_device', 'propose_devices'):
                raise ToolError('The card for the scanned hosts is ready. Finish now.')
            if tool is None:
                raise ToolError(f'Unknown or unavailable tool "{name}". Available: {", ".join(tools)}.')
            observation = tool[1](user, args, Seen('\n'.join(seen), '\n'.join(person), photo_text=photo_text, written=written))
        except ToolError as exc:
            observation = {'error': str(exc)}
        except (TypeError, ValueError, OverflowError):  # int() of 1e999 overflows
            observation = {'error': 'Invalid arguments. Check the tool description.'}
        notices += observation.get('notices', [])
        if name == SCAN_TOOL and tool is not None:
            unscanned = observation.get('error', '')
            if not unscanned:
                tools.pop(SCAN_TOOL)  # one scan for each question; a refused call may be corrected
        if name.startswith('propose_') and not (scanned and name in ('propose_device', 'propose_devices')):
            if 'error' in observation:
                failed[name] = observation['error'][:200]
            else:
                failed.pop(name, None)
        if 'proposal' in observation:
            proposal = observation.pop('proposal')
            if proposal['kind'] != 'move':
                sign(user, proposal)
            # A corrected proposal for the same device replaces the earlier card.
            result['proposals'] = [earlier for earlier in result['proposals']
                                   if (earlier['kind'], earlier['target']) != (proposal['kind'], proposal['target'])]
            result['proposals'].append(proposal)
            observation = {key: value for key, value in observation.items() if value}
            observation['proposal'] = {'title': proposal['title'], 'lines': proposal['lines'],
                                       'note': 'Shown to the person to save or ignore. Not saved yet.'}
            if name == SCAN_TOOL:
                # A small model proposes the hosts again, with made-up fields, over the card built here.
                scanned = observation['result']
                del observation['proposal']['lines']
        result['steps'].append({'tool': name, 'args': json.dumps(args, ensure_ascii=False)[:200], 'result': brief(observation)})
        messages.append({'role': 'assistant', 'content': content})
        observed = json.dumps(observation, default=str)[:OBSERVATION_LIMIT]
        seen.append(observed)
        messages.append({'role': 'user', 'content': 'OBSERVATION: ' + observed})
    else:
        result['stopped'] = 'The step limit for one question was reached.'
    if scanned and result['stopped']:
        # The card is complete: that the model had no time left to comment on it is not a failure.
        result['summary'], result['stopped'] = result['summary'] or scanned, ''
    if result['proposals']:
        result['unused'] = unused_addresses(question, result['proposals'])
    result['failed'] = list(failed.values())
    result['vendors'] = vendors
    result['notices'] = notices
    result['unscanned'] = unscanned
    return result
