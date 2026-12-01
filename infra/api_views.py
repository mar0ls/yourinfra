import json

from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .api_auth import api_login_required, api_permission_required, paginate
from .duplicates import other_holders
from .forms import PLACEMENT_FIELDS
from .models import Address, Change, Device, Rack, Service, Subnet

DEVICE_WRITABLE_FIELDS = {'name', 'vendor', 'model', 'serial', 'service_tag', 'location',
                          'rack', 'start_u', 'height_u', 'face', 'management_url', 'warranty_until'}
# The API returns these as null when empty, so it accepts null back and stores an empty string.
NULL_MEANS_EMPTY = {'management_url', 'mac'}
MAX_SMALL_INT = 2 ** 15 - 1
MAX_BIG_INT = 2 ** 63 - 1


def _is_text(value):
    if not isinstance(value, str) or '\x00' in value:  # PostgreSQL cannot store NUL
        return False
    try:
        value.encode()  # JSON can carry lone surrogates, which no database accepts
    except UnicodeEncodeError:
        return False
    return True


def _is_text_or_null(value):
    return value is None or _is_text(value)


def _is_int(value, maximum=MAX_BIG_INT):
    return type(value) is int and 0 <= value <= maximum  # bool is a subclass of int, so no isinstance


FIELD_CHECKS = {
    **dict.fromkeys(('asset_id', 'name', 'vendor', 'model', 'serial', 'service_tag', 'location', 'face'), _is_text),
    **dict.fromkeys(('management_url', 'warranty_until', 'ip', 'mac', 'role'), _is_text_or_null),
    'rack': lambda value: value is None or _is_int(value),
    'start_u': lambda value: value is None or _is_int(value, MAX_SMALL_INT),
    'height_u': lambda value: _is_int(value, MAX_SMALL_INT),
    'revision': _is_int,
    'allow_duplicate_ip': lambda value: type(value) is bool,
}


def _check_values(payload):
    """Normalize a payload with known field names, or return a ready 400 response."""
    invalid = sorted(key for key, value in payload.items() if not FIELD_CHECKS[key](value))
    if invalid:
        return None, JsonResponse({'detail': f'Invalid value type or range: {", ".join(invalid)}.'}, status=400)
    return {key: '' if value is None and key in NULL_MEANS_EMPTY else value for key, value in payload.items()}, None


def _parse_json_object(request):
    """Parse the request body as a JSON object, or return a ready 400 response."""
    try:
        payload = json.loads(request.body or b'{}')
    except (ValueError, RecursionError):  # bad JSON, bad encoding or absurd nesting
        return None, JsonResponse({'detail': 'Invalid JSON in the request body.'}, status=400)
    if not isinstance(payload, dict):
        return None, JsonResponse({'detail': 'The body must be a JSON object.'}, status=400)
    return payload, None


def api_index(request):
    return JsonResponse({
        'version': 'v1',
        'endpoints': {
            'token': '/api/v1/token/',
            'devices': '/api/v1/devices/',
            'racks': '/api/v1/racks/',
            'services': '/api/v1/services/',
            'subnets': '/api/v1/subnets/',
        },
    })


@require_GET
@api_login_required
def whoami(request):
    return JsonResponse({
        'username': request.user.get_username(),
        'is_staff': request.user.is_staff,
        'permissions': sorted(request.user.get_all_permissions()),
    })


def _placement_forbidden(user, fields):
    """As in the application, choosing a rack position needs permission to view racks."""
    if set(PLACEMENT_FIELDS) & set(fields) and not user.has_perm('infra.view_rack'):
        return JsonResponse({'detail': 'The token has no permission to place devices in racks.'}, status=403)
    return None


def serialize_device(device):
    return {
        'id': device.pk,
        'asset_id': device.asset_id,
        'name': device.name,
        'vendor': device.vendor,
        'model': device.model,
        'serial': device.serial,
        'service_tag': device.service_tag,
        'rack': device.rack_id,
        'start_u': device.start_u,
        'height_u': device.height_u,
        'face': device.face,
        'location': device.location,
        'management_url': device.management_url or None,
        'warranty_until': device.warranty_until.isoformat() if device.warranty_until else None,
        'warranty_expired': device.warranty_expired,
        'revision': device.revision,
        'addresses': [{'ip': a.ip, 'mac': a.mac or None, 'role': a.role} for a in device.addresses.all()],
    }


@csrf_exempt  # token auth is not cookie-based, so there is no CSRF to protect against here
@require_http_methods(['GET', 'POST'])
@api_login_required
def device_list(request):
    if request.method == 'GET':
        if not request.user.has_perm('infra.view_device'):
            return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
        qs = Device.objects.all().prefetch_related('addresses').order_by('pk')
        asset_id = request.GET.get('asset_id')
        if asset_id:
            qs = qs.filter(asset_id=asset_id)
        return JsonResponse(paginate(request, qs, serialize_device))

    if not request.user.has_perms(('infra.view_device', 'infra.add_device')):
        return JsonResponse({'detail': 'The token has no permission to create devices.'}, status=403)
    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - DEVICE_WRITABLE_FIELDS - {'asset_id'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    error = _placement_forbidden(request.user, payload)
    if error:
        return error
    if not payload.get('asset_id'):
        return JsonResponse({'detail': 'The asset_id field is required.'}, status=400)
    if payload['asset_id'].endswith('/addresses'):
        return JsonResponse({'detail': 'An asset ID cannot end with "/addresses".'}, status=400)
    if Device.objects.filter(asset_id=payload['asset_id']).exists():
        return JsonResponse({'detail': 'A device with this asset ID already exists.'}, status=409)
    if payload.get('rack') is not None and not Rack.objects.filter(pk=payload['rack']).exists():
        return JsonResponse({'detail': 'The selected rack does not exist.'}, status=400)
    create_fields = dict(payload)
    if 'rack' in create_fields:
        create_fields['rack_id'] = create_fields.pop('rack')
    device = Device(**create_fields)
    try:
        device.save()
    except ValidationError as exc:
        return JsonResponse({'detail': '; '.join(exc.messages)}, status=400)
    return JsonResponse(serialize_device(device), status=201)


@csrf_exempt
@require_http_methods(['GET', 'PATCH'])
@api_login_required
def device_detail(request, asset_id):
    # Permissions come first, so that a token without them cannot probe which asset IDs exist.
    if not request.user.has_perm('infra.view_device'):
        return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
    if request.method == 'PATCH' and not request.user.has_perm('infra.change_device'):
        return JsonResponse({'detail': 'The token has no permission to change devices.'}, status=403)
    device = Device.objects.prefetch_related('addresses').filter(asset_id=asset_id).first()
    if not device:
        return JsonResponse({'detail': 'Device not found.'}, status=404)
    if request.method == 'GET':
        return JsonResponse(serialize_device(device))

    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - DEVICE_WRITABLE_FIELDS - {'revision'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    if 'revision' not in payload:
        return JsonResponse({'detail': 'The revision field from the last read of this device is required.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    fields = {key: value for key, value in payload.items() if key != 'revision'}
    error = _placement_forbidden(request.user, fields)
    if error:
        return error
    if not fields:
        return JsonResponse({'detail': 'No fields to change.'}, status=400)
    if 'rack' in fields and fields['rack'] is not None and not Rack.objects.filter(pk=fields['rack']).exists():
        return JsonResponse({'detail': 'The selected rack does not exist.'}, status=400)

    before = '; '.join(f"{key}: {getattr(device, key) or '—'}" for key in fields)
    device.revision = payload['revision']
    for key, value in fields.items():
        setattr(device, 'rack_id' if key == 'rack' else key, value)
    try:
        device.save()
    except ValidationError as exc:
        messages = list(exc.messages)
        status = 409 if any('has changed since' in message for message in messages) else 400
        return JsonResponse({'detail': '; '.join(messages)}, status=status)
    after = '; '.join(f"{key}: {getattr(device, key) or '—'}" for key in fields)
    Change.objects.create(device=device, actor=request.user, before=f'API — {before}', after=after)
    return JsonResponse(serialize_device(device))


@csrf_exempt
@require_http_methods(['POST'])
@api_login_required
def device_address_create(request, asset_id):
    if not request.user.has_perms(('infra.view_device', 'infra.add_address')):
        return JsonResponse({'detail': 'The token has no permission to add addresses.'}, status=403)
    device = Device.objects.filter(asset_id=asset_id).first()
    if not device:
        return JsonResponse({'detail': 'Device not found.'}, status=404)
    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - {'ip', 'mac', 'role', 'allow_duplicate_ip'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    address = Address(device=device, ip=payload.get('ip') or None, mac=payload.get('mac', ''),
                      role=payload.get('role') or 'management')
    try:
        address.full_clean()  # also normalises the IP before it is compared
        if address.ip and not payload.get('allow_duplicate_ip'):
            holders = other_holders([address.ip], device.pk)
            if holders:
                return duplicate_ip_response(address.ip, holders)
        address.save()
    except ValidationError as exc:
        return JsonResponse({'detail': '; '.join(exc.messages)}, status=400)
    return JsonResponse({'id': address.pk, 'ip': address.ip, 'mac': address.mac or None, 'role': address.role},
                        status=201)


def duplicate_ip_response(ip, holders):
    return JsonResponse({
        'detail': f'{ip} is already recorded on another device. Nothing was saved. '
                  'Send "allow_duplicate_ip": true to record it anyway.',
        'conflicts': [{'asset_id': holder.device.asset_id, 'name': holder.device.name} for holder in holders],
    }, status=409)


def serialize_rack(rack):
    return {'id': rack.pk, 'name': rack.name, 'location': rack.location, 'units': rack.units}


@require_GET
@api_login_required
@api_permission_required('infra.view_rack')
def rack_list(request):
    return JsonResponse(paginate(request, Rack.objects.all().order_by('pk'), serialize_rack))


@require_GET
@api_login_required
@api_permission_required('infra.view_rack')
def rack_detail(request, pk):
    rack = Rack.objects.filter(pk=pk).first()
    if not rack:
        return JsonResponse({'detail': 'Rack not found.'}, status=404)
    return JsonResponse(serialize_rack(rack))


def serialize_service(service):
    return {
        'id': service.pk,
        'name': service.name,
        'device': service.device_id,
        'uptime_id': service.uptime_id,
        'interval': service.interval,
        'state': service.state,
        'last_seen': service.last_seen.isoformat() if service.last_seen else None,
        'latency_ms': service.latency_ms,
    }


@require_GET
@api_login_required
@api_permission_required('infra.view_service')
def service_list(request):
    return JsonResponse(paginate(request, Service.objects.all().order_by('pk'), serialize_service))


@require_GET
@api_login_required
@api_permission_required('infra.view_service')
def service_detail(request, pk):
    service = Service.objects.filter(pk=pk).first()
    if not service:
        return JsonResponse({'detail': 'Service not found.'}, status=404)
    return JsonResponse(serialize_service(service))


def serialize_subnet(subnet):
    return {'id': subnet.pk, 'cidr': subnet.cidr, 'name': subnet.name, 'vlan': subnet.vlan_id}


@require_GET
@api_login_required
@api_permission_required('infra.view_subnet')
def subnet_list(request):
    return JsonResponse(paginate(request, Subnet.objects.all().order_by('pk'), serialize_subnet))


@require_GET
@api_login_required
@api_permission_required('infra.view_subnet')
def subnet_detail(request, pk):
    subnet = Subnet.objects.filter(pk=pk).first()
    if not subnet:
        return JsonResponse({'detail': 'Network not found.'}, status=404)
    return JsonResponse(serialize_subnet(subnet))
