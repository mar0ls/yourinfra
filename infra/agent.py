"""The assistant's agent: a model works through tools that read the inventory and propose changes.

The model never writes. A propose_* tool checks its arguments with the code the CSV import, the port
form and the move command use, and returns a signed proposal that the person saves from the chat.
Each turn is bounded by a number of steps and a time limit.
"""
import json
import re
import time
from collections import Counter
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit
from pathlib import Path

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Count

from .assistant import model_reply
from .forms import MAX_PORT_RANGE, expand_port_names
from .importer import COLUMNS, check_row, describe_errors, plan_csv, rack_lookup
from .ipam import free_addresses, occupants_by_network
from .models import Address, Device, Rack, Subnet
from .rules import intersects
from .search import clean_query, device_filter

PROMPT_VERSION = 'agent-v1'
PROMPT = (Path(__file__).parent / 'prompts' / f'{PROMPT_VERSION}.txt').read_text(encoding='utf-8')
PROPOSAL_SALT = 'infra.agent-proposal.v1'
PROPOSAL_MAX_AGE = 15 * 60
MAX_STEPS = 10  # tool calls; reminders and one malformed reply come on top
EXTRA_REPLIES = 4
TIME_LIMIT = 90  # seconds for one turn, all model calls included
OBSERVATION_LIMIT = 4000
HISTORY_TURNS = 4
# Notes are left out: pasted text could carry a secret into them unseen.
DEVICE_ARGS = tuple(column for column in COLUMNS if column != 'notes')
ASSET_PREFIX = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,19}')
MAC_TEXT = re.compile(r'(?<![0-9a-f])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}(?![0-9a-f])')
# Values a model could make up; each must appear in the person's text or in a tool result.
GROUNDED = ('serial', 'service_tag', 'ip', 'mac')
# A finish that claims a proposal the turn did not make, in the languages the prompt is likely to be answered in.
CLAIMED_PROPOSAL = re.compile(r'propos|zapropon|przygotow|dodał|added|saved|zapisa', re.I)
IPV4_TEXT = re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])')


class ToolError(Exception):
    pass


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


def grounded(key, value, seen):
    text = seen.casefold()
    if key == 'mac':
        digits = re.sub(r'[^0-9a-f]', '', value.lower())
        return any(re.sub(r'[^0-9a-f]', '', found) == digits for found in MAC_TEXT.findall(text))
    return value.casefold() in text


def addresses_in(text):
    found = []
    for value in IPV4_TEXT.findall(text):
        try:
            found.append(str(ip_address(value)))
        except ValueError:
            pass
    found += [':'.join(re.findall('..', re.sub(r'[^0-9a-f]', '', mac))) for mac in MAC_TEXT.findall(text.lower())]
    return list(dict.fromkeys(found))


def unused_addresses(question, proposals):
    """Addresses in the person's text that none of the proposals records."""
    used = ' '.join(proposal.get('used', '') for proposal in proposals)
    return [value for value in addresses_in(question) if value not in addresses_in(used)]


def device_summary(device):
    return {'asset_id': device.asset_id, 'name': device.name, 'vendor': device.vendor, 'model': device.model,
            'serial': device.serial, 'service_tag': device.service_tag, 'position': device.position,
            'addresses': [{'ip': address.ip or '', 'mac': address.mac, 'role': address.role}
                          for address in device.addresses.all()]}


def search_devices(user, args, seen=''):
    query = clean_query(str(args.get('query', '')))
    if not query:
        raise ToolError('Give a query.')
    devices = list(Device.objects.select_related('rack').prefetch_related('addresses')
                   .filter(device_filter(query, Address)).distinct().order_by('name', 'pk')[:11])
    return {'devices': [device_summary(device) for device in devices[:10]], 'more': len(devices) > 10}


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
    starts = [start for start in range(1, rack.units - height + 2)
              if not any(intersects(start, height, face, *other) for other in taken)]
    return {'rack': f'#{rack.pk}', 'name': str(rack), 'height': height, 'face': face,
            'free_start_units': starts[:40], 'more': len(starts) > 40}


def list_networks(user, args, seen=''):
    subnets = list(Subnet.objects.select_related('vlan')[:100])
    inside = occupants_by_network(Address.objects.filter(ip__isnull=False))
    return {'networks': [{'cidr': subnet.cidr, 'name': subnet.name, 'vlan': subnet.vlan_id,
                          'recorded_addresses': len(inside(subnet.network))} for subnet in subnets]}


def free_ips(user, args, seen=''):
    try:
        cidr = str(ip_network(str(args.get('network', '')).strip(), strict=True))
    except ValueError:
        raise ToolError('network is a CIDR from list_networks, e.g. 192.0.2.0/24.') from None
    subnet = Subnet.objects.filter(cidr=cidr).first()
    if subnet is None:
        raise ToolError('This network is not recorded. Use list_networks.')
    count = min(max(int(args.get('count', 1) or 1), 1), 10)
    inside = occupants_by_network(Address.objects.filter(ip__isnull=False))
    return {'network': cidr, 'unrecorded': free_addresses(subnet.network, inside(subnet.network), count),
            'note': 'Unrecorded is not the same as unused: DHCP pools and undocumented hosts are unknown.'}


def next_asset_id(user, args, seen=''):
    prefix = str(args.get('prefix', '')).strip().rstrip('-').upper()
    if not ASSET_PREFIX.fullmatch(prefix):
        raise ToolError('prefix is letters and digits, e.g. SRV or SW.')
    pattern = re.compile(rf'{re.escape(prefix)}-(\d+)', re.I)
    numbers = [match for match in (pattern.fullmatch(value) for value in
               Device.objects.filter(asset_id__istartswith=f'{prefix}-').values_list('asset_id', flat=True)) if match]
    highest = max((int(match[1]) for match in numbers), default=0)
    width = max([2, *(len(match[1]) for match in numbers)])
    result = {'asset_id': f'{prefix}-{highest + 1:0{width}d}'}
    if not numbers:
        result['prefixes_in_use'] = prefixes_in_use()
        if result['prefixes_in_use']:
            result['note'] = 'No device uses this prefix yet. Prefer a prefix in use for the same kind of device.'
    return result


def prefixes_in_use():
    counts = Counter(match[1].upper() for match in (re.fullmatch(r'([A-Za-z][A-Za-z0-9_]{0,19})-\d+', value)
                     for value in Device.objects.values_list('asset_id', flat=True).iterator()) if match)
    return [prefix for prefix, _ in counts.most_common(20)]


def propose_device(user, args, seen=''):
    unknown = sorted(set(args) - set(DEVICE_ARGS))
    if unknown:
        raise ToolError(f'Unknown fields: {", ".join(unknown)}. Allowed: {", ".join(DEVICE_ARGS)}.')
    row = {key: str(value).strip() for key, value in args.items() if value not in (None, '')}
    existing = Device.objects.filter(asset_id__iexact=row.get('asset_id', '')).first()
    made_up = [key for key in GROUNDED if row.get(key) and not grounded(key, row[key], seen)]
    if not existing and row.get('asset_id') and not grounded('asset_id', row['asset_id'], seen):
        made_up.insert(0, 'asset_id (use the one the person gave or call next_asset_id)')
    if made_up:
        raise ToolError(f'Not found in the person\'s text or a tool result: {", ".join(made_up)}. '
                        'Leave out values you do not have.')
    host = urlsplit(row.get('management_url', '')).hostname or ''
    if host and not row.get('ip') and not row.get('mac'):
        try:
            row.update(ip=str(ip_address(host)), role='management')
        except ValueError:
            pass
    ignored = []
    if row.get('rack') and row.get('location'):
        ignored.append('location (a device in a rack takes its position from the rack)')
        del row['location']
    if existing and not row.get('name'):
        row['name'] = existing.name
    if row.get('rack'):
        row['rack'] = str(resolve_rack(row['rack']))
    try:
        row = check_row(row, rack_lookup())
        plan = plan_csv([row])
    except ValidationError as exc:
        raise ToolError(describe_errors(exc, row)) from None
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    item = plan[0]
    if item['action'] == 'update' and not user.has_perm('infra.change_device'):
        raise ToolError('This account cannot change existing devices.')
    if 'rack' in item['fields'] and not user.has_perm('infra.view_rack'):
        raise ToolError('This account cannot place devices in racks.')
    if item['action'] == 'skip':
        return {'result': f'{item["asset_id"]} already has these values; nothing to propose.',
                'differs_from_stored': item['kept']}
    labels = {'asset_id': 'Asset ID', 'name': 'Name', 'service_tag': 'Service Tag', 'start_u': 'Start unit',
              'height_u': 'Height (U)', 'warranty_until': 'Warranty until', 'management_url': 'Management URL'}
    lines = [(labels.get(key, key.replace('_', ' ').capitalize()), value) for key, value in item['shown']]
    if item['ip'] or item['mac']:
        lines.append(('Address', ' · '.join(filter(None, (item['ip'], item['mac'], item['role'])))))
    create = item['action'] == 'create'
    return {'ignored': ignored, 'proposal': {
        'used': ' '.join(str(value) for value in row.values()),
        'kind': 'device', 'payload': {'row': row, 'plan': plan},
        'title': f'New device {item["asset_id"]} ({item["name"]})' if create else f'Fill in {item["asset_id"]} ({item["name"]})',
        'lines': lines, 'kept': item['kept'], 'shared_with': item['shared_with'],
        'target': item['pk'] or item['asset_id'].casefold()}}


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


TOOLS = {
    'search_devices': (('infra.view_device',), search_devices,
                       'Find devices by asset ID, name, serial, Service Tag, vendor, model, IP or MAC. args: {query}'),
    'get_device': (('infra.view_device',), get_device, 'One device with its fields, addresses and ports. args: {asset_id}'),
    'list_racks': (('infra.view_device', 'infra.view_rack'), list_racks, 'Racks with their IDs and sizes. args: {}'),
    'free_units': (('infra.view_device', 'infra.view_rack'), free_units,
                   'Start units where a device of this height fits. args: {rack, height, face?}'),
    'list_networks': (('infra.view_device', 'infra.view_subnet'), list_networks, 'Recorded IP networks. args: {}'),
    'free_ips': (('infra.view_device', 'infra.view_subnet'), free_ips,
                 'Lowest unrecorded addresses of a network. args: {network, count?}'),
    'next_asset_id': (('infra.view_device',), next_asset_id,
                      'Next free asset ID for a prefix; for a new prefix it lists the prefixes in use. args: {prefix}'),
    'propose_device': (('infra.view_device', 'infra.add_device', 'infra.add_address'), propose_device,
                       'Propose a new device, or filling empty fields of an existing one. args: {asset_id, name, '
                       'vendor?, model?, serial?, service_tag?, location?, rack?, start_u?, height_u? (default 1), face?, '
                       'warranty_until? (YYYY-MM-DD), management_url?, ip?, mac?, role?}'),
    'propose_ports': (('infra.view_device', 'infra.view_networkport', 'infra.add_networkport'), propose_ports,
                      'Propose adding ports to a device. args: {asset_id, names} (e.g. "ether[1-24]")'),
    'propose_move': (('infra.view_device', 'infra.change_device', 'infra.view_rack'), propose_move,
                     'Propose moving a device to a rack position. args: {asset_id, rack, unit}'),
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


def brief(observation):
    if 'error' in observation:
        return f'error: {observation["error"]}'[:160]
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


def run(config, user, question, thread=()):
    tools = available_tools(user)
    system = PROMPT.replace('{tools}', '\n'.join(f'- {name}: {tool[2]}' for name, tool in tools.items()))
    messages = [*history_messages(thread), {'role': 'user', 'content': question}]
    seen = [message['content'] for message in messages if message['role'] == 'user']
    result = {'summary': '', 'steps': [], 'proposals': [], 'stopped': ''}
    deadline = time.monotonic() + TIME_LIMIT
    repeats, malformed, nudged = Counter(), 0, set()
    failed = {}  # propose_* tools whose last call was refused
    for _ in range(MAX_STEPS + EXTRA_REPLIES):
        remaining = deadline - time.monotonic()
        if remaining < 5:
            result['stopped'] = 'The time limit for one question was reached.'
            break
        try:
            content = model_reply(config, system, messages, max_tokens=700, timeout=min(remaining, 60), context=16384)
            action = json.loads(content)
            if not isinstance(action, dict) or not isinstance(action.get('tool'), str) or \
                    not isinstance(action.get('args', {}), dict):
                raise ValueError
        except OSError:
            result['stopped'] = 'The model could not be reached.'
            break
        except ValueError:
            if malformed:
                result['stopped'] = 'The model did not return a usable answer.'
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
            if tool is None:
                raise ToolError(f'Unknown or unavailable tool "{name}". Available: {", ".join(tools)}.')
            observation = tool[1](user, args, '\n'.join(seen))
        except ToolError as exc:
            observation = {'error': str(exc)}
        except (TypeError, ValueError):
            observation = {'error': 'Invalid arguments. Check the tool description.'}
        if name.startswith('propose_'):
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
        result['steps'].append({'tool': name, 'args': json.dumps(args, ensure_ascii=False)[:200], 'result': brief(observation)})
        messages.append({'role': 'assistant', 'content': content})
        observed = json.dumps(observation, default=str)[:OBSERVATION_LIMIT]
        seen.append(observed)
        messages.append({'role': 'user', 'content': 'OBSERVATION: ' + observed})
    else:
        result['stopped'] = 'The step limit for one question was reached.'
    if result['proposals']:
        result['unused'] = unused_addresses(question, result['proposals'])
    result['failed'] = list(failed.values())
    return result
