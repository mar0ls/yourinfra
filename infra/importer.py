import csv
import io
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from .duplicates import other_holders
from .models import Address, Change, Device, Rack

COLUMNS = ('asset_id', 'name', 'vendor', 'model', 'serial', 'service_tag', 'location', 'rack', 'start_u',
           'height_u', 'face', 'warranty_until', 'management_url', 'notes', 'ip', 'mac', 'role')
FIELDS = set(COLUMNS)
ADDRESS_FIELDS = ('ip', 'mac', 'role')
IDENTIFIERS = ('asset_id', 'serial', 'service_tag')
# Filled on an existing device only where it has no value yet.
FILLABLE = ('vendor', 'model', 'serial', 'service_tag', 'location', 'warranty_until', 'management_url', 'notes')
PLACEMENT = ('rack', 'start_u', 'height_u', 'face')
ERROR_LIMIT = 5
MAX_ROWS = 200
# A spreadsheet evaluates a cell that starts with one of these; the export puts an apostrophe in front.
FORMULA_START = ('=', '+', '-', '@', '\t', '\r')
DOTTED_DATE = re.compile(r'(\d{1,2})\.(\d{1,2})\.(\d{4})')


def parse_csv(file):
    raw = file.read(65537)
    if len(raw) > 65536:
        raise ValueError('The maximum CSV size is 64 KiB.')
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ValueError('The file is not UTF-8. In a spreadsheet, save it as "CSV UTF-8".') from None
    header = text.split('\n', 1)[0]
    # Spreadsheets in many locales (Polish among them) save "CSV" with semicolons.
    delimiter = ';' if ';' in header and ',' not in header else ','
    rows = csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
    headers = [name.strip().lower() for name in rows.fieldnames or []]
    check_header(headers)
    rows.fieldnames = headers
    racks = rack_lookup()
    result, errors = [], []
    for index, row in enumerate(rows, 2):
        # Spreadsheets often save a tail of empty rows.
        if not any((value or '').strip() for value in row.values() if not isinstance(value, list)):
            continue
        if len(result) + len(errors) >= MAX_ROWS:
            raise ValueError(f'An import accepts at most {MAX_ROWS} rows.')
        if None in row or None in row.values():
            errors.append(f'Row {index}: wrong number of columns.')
            continue
        values = {key: unescape(value.strip()) for key, value in row.items()}
        try:
            result.append(check_row(values, racks))
        except ValidationError as exc:
            errors.append(f'Row {index}: {describe_errors(exc, values)}')
    if errors:
        more = f' And {len(errors) - ERROR_LIMIT} more.' if len(errors) > ERROR_LIMIT else ''
        raise ValueError(' '.join(errors[:ERROR_LIMIT]) + more)
    if not result:
        raise ValueError('The CSV contains no data.')
    return result


def unescape(value):
    return value[1:] if len(value) > 1 and value[0] == "'" and value[1] in FORMULA_START else value


def check_header(headers):
    problems = []
    missing = [name for name in ('asset_id', 'name') if name not in headers]
    unknown = [name for name in headers if name not in FIELDS]
    repeated = sorted({name for name in headers if headers.count(name) > 1})
    if missing:
        problems.append(f'missing column: {", ".join(missing)}')
    if unknown:
        problems.append(f'unsupported column: {", ".join(name or "(empty)" for name in unknown)}')
    if repeated:
        problems.append(f'repeated column: {", ".join(repeated)}')
    if problems:
        raise ValueError(f'The CSV header has a {"; ".join(problems)}. Supported: {", ".join(COLUMNS)}.')


def rack_lookup():
    """Rack IDs by "location / name", and by name alone where that is unambiguous."""
    racks, names = {}, {}
    for rack in Rack.objects.all():
        racks[str(rack).casefold()] = rack.pk
        names.setdefault(rack.name.casefold(), []).append(rack.pk)
    racks.update({name: pks[0] for name, pks in names.items() if len(pks) == 1 and name not in racks})
    return racks


def check_row(row, racks):
    """Validate a row and return it with normalised values: rack as an ID, numbers as numbers, ISO dates."""
    errors = {}
    rack = None
    if row.get('rack'):
        rack = racks.get(row['rack'].casefold())
        if rack is None:
            errors['rack'] = ['No rack has this name. Use "location / name" as shown on the racks page.']
    match = DOTTED_DATE.fullmatch(row.get('warranty_until', ''))
    if match:
        day, month, year = match.groups()
        row['warranty_until'] = f'{year}-{int(month):02d}-{int(day):02d}'
    fields = {key: value for key, value in row.items() if key not in (*ADDRESS_FIELDS, 'rack') and value != ''}
    device = Device(**fields, rack_id=rack)
    # A row for a device already in the inventory must not collide with that device's own position.
    existing = Device.objects.filter(asset_id__iexact=row.get('asset_id', '')).values_list('pk', flat=True).first()
    device.pk = existing
    try:
        device.full_clean(validate_unique=False)
    except ValidationError as exc:
        for field, messages in exc.message_dict.items():
            errors.setdefault(field, []).extend(messages)
    if row.get('ip') or row.get('mac'):
        address = Address(ip=row.get('ip') or None, mac=row.get('mac', ''), role=row.get('role') or 'management')
        try:
            address.full_clean(exclude=['device'], validate_unique=False, validate_constraints=False)
        except ValidationError as exc:
            for field, messages in exc.message_dict.items():
                errors.setdefault(field, []).extend(messages)
        else:
            row.update(ip=address.ip or '', mac=address.mac, role=address.role)
    if errors:
        raise ValidationError(errors)
    for key in ('asset_id', 'name'):
        row[key] = getattr(device, key)
    if 'rack' in row or rack:
        row['rack'] = rack or ''
    for key in ('start_u', 'height_u'):
        if row.get(key):
            row[key] = getattr(device, key)
    if row.get('warranty_until'):
        row['warranty_until'] = device.warranty_until.isoformat()
    return row


def describe_errors(exc, row):
    """Each message with its column and, where there is one, the value that was refused."""
    if not hasattr(exc, 'error_dict'):
        return ' '.join(exc.messages)
    parts = []
    for field, messages in exc.message_dict.items():
        value = str(row.get(field) or '').strip()
        shown = f' "{value[:40]}"' if value else ''
        label = '' if field == '__all__' else f'{field}{shown}: '
        parts.append(f'{label}{" ".join(messages)}')
    return ' '.join(parts)


def stored(device, key):
    value = device.rack_id if key == 'rack' else getattr(device, key)
    if value is None:
        return ''
    return value.isoformat() if hasattr(value, 'isoformat') else value


def plan_csv(rows, *, lock=False):
    devices = Device.objects.order_by('pk')
    if lock:
        devices = devices.select_for_update()
    rack_names = {rack.pk: str(rack) for rack in Rack.objects.all()}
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
        ip, mac = row.get('ip') or '', row.get('mac') or ''
        kept = []
        if device:
            seen_targets.add(device.pk)
            for key in ('serial', 'service_tag'):
                incoming, current = row.get(key), getattr(device, key)
                if incoming and current and incoming.casefold() != current.casefold():
                    raise ValueError(f'{row["asset_id"]}: conflicting {key} value in the inventory.')
            fields = {key: row[key] for key in FILLABLE if row.get(key) and not stored(device, key)}
            if row.get('rack') and not device.rack_id:
                fields.update({key: row[key] for key in PLACEMENT if row.get(key)})
            kept = [key for key in ('name', *FILLABLE, *PLACEMENT)
                    if row.get(key) and key not in fields and stored(device, key) not in ('', row[key])]
            addresses = device.addresses.all()
            if (ip and addresses.filter(ip=ip).exists()) or (not ip and mac and addresses.filter(mac=mac).exists()):
                ip = mac = ''
            action = 'update' if fields or ip or mac else 'skip'
        else:
            fields = {key: value for key, value in row.items() if value != '' and key not in ADDRESS_FIELDS}
            action = 'create'
        plan.append({
            'action': action, 'source': row['asset_id'], 'asset_id': device.asset_id if device else row['asset_id'],
            'name': device.name if device else row['name'], 'pk': device.pk if device else None,
            'revision': device.revision if device else None, 'fields': fields,
            'shown': [[key, rack_names.get(value, value) if key == 'rack' else value]
                      for key, value in fields.items() if key not in ('asset_id', 'name')],
            'kept': kept, 'ip': ip, 'mac': mac, 'role': (row.get('role') or 'management') if ip or mac else '',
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


def model_fields(fields):
    return {('rack_id' if key == 'rack' else key): value for key, value in fields.items()}


@transaction.atomic
def apply_csv(rows, expected, *, actor=None, source='CSV import'):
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
        try:
            if action == 'create':
                device = Device(**model_fields(item['fields']))
                device.save()
            else:
                device = Device.objects.get(pk=item['pk'])
                if item['fields']:
                    before = '; '.join(f"{key}: {stored(device, key) or '—'}" for key in item['fields'])
                    after = '; '.join(f'{key}: {value}' for key, value in item['shown'])
                    for key, value in model_fields(item['fields']).items():
                        setattr(device, key, value)
                    device.save()
                    Change.objects.create(device=device, actor=actor, before=f'{source} — {before}', after=after)
            if item['ip'] or item['mac']:
                Address.objects.create(device=device, ip=item['ip'] or None, mac=item['mac'], role=item['role'])
        except ValidationError as exc:
            # Rows are checked one by one; two rows of the same file can still claim the same rack unit.
            raise ValidationError(f'{item["asset_id"]}: {" ".join(exc.messages)}') from exc
    return counts
