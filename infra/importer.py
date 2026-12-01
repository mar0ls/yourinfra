import csv
import io

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from .duplicates import other_holders
from .models import Address, Change, Device

FIELDS = {'asset_id', 'name', 'vendor', 'model', 'serial', 'service_tag', 'location', 'ip', 'role'}
IDENTIFIERS = ('asset_id', 'serial', 'service_tag')
FILLABLE = ('vendor', 'model', 'serial', 'service_tag', 'location')


def parse_csv(file):
    raw = file.read(65537)
    if len(raw) > 65536:
        raise ValueError('The maximum CSV size is 64 KiB.')
    text = raw.decode('utf-8-sig')
    header = text.split('\n', 1)[0]
    # Spreadsheets in many locales (Polish among them) save "CSV" with semicolons.
    delimiter = ';' if ';' in header and ',' not in header else ','
    rows = csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
    headers = rows.fieldnames or []
    if (not {'asset_id', 'name'} <= set(headers) or not set(headers) <= FIELDS
            or len(headers) != len(set(headers))):
        raise ValueError('The CSV must contain asset_id and name, and only supported fields.')
    result = []
    for index, row in enumerate(rows, 2):
        if index > 201:
            raise ValueError('An import accepts at most 200 rows.')
        if None in row or None in row.values():
            raise ValueError(f'Row {index}: wrong number of columns.')
        row = {key: value.strip() for key, value in row.items()}
        device_fields = {k: v for k, v in row.items() if k not in ('ip', 'role')}
        device = Device(**device_fields)
        try:
            device.full_clean(validate_unique=False)
            if row.get('ip'):
                address = Address(device=device, ip=row['ip'], role=row.get('role') or 'management')
                address.clean_fields(exclude=['device'])
                row.update(ip=address.ip, role=address.role)
        except ValidationError as exc:
            raise ValueError(f'Row {index}: {"; ".join(exc.messages)}') from exc
        result.append(row)
    if not result:
        raise ValueError('The CSV contains no data.')
    return result


def plan_csv(rows, *, lock=False):
    devices = Device.objects.order_by('pk')
    if lock:
        devices = devices.select_for_update()
    seen_keys = set()
    seen_targets = set()
    plan = []
    for row in rows:
        identifiers = {key: row[key] for key in IDENTIFIERS if row.get(key)}
        keys = {(key, value.casefold()) for key, value in identifiers.items()}
        match = Q()
        for key, value in identifiers.items():
            match |= Q(**{f'{key}__iexact': value})
        candidates = list(devices.filter(match)[:2])
        if len(candidates) > 1:
            raise ValueError(f'{row["asset_id"]}: The identifiers point to different devices.')
        device = candidates[0] if candidates else None
        if keys & seen_keys or (device and device.pk in seen_targets):
            raise ValueError(f'{row["asset_id"]}: more than one row refers to this device.')
        seen_keys.update(keys)
        ip = row.get('ip') or ''
        if device:
            seen_targets.add(device.pk)
            for key in ('serial', 'service_tag'):
                incoming, current = row.get(key), getattr(device, key)
                if incoming and current and incoming.casefold() != current.casefold():
                    raise ValueError(f'{row["asset_id"]}: conflicting {key} value in the inventory.')
            fields = {key: row[key] for key in FILLABLE if row.get(key) and not getattr(device, key)}
            if ip and device.addresses.filter(ip=ip).exists():
                ip = ''
            action = 'update' if fields or ip else 'skip'
        else:
            fields = {key: value for key, value in row.items() if value and key not in ('ip', 'role')}
            action = 'create'
        plan.append({
            'action': action, 'source': row['asset_id'], 'asset_id': device.asset_id if device else row['asset_id'],
            'name': device.name if device else row['name'], 'pk': device.pk if device else None,
            'revision': device.revision if device else None, 'fields': fields,
            'ip': ip, 'role': row.get('role') if ip else '',
        })
    flag_duplicate_ips(plan)
    return plan


def flag_duplicate_ips(plan):
    """Note, per row, who else holds the IP: the inventory or another row of this file."""
    holders = {}
    for holder in other_holders({item['ip'] for item in plan if item['ip']}):
        holders.setdefault(holder.ip, []).append((holder.device_id, str(holder.device)))
    earlier = {}
    for item in plan:
        ip = item['ip']
        shared = [label for device_id, label in holders.get(ip, []) if device_id != item['pk']] if ip else []
        if ip in earlier:
            shared.append(f'row for {earlier[ip]} in this file')
        elif ip:
            earlier[ip] = item['asset_id']
        item['shared_with'] = shared


@transaction.atomic
def apply_csv(rows, expected, *, actor=None):
    try:
        current = plan_csv(rows, lock=True)
    except ValueError as exc:
        raise ValidationError('Device matching has changed since the preview.') from exc
    if current != expected:
        raise ValidationError('The inventory has changed since the preview.')
    counts = dict.fromkeys(('create', 'update', 'skip'), 0)
    for item in current:
        action = item['action']
        counts[action] += 1
        if action == 'skip':
            continue
        if action == 'create':
            device = Device.objects.create(**item['fields'])
        else:
            device = Device.objects.get(pk=item['pk'])
            if item['fields']:
                before = '; '.join(f"{key}: {getattr(device, key) or '—'}" for key in item['fields'])
                after = '; '.join(f'{key}: {value}' for key, value in item['fields'].items())
                for key, value in item['fields'].items():
                    setattr(device, key, value)
                device.save()
                Change.objects.create(device=device, actor=actor, before=f'CSV import — {before}', after=after)
        if item['ip']:
            Address.objects.create(device=device, ip=item['ip'], role=item['role'])
    return counts
