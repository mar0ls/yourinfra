import json

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .api_auth import MAX_PAGE, api_login_required, api_permission_required, paginate
from .changes import note_change
from .duplicates import other_holders
from .forms import PLACEMENT_FIELDS, port_link
from .models import Address, Change, Device, NetworkLink, NetworkPort, Rack, Service, Subnet, Vlan

DEVICE_WRITABLE_FIELDS = {'name', 'vendor', 'model', 'serial', 'service_tag', 'location',
                          'rack', 'start_u', 'height_u', 'face', 'management_url', 'warranty_until'}
PORT_VIEW = ('infra.view_device', 'infra.view_networkport', 'infra.view_networklink')
VLAN_VIEW = ('infra.view_device', 'infra.view_subnet', 'infra.view_vlan')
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


def _is_vlan_id(value):
    return _is_int(value, 4094) and value >= 1


FIELD_CHECKS = {
    **dict.fromkeys(('asset_id', 'name', 'vendor', 'model', 'serial', 'service_tag', 'location', 'face'), _is_text),
    **dict.fromkeys(('management_url', 'warranty_until', 'ip', 'mac', 'role'), _is_text_or_null),
    'rack': lambda value: value is None or _is_int(value),
    'start_u': lambda value: value is None or _is_int(value, MAX_SMALL_INT),
    'height_u': lambda value: _is_int(value, MAX_SMALL_INT),
    'revision': _is_int,
    'allow_duplicate_ip': lambda value: type(value) is bool,
    'vlan': lambda value: value is None or _is_int(value),
    'port_a': _is_int,
    'port_b': _is_int,
    'id': _is_vlan_id,
}


def _check_values(payload):
    """Normalize a payload with known field names, or return a ready 400 response."""
    invalid = sorted(key for key, value in payload.items() if not FIELD_CHECKS[key](value))
    if invalid:
        return None, JsonResponse({'detail': f'Invalid value type or range: {", ".join(invalid)}.'}, status=400)
    return {key: '' if value is None and key in NULL_MEANS_EMPTY else value for key, value in payload.items()}, None


def _detail(exc):
    """Validation messages with the field they belong to, without Django's internal constraint wording."""
    if not hasattr(exc, 'error_dict'):
        return ' '.join(exc.messages)
    parts = []
    for field, messages in exc.message_dict.items():
        readable = [message for message in messages
                    if not message.startswith('Constraint ') and ' with this ' not in message] or messages
        parts.append(' '.join(readable) if field == '__all__' else f'{field}: {" ".join(readable)}')
    return ' '.join(parts)


def _query_error(request, allowed=()):
    """A ready 400 response for parameters a list does not know, or for a page that is not a number."""
    unknown = sorted(set(request.GET) - {'page', *allowed})
    if unknown:
        known = ', '.join(sorted({'page', *allowed}))
        return JsonResponse({'detail': f'Unknown query parameters: {", ".join(unknown)}. This list accepts: {known}.'},
                            status=400)
    page = request.GET.get('page')
    if page is not None and not (page.isascii() and page.isdecimal() and 1 <= int(page) <= MAX_PAGE):
        return JsonResponse({'detail': 'page must be a whole number from 1.'}, status=400)
    return None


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
            'links': '/api/v1/links/',
            'vlans': '/api/v1/vlans/',
        },
    })


@csrf_exempt  # so that other methods answer 405, not a CSRF failure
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
        error = _query_error(request, ('asset_id',))
        if error:
            return error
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
    if payload['asset_id'].endswith(('/addresses', '/ports')):
        return JsonResponse({'detail': 'An asset ID cannot end with "/addresses" or "/ports".'}, status=400)
    duplicate = JsonResponse({'detail': 'A device with this asset ID already exists.'}, status=409)
    if Device.objects.filter(asset_id__iexact=payload['asset_id'].strip()).exists():
        return duplicate
    if payload.get('rack') is not None and not Rack.objects.filter(pk=payload['rack']).exists():
        return JsonResponse({'detail': 'The selected rack does not exist.'}, status=400)
    create_fields = dict(payload)
    if 'rack' in create_fields:
        create_fields['rack_id'] = create_fields.pop('rack')
    device = Device(**create_fields)
    try:
        device.save()
    except (IntegrityError, ValidationError) as exc:
        # Another request may have created it since the check above.
        if Device.objects.filter(asset_id__iexact=payload['asset_id'].strip()).exists():
            return duplicate
        if isinstance(exc, IntegrityError):
            raise
        return JsonResponse({'detail': _detail(exc)}, status=400)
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
        with transaction.atomic():
            device.save()
            after = '; '.join(f"{key}: {getattr(device, key) or '—'}" for key in fields)
            Change.objects.create(device=device, actor=request.user, before=f'API — {before}', after=after)
    except ValidationError as exc:
        status = 409 if any('has changed since' in message for message in exc.messages) else 400
        return JsonResponse({'detail': _detail(exc)}, status=status)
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
        with transaction.atomic():
            # Locked so that two requests cannot both pass the checks.
            Device.objects.select_for_update().filter(pk=device.pk).first()
            address.full_clean()  # also normalises the IP before it is compared
            if address.ip and not payload.get('allow_duplicate_ip'):
                holders = other_holders([address.ip], device.pk)
                if holders:
                    return duplicate_ip_response(address.ip, holders)
            address.save()
            note_change([device.pk], request.user, f'Address {address.ip or address.mac} added through the API')
    except ValidationError as exc:
        if address.ip and Address.objects.filter(device=device, ip=address.ip).exists():
            return JsonResponse({'detail': f'{address.ip} is already recorded on this device.'}, status=409)
        return JsonResponse({'detail': _detail(exc)}, status=400)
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


@csrf_exempt
@require_GET
@api_login_required
@api_permission_required('infra.view_rack')
def rack_list(request):
    return _query_error(request) or JsonResponse(paginate(request, Rack.objects.all().order_by('pk'), serialize_rack))


@csrf_exempt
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


@csrf_exempt
@require_GET
@api_login_required
@api_permission_required('infra.view_service')
def service_list(request):
    return _query_error(request) or JsonResponse(paginate(request, Service.objects.all().order_by('pk'), serialize_service))


@csrf_exempt
@require_GET
@api_login_required
@api_permission_required('infra.view_service')
def service_detail(request, pk):
    service = Service.objects.filter(pk=pk).first()
    if not service:
        return JsonResponse({'detail': 'Service not found.'}, status=404)
    return JsonResponse(serialize_service(service))


def serialize_subnet(subnet):
    return {'id': subnet.pk, 'cidr': subnet.cidr, 'name': subnet.name, 'vlan': subnet.vlan_id,
            'reservations': subnet.reservations}


@csrf_exempt
@require_GET
@api_login_required
@api_permission_required('infra.view_subnet')
def subnet_list(request):
    return _query_error(request) or JsonResponse(paginate(request, Subnet.objects.all().order_by('pk'), serialize_subnet))


@csrf_exempt
@require_GET
@api_login_required
@api_permission_required('infra.view_subnet')
def subnet_detail(request, pk):
    subnet = Subnet.objects.filter(pk=pk).first()
    if not subnet:
        return JsonResponse({'detail': 'Network not found.'}, status=404)
    return JsonResponse(serialize_subnet(subnet))


def serialize_vlan(vlan):
    return {'id': vlan.pk, 'name': vlan.name, 'revision': vlan.revision}


def _link_peer(link, port):
    return link.port_b if link.port_a_id == port.pk else link.port_a


def serialize_port(port):
    link = port_link(port)
    peer = _link_peer(link, port) if link else None
    return {
        'id': port.pk,
        'device': port.device_id,
        'asset_id': port.device.asset_id,
        'name': port.name,
        'vlan': port.vlan_id,
        'revision': port.revision,
        'link': None if peer is None else {
            'id': link.pk,
            'peer_port': peer.pk,
            'peer_name': peer.name,
            'peer_device': peer.device_id,
            'peer_asset_id': peer.device.asset_id,
        },
    }


def _link_end(port):
    return {'id': port.pk, 'name': port.name, 'device': port.device_id,
            'asset_id': port.device.asset_id, 'revision': port.revision}


def serialize_link(link):
    return {'id': link.pk, 'port_a': _link_end(link.port_a), 'port_b': _link_end(link.port_b)}


def _port_name_error(device, name, exclude_pk=None):
    if not name:
        return 'The port name cannot be empty.'
    if len(name) > 80:
        return 'The port name is too long.'
    query = NetworkPort.objects.filter(device=device, name__iexact=name)
    if exclude_pk is not None:
        query = query.exclude(pk=exclude_pk)
    if query.exists():
        return 'This device already has a port with that name.'
    return None


def _vlan_for(value):
    return None if value is None else Vlan.objects.filter(pk=value).first()


def _vlan_error(value):
    if value is not None and _vlan_for(value) is None:
        return JsonResponse({'detail': 'The selected VLAN does not exist.'}, status=400)
    return None


@csrf_exempt
@require_http_methods(['GET', 'POST'])
@api_login_required
def device_ports(request, asset_id):
    if not request.user.has_perms(PORT_VIEW):
        return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
    device = Device.objects.filter(asset_id=asset_id).first()
    if not device:
        return JsonResponse({'detail': 'Device not found.'}, status=404)
    if request.method == 'GET':
        error = _query_error(request, ('vlan',))
        if error:
            return error
        ports = NetworkPort.objects.filter(device=device).select_related('device', 'vlan').order_by('name', 'pk')
        vlan = request.GET.get('vlan', '')
        if vlan:
            if not (vlan.isascii() and vlan.isdecimal()) or not 1 <= int(vlan) <= 4094:
                return JsonResponse({'detail': 'The vlan filter must be a VLAN number from 1 to 4094.'}, status=400)
            ports = ports.filter(vlan_id=int(vlan))
        return JsonResponse(paginate(request, ports, serialize_port))

    if not request.user.has_perm('infra.add_networkport'):
        return JsonResponse({'detail': 'The token has no permission to add ports.'}, status=403)
    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - {'name', 'vlan'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    if 'name' not in payload:
        return JsonResponse({'detail': 'The name field is required.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    name = payload['name'].strip()
    error = _port_name_error(device, name)
    if error:
        return JsonResponse({'detail': error}, status=400)
    error = _vlan_error(payload.get('vlan'))
    if error:
        return error
    port = NetworkPort(device=device, name=name, vlan=_vlan_for(payload.get('vlan')))
    try:
        with transaction.atomic():
            port.save()
            note_change([device.pk], request.user, 'Network port added through the API')
    except ValidationError as exc:
        return JsonResponse({'detail': _detail(exc)}, status=400)
    except IntegrityError:
        return JsonResponse({'detail': 'The port could not be saved because of a concurrent change.'}, status=409)
    return JsonResponse(serialize_port(port), status=201)


@csrf_exempt
@require_http_methods(['GET', 'PATCH', 'DELETE'])
@api_login_required
def port_detail(request, pk):
    if not request.user.has_perms(PORT_VIEW):
        return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
    if request.method == 'PATCH' and not request.user.has_perm('infra.change_networkport'):
        return JsonResponse({'detail': 'The token has no permission to change ports.'}, status=403)
    if request.method == 'DELETE' and not request.user.has_perm('infra.delete_networkport'):
        return JsonResponse({'detail': 'The token has no permission to remove ports.'}, status=403)
    port = NetworkPort.objects.select_related('device', 'vlan').filter(pk=pk).first()
    if not port:
        return JsonResponse({'detail': 'Port not found.'}, status=404)
    if request.method == 'GET':
        return JsonResponse(serialize_port(port))

    if request.method == 'DELETE':
        try:
            with transaction.atomic():
                port = NetworkPort.objects.select_for_update().select_related('device').get(pk=port.pk)
                link = port_link(port)
                peer = _link_peer(link, port) if link else None
                if peer and not request.user.has_perm('infra.delete_networklink'):
                    return JsonResponse({'detail': 'The token has no permission to remove the cable.'}, status=403)
                affected = [port.device_id] + ([peer.device_id] if peer else [])
                if link:
                    link.delete()
                port.delete()
                if affected:
                    note_change(affected, request.user, 'Network port removed through the API')
        except NetworkPort.DoesNotExist:
            return JsonResponse({'detail': 'Port not found.'}, status=404)
        except IntegrityError:
            return JsonResponse({'detail': 'The port could not be removed because of a concurrent change.'},
                                status=409)
        return HttpResponse(status=204)

    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - {'name', 'vlan', 'revision'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    if 'revision' not in payload:
        return JsonResponse({'detail': 'The revision field from the last read of this port is required.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    fields = {key: value for key, value in payload.items() if key != 'revision'}
    if not fields:
        return JsonResponse({'detail': 'No fields to change.'}, status=400)
    if 'name' in fields:
        name = fields['name'].strip()
        error = _port_name_error(port.device, name, exclude_pk=port.pk)
        if error:
            return JsonResponse({'detail': error}, status=400)
        fields['name'] = name
    if 'vlan' in fields:
        error = _vlan_error(fields['vlan'])
        if error:
            return error
    port.revision = payload['revision']
    for key, value in fields.items():
        setattr(port, 'vlan_id' if key == 'vlan' else key, value)
    try:
        with transaction.atomic():
            port.save()
            note_change([port.device_id], request.user, 'Network port changed through the API')
    except ValidationError as exc:
        status = 409 if any('has changed since' in message for message in exc.messages) else 400
        return JsonResponse({'detail': _detail(exc)}, status=status)
    except IntegrityError:
        return JsonResponse({'detail': 'The port could not be saved because of a concurrent change.'}, status=409)
    return JsonResponse(serialize_port(port))


@csrf_exempt
@require_http_methods(['GET', 'POST'])
@api_login_required
def link_list(request):
    if not request.user.has_perms(PORT_VIEW):
        return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
    if request.method == 'GET':
        links = NetworkLink.objects.select_related('port_a__device', 'port_b__device').order_by('pk')
        return _query_error(request) or JsonResponse(paginate(request, links, serialize_link))

    if not request.user.has_perm('infra.add_networklink'):
        return JsonResponse({'detail': 'The token has no permission to add cables.'}, status=403)
    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - {'port_a', 'port_b'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    if 'port_a' not in payload or 'port_b' not in payload:
        return JsonResponse({'detail': 'The port_a and port_b fields are required.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    ends = {}
    for key in ('port_a', 'port_b'):
        end = NetworkPort.objects.select_related('device').filter(pk=payload[key]).first()
        if end is None:
            return JsonResponse({'detail': 'The selected port does not exist.'}, status=400)
        ends[key] = end
    link = NetworkLink(port_a=ends['port_a'], port_b=ends['port_b'])
    try:
        with transaction.atomic():
            link.save()
            note_change([ends['port_a'].device_id, ends['port_b'].device_id],
                        request.user, 'Cable added through the API')
    except ValidationError as exc:
        status = 409 if any('already has a recorded link' in message for message in exc.messages) else 400
        return JsonResponse({'detail': _detail(exc)}, status=status)
    except IntegrityError:
        return JsonResponse({'detail': 'The cable could not be saved because of a concurrent change.'}, status=409)
    return JsonResponse(serialize_link(link), status=201)


@csrf_exempt
@require_http_methods(['GET', 'DELETE'])
@api_login_required
def link_detail(request, pk):
    if not request.user.has_perms(PORT_VIEW):
        return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
    if request.method == 'DELETE' and not request.user.has_perm('infra.delete_networklink'):
        return JsonResponse({'detail': 'The token has no permission to remove cables.'}, status=403)
    link = NetworkLink.objects.select_related('port_a__device', 'port_b__device').filter(pk=pk).first()
    if not link:
        return JsonResponse({'detail': 'Cable not found.'}, status=404)
    if request.method == 'GET':
        return JsonResponse(serialize_link(link))
    affected = [link.port_a.device_id, link.port_b.device_id]
    try:
        with transaction.atomic():
            link.delete()
            note_change(affected, request.user, 'Cable removed through the API')
    except IntegrityError:
        return JsonResponse({'detail': 'The cable could not be removed because of a concurrent change.'}, status=409)
    return HttpResponse(status=204)


@csrf_exempt
@require_http_methods(['GET', 'POST'])
@api_login_required
def vlan_list(request):
    if not request.user.has_perms(VLAN_VIEW):
        return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
    if request.method == 'GET':
        return _query_error(request) or JsonResponse(paginate(request, Vlan.objects.all().order_by('id'), serialize_vlan))

    if not request.user.has_perm('infra.add_vlan'):
        return JsonResponse({'detail': 'The token has no permission to add VLANs.'}, status=403)
    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - {'id', 'name'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    if 'id' not in payload:
        return JsonResponse({'detail': 'The id field is required.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    if Vlan.objects.filter(pk=payload['id']).exists():
        return JsonResponse({'detail': f'VLAN {payload["id"]} already exists.'}, status=409)
    vlan = Vlan(id=payload['id'], name=payload.get('name', '').strip())
    try:
        vlan.save()
    except ValidationError as exc:
        return JsonResponse({'detail': _detail(exc)}, status=400)
    except IntegrityError:
        return JsonResponse({'detail': 'The VLAN could not be saved because of a concurrent change.'}, status=409)
    return JsonResponse(serialize_vlan(vlan), status=201)


@csrf_exempt
@require_http_methods(['GET', 'PATCH', 'DELETE'])
@api_login_required
def vlan_detail(request, pk):
    if not request.user.has_perms(VLAN_VIEW):
        return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
    if request.method == 'PATCH' and not request.user.has_perm('infra.change_vlan'):
        return JsonResponse({'detail': 'The token has no permission to change VLANs.'}, status=403)
    if request.method == 'DELETE' and not request.user.has_perm('infra.delete_vlan'):
        return JsonResponse({'detail': 'The token has no permission to remove VLANs.'}, status=403)
    vlan = Vlan.objects.filter(pk=pk).first()
    if not vlan:
        return JsonResponse({'detail': 'VLAN not found.'}, status=404)
    if request.method == 'GET':
        return JsonResponse(serialize_vlan(vlan))

    if request.method == 'DELETE':
        try:
            vlan.delete()
        except ProtectedError:
            return JsonResponse({'detail': 'This VLAN is in use, so it was not removed.'}, status=409)
        return HttpResponse(status=204)

    payload, error = _parse_json_object(request)
    if error:
        return error
    unknown = set(payload) - {'name', 'revision'}
    if unknown:
        return JsonResponse({'detail': f'Unknown fields: {", ".join(sorted(unknown))}.'}, status=400)
    if 'revision' not in payload:
        return JsonResponse({'detail': 'The revision field from the last read of this VLAN is required.'}, status=400)
    payload, error = _check_values(payload)
    if error:
        return error
    if 'name' not in payload:
        return JsonResponse({'detail': 'No fields to change.'}, status=400)
    vlan.revision = payload['revision']
    vlan.name = payload['name'].strip()
    try:
        vlan.save()
    except ValidationError as exc:
        status = 409 if any('has changed since' in message for message in exc.messages) else 400
        return JsonResponse({'detail': _detail(exc)}, status=status)
    except IntegrityError:
        return JsonResponse({'detail': 'The VLAN could not be saved because of a concurrent change.'}, status=409)
    return JsonResponse(serialize_vlan(vlan))
