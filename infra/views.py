import csv
import secrets
from collections import Counter
from contextlib import ExitStack
from datetime import timedelta
from heapq import nsmallest
from io import BytesIO
from ipaddress import ip_address
from urllib.parse import urlencode, urlsplit

import qrcode
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Count, Max, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from qrcode.image.svg import SvgPathImage

from . import attention
from . import agent, busy, conversations, macvendor, metrics
from .assistant import (ModelError, agent_config, config_problem, diagnostic_action, diagnostic_config, direct_action,
                        model_action, scan_enabled, time_limit, validated, vision_config)
from .changes import note_change
from .duplicates import other_holders, shared_ips
from .importer import apply_csv, parse_csv, plan_csv
from .ipam import address_capacity, occupants_by_network, reservation_ranges
from .inventory_views import rack_usage, worst_state
from .models import Address, Change, Device, MonitorSync, NetworkLink, NetworkPort, Observation, Rack, Service, Subnet, Vlan
from .remote import guacamole, main_address
from .rules import STATE_PRIORITY, free_rack_starts

SERVICE_LIMIT = 100
ATTENTION_LIMIT = 6
HISTORY_SAMPLES = 40
IMPORT_TEMPLATE = settings.BASE_DIR / 'examples' / 'devices-import-template.csv'
IPAM_INLINE_LIMIT = 500
TOPOLOGY_PERMISSIONS = ('infra.view_device', 'infra.view_networkport', 'infra.view_networklink')
DIAGNOSTIC_FOLLOWUP_SALT = 'infra.diagnostic-followup.v1'
DIAGNOSTIC_FOLLOWUP_MAX_AGE = 15 * 60
QUESTION_LIMIT = 500
AGENT_QUESTION_LIMIT = 4000  # room for pasted command output


def inventory(query):
    devices = Device.objects.select_related('rack')
    if not query:
        return devices
    try:
        exact_ip = str(ip_address(query))
    except ValueError:
        exact_ip = None
    match = Q(asset_id__iexact=query) | Q(serial__iexact=query) | Q(service_tag__iexact=query)
    if exact_ip:
        match |= Q(addresses__ip=exact_ip)
    exact = devices.filter(match).distinct()
    return exact if exact.exists() else devices.filter(name__icontains=query)


def services_context(devices=None, *, state=''):
    services = Service.objects.select_related('device').order_by('device__name', 'name', 'pk')
    if devices is not None:
        services = services.filter(device__in=devices)
    rows = ({'obj': service, 'state': service.state} for service in services.iterator())
    rows = nsmallest(SERVICE_LIMIT + 1, (row for row in rows if not state or row['state'] == state),
                     key=lambda row: STATE_PRIORITY[row['state']])
    sync = MonitorSync.objects.filter(pk=1).first()
    return {'services': rows[:SERVICE_LIMIT], 'more_services': len(rows) > SERVICE_LIMIT,
            'sync': sync, 'sync_stale': bool(sync and timezone.now() - sync.timestamp > timedelta(minutes=2))}


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_safe
def dashboard(request):
    query = request.GET.get('q', '').strip()[:120]
    if query:  # old bookmarks of the former overview search
        return redirect(f"{reverse('device_list')}?{urlencode({'q': query})}")
    user = request.user
    overview = attention.snapshot(ATTENTION_LIMIT)
    context = {
        'device_count': Device.objects.count(),
        'today': overview['today'],
        'expired_count': overview['warranty_expired'],
        'expiring_count': overview['warranty_soon'],
        'expiring': overview['expiring'],
        'duplicate_count': overview['duplicate_ips'],
        'unlocated_count': overview['unlocated'],
        'unconnected_count': (overview['unconnected_ports']
                              if user.has_perm('infra.view_networkport') else 0),
        'changes': Change.objects.select_related('device', 'actor')[:ATTENTION_LIMIT],
    }
    if user.has_perm('infra.view_service'):
        context.update(service_overview())
    if user.has_perm('infra.view_rack'):
        context['rack_count'] = Rack.objects.count()
        context['racks'] = [{'rack': rack, 'usage': rack_usage(rack)}
                            for rack in Rack.objects.prefetch_related('device_set')[:ATTENTION_LIMIT]]
    if user.has_perm('infra.view_subnet'):
        context['subnet_count'] = Subnet.objects.count()
        context['ip_count'] = Address.objects.filter(ip__isnull=False).count()
    return render(request, 'infra/dashboard.html', context)


def service_overview():
    """Counts for every service plus the ones that need a look, most urgent first."""
    context = services_context()
    counts = Counter(service.state for service in Service.objects.all().iterator())
    attention = [row for row in context['services'] if row['state'] not in ('up', 'paused')]
    return {'sync': context['sync'], 'sync_stale': context['sync_stale'],
            'service_count': sum(counts.values()), 'up_count': counts['up'], 'down_count': counts['down'],
            'attention_count': sum(counts.values()) - counts['up'] - counts['paused'],
            'attention': attention[:ATTENTION_LIMIT]}


@login_required
@permission_required(('infra.view_device', 'infra.view_service'), raise_exception=True)
@require_safe
def availability(request):
    location = request.GET.get('location', '').strip()
    device = request.GET.get('device', '').strip()
    state = request.GET.get('state', '')
    context = {'location': location[:160], 'device_query': device[:120], 'state': state,
               'states': STATE_PRIORITY}
    if state and state not in STATE_PRIORITY:
        context['error'] = 'Unknown service state.'
    elif len(location) > 160 or len(device) > 120:
        context['error'] = 'The filter is too long.'
    if 'error' in context:
        return render(request, 'infra/availability.html', context, status=400)
    devices = inventory(device)
    if location:
        devices = devices.filter(Q(rack__location__icontains=location) |
                                 Q(rack__isnull=True, location__icontains=location))
    context.update(services_context(devices, state=state), empty_services='No services match the filters.')
    counts = Counter(service.state for service in Service.objects.filter(device__in=devices).iterator())
    context['state_counts'] = [(name, counts[name], urlencode({'location': location, 'device': device, 'state': name}))
                               for name in STATE_PRIORITY if counts[name]]
    return render(request, 'infra/availability.html', context)


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_safe
def device_detail(request, pk):
    device = get_object_or_404(Device.objects.select_related('rack'), pk=pk)
    context = {'device': device, 'changes': device.changes.select_related('actor')[:5],
               'addresses': address_rows(device, request.user), 'gateway': bool(guacamole())}
    target = main_address(row['address'] for row in context['addresses'])
    if target:
        host = f'[{target.ip}]' if ':' in target.ip else target.ip
        context.update(target=target, target_host=host)
    if request.user.has_perm('infra.view_service'):
        context.update(services_context([device]))
        history = []
        for service in device.services.all()[:20]:
            samples = list(service.observations.all()[:HISTORY_SAMPLES])
            history.append({'service': service, 'state': service.state, 'recent': samples[:12],
                            'strip': samples[::-1], 'failures': sum(not sample.up for sample in samples)})
        context.update(history=history, device_state=worst_state(device))
    return render(request, 'infra/device.html', context)


def address_rows(device, user):
    """Each address with the network containing it and anyone else holding the IP."""
    addresses = list(device.addresses.all())
    subnets = list(Subnet.objects.select_related('vlan')) if user.has_perm('infra.view_subnet') else []
    holders = other_holders([address.ip for address in addresses if address.ip], device.pk)
    return [{'address': address,
             'subnet': max((subnet for subnet in subnets if address.ip and subnet.occupies(address.ip)),
                           key=lambda subnet: subnet.network.prefixlen, default=None),
             'also_on': [holder.device for holder in holders if holder.ip == address.ip]}
            for address in addresses]


def device_url(request, device):
    """The address a printed code points to: YOURINFRA_PUBLIC_URL if set, else the one in use."""
    path = reverse('device', args=[device.pk])
    base = settings.YOURINFRA_PUBLIC_URL.rstrip('/')
    return f'{base}{path}' if base else request.build_absolute_uri(path)


def loopback_target(url):
    host = (urlsplit(url).hostname or '').lower()
    return host == 'localhost' or host.startswith('127.') or host == '::1'


def qr_svg(url):
    qr = qrcode.make(url, image_factory=SvgPathImage)
    buffer = BytesIO()
    qr.save(buffer)
    return mark_safe(buffer.getvalue().decode())


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_safe
def device_card(request, pk):
    device = get_object_or_404(Device, pk=pk)
    target = device_url(request, device)
    return render(request, 'infra/device_card.html', {'device': device, 'qr_svg': qr_svg(target),
                                                      'loopback': loopback_target(target)})


TIMELINE_LIMIT = 50
TIMELINE_SAMPLES = 500


def device_timeline_events(device, *, can_view_services):
    events = [{'kind': 'change', 'timestamp': change.timestamp, 'actor': change.who,
               'before': change.before, 'after': change.after}
              for change in device.changes.select_related('actor')[:TIMELINE_LIMIT]]
    if can_view_services:
        for service in device.services.all()[:20]:
            samples = list(service.observations.all()[:TIMELINE_SAMPLES])
            samples.reverse()  # observations are newest-first; diff them oldest-first
            previous = None
            for sample in samples:
                if previous is not None and sample.up != previous:
                    events.append({'kind': 'transition', 'timestamp': sample.timestamp,
                                   'service': service, 'up': sample.up})
                previous = sample.up
    events.sort(key=lambda event: event['timestamp'], reverse=True)
    return events[:TIMELINE_LIMIT]


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_safe
def device_timeline(request, pk):
    device = get_object_or_404(Device, pk=pk)
    can_view_services = request.user.has_perm('infra.view_service')
    events = device_timeline_events(device, can_view_services=can_view_services)
    return render(request, 'infra/device_timeline.html',
                  {'device': device, 'events': events, 'can_view_services': can_view_services})


@login_required
@permission_required(TOPOLOGY_PERMISSIONS, raise_exception=True)
@require_safe
def device_connections(request, pk):
    device = get_object_or_404(Device, pk=pk)
    links = NetworkLink.objects.filter(Q(port_a__device=device) | Q(port_b__device=device)).select_related(
        'port_a__device', 'port_b__device',
    )
    peer_ports = {}
    neighbors = set()
    for link in links:
        for local, remote in ((link.port_a, link.port_b), (link.port_b, link.port_a)):
            if local.device_id == device.pk:
                peer_ports[local.pk] = remote
                if remote.device_id != device.pk:
                    neighbors.add(remote.device_id)
    context = {'device': device, 'connections': [(port, peer_ports.get(port.pk)) for port in device.network_ports.select_related('vlan')],
               'neighbor_count': len(neighbors), 'show_services': request.user.has_perm('infra.view_service')}
    if context['show_services']:
        context.update(services_context(neighbors), empty_services='No monitored services on direct neighbours.')
    return render(request, 'infra/device_connections.html', context)


@login_required
@permission_required(('infra.view_device', 'infra.view_subnet'), raise_exception=True)
@require_safe
def subnets(request):
    occupants = occupants_by_network(Address.objects.select_related('device').filter(ip__isnull=False))
    rows = []
    for subnet in Subnet.objects.select_related('vlan').all():
        network = subnet.network
        occupied = occupants(network)
        capacity = address_capacity(network, occupied, reservation_ranges(network, subnet.reservations))
        rows.append({'subnet': subnet, **capacity, 'addresses': occupied, 'records': len(occupied),
                     'percent': round(100 * (capacity['pool'] - capacity['available']) / capacity['pool'], 1)})
    selected = request.GET.get('subnet', '')
    # A large inventory would make a very heavy page, so then only the chosen network is listed.
    inline = sum(row['records'] for row in rows) <= IPAM_INLINE_LIMIT
    for row in rows:
        row['listed'] = inline or selected == str(row['subnet'].pk)
        if row['listed']:
            row['hidden_count'] = max(row['records'] - IPAM_INLINE_LIMIT, 0)
            row['addresses'] = row['addresses'][:IPAM_INLINE_LIMIT]
    duplicates = set(shared_ips().values_list('ip', flat=True))
    context = {'rows': rows, 'selected': selected, 'duplicate_ips': duplicates}
    if request.user.has_perm('infra.view_vlan'):
        context['vlans'] = Vlan.objects.annotate(network_count=Count('subnets', distinct=True),
                                                 port_count=Count('ports', distinct=True))
    return render(request, 'infra/subnets.html', context)


def rack_elevation_rows(rack):
    """Visual rack elevation: one row per U, front/rear side by side, each
    multi-U device rendered once with a rowspan (not repeated per unit)."""
    by_top = {'front': {}, 'rear': {}}
    for device in rack.device_set.all():  # filtered here so a prefetch is reused
        if device.start_u is None:
            continue
        top = device.start_u + device.height_u - 1
        for face in ('front', 'rear') if device.face == 'both' else (device.face,):
            by_top[face][top] = device
    covered = {'front': set(), 'rear': set()}
    rows = []
    for unit in range(rack.units, 0, -1):
        row: dict = {'unit': unit}
        for face in ('front', 'rear'):
            if unit in covered[face]:
                row[face] = None  # covered by a rowspan from a row above; render nothing here
            elif unit in by_top[face]:
                device = by_top[face][unit]
                row[face] = {'device': device, 'span': device.height_u}
                covered[face].update(range(unit - device.height_u + 1, unit))
            else:
                row[face] = {'device': None, 'span': 1}
        rows.append(row)
    return rows


@login_required
@permission_required(('infra.view_device', 'infra.view_rack'), raise_exception=True)
@require_safe
def rack_detail(request, pk):
    show_services = request.user.has_perm('infra.view_service')
    prefetch = 'device_set__services' if show_services else 'device_set'
    rack = get_object_or_404(Rack.objects.prefetch_related(prefetch), pk=pk)
    rows = rack_elevation_rows(rack)
    if show_services:
        for row in rows:
            for face in ('front', 'rear'):
                if row[face] and row[face]['device']:
                    row[face]['state'] = worst_state(row[face]['device'])
    placing = placing_device(request)
    if placing:
        mark_places(rack, rows, placing)
    return render(request, 'infra/rack.html', {'rack': rack, 'rows': rows, 'usage': rack_usage(rack),
                                               'placing': placing})


def placing_device(request):
    """The device being moved when the rack view was opened to pick a unit for it."""
    pk = request.GET.get('place', '')
    if not (pk.isascii() and pk.isdecimal() and len(pk) < 19) or not request.user.has_perm('infra.change_device'):
        return None
    return Device.objects.filter(pk=int(pk)).first()


def mark_places(rack, rows, device):
    """Mark the units where the device fits, counting its height, without the space it holds now."""
    starts = set(free_rack_starts(rack.units, device.height_u, device.face, (
        (other.start_u, other.height_u, other.face) for other in rack.device_set.all() if other.pk != device.pk
    )))
    face = 'front' if device.face == 'both' else device.face
    for row in rows:
        cell = row[face]
        if row['unit'] in starts and cell is not None and not cell['device']:
            cell['place'] = urlencode({'rack': rack.pk, 'start_u': row['unit'], 'face': device.face})


@login_required
@permission_required(('infra.view_device', 'infra.view_rack'), raise_exception=True)
@require_safe
def rack_labels(request, pk):
    rack = get_object_or_404(Rack, pk=pk)
    labels = [{'device': device, 'url': device_url(request, device)}
              for device in rack.device_set.order_by('start_u', 'name')]
    for label in labels:
        label['qr_svg'] = qr_svg(label['url'])
    target = labels[0]['url'] if labels else device_url(request, Device(pk=0))
    return render(request, 'infra/rack_labels.html', {
        'rack': rack, 'labels': labels, 'base': target.rsplit('/devices/', 1)[0], 'loopback': loopback_target(target)})


def assistant_turn_summary(context):
    if context.get('agent_result'):
        result = context['agent_result']
        proposed = len(result['proposals'])
        summary = ' '.join(filter(None, (result['summary'], result['stopped'],
                                         f'Proposed changes: {proposed}.' if proposed else '')))
        return summary[:1000] or 'No answer.'
    if context.get('error'):
        return f'Error: {context["error"]}'[:200]
    if context.get('diagnostic_device'):
        return f'Diagnostics: {context["diagnostic_device"].asset_id} ({context.get("history_hours", "?")} h)'
    if context.get('approval'):
        return f'Proposed move: {context["before"]} → {context["after"]}'
    if context.get('show_status'):
        return 'Service status from the inventory'
    if context.get('searched'):
        count = len(context.get('results') or [])
        if not count:
            return 'No matching devices'
        return f'Found {count} device{"" if count == 1 else "s"}'
    return 'Request processed'


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def assistant(request):
    config = diagnostic_config()
    agent_model = agent_config()
    limit = AGENT_QUESTION_LIMIT if agent_model else QUESTION_LIMIT
    in_panel = request.GET.get('panel') == '1' or request.POST.get('panel') == '1'
    context = {'diagnostic_available': bool(config) and request.user.has_perm('infra.view_service'),
               'in_panel': in_panel, 'agent_available': bool(agent_model), 'question_limit': limit,
               'photo_available': bool(agent_model and vision_config()),
               'mac_lookup_available': bool(agent_model) and macvendor.enabled(),
               'scan_available': bool(agent_model) and scan_enabled()
                                 and request.user.has_perms(agent.TOOLS[agent.SCAN_TOOL][0]),
               'model_problem': config_problem(), 'time_limit': time_limit()}
    status = 200
    if request.method == 'POST' and not conversations.manage(request):
        conversation = conversations.current(request)
        example = 'status' if request.POST.get('example') == 'status' else None
        question = example or request.POST.get('question', '').strip()
        photo = request.FILES.get('photo') if agent_model and not example else None
        if photo and not question:
            question = 'Add or fill in the device in this photo.'
        followup = None if example else request.POST.get('followup')
        diagnostic = not example and (followup is not None or request.POST.get('mode') == 'diagnostic')
        context['diagnostic_selected'] = diagnostic
        context['question'] = question[:limit]
        guard, blocked = ExitStack(), ''
        if 1 <= len(question) <= limit and (diagnostic or photo or not direct_action(question)):
            try:
                guard.enter_context(busy.question(request.user))
            except busy.Busy as exc:
                blocked = str(exc)
        try:
            if not 1 <= len(question) <= limit:
                context['error'] = f'The question must be 1 to {limit} characters long.'
                status = 400
            elif blocked:
                context['error'], status = blocked, 429
                metrics.observe('assistant_questions', None, 'busy')
            elif agent_model and not diagnostic and (photo or not direct_action(question)):
                try:
                    text = agent.read_photo(photo) if photo else ''
                except ValueError as exc:
                    context['error'] = str(exc)
                    status = 400
                else:
                    asked = f'{question}\n\nText read from a photo by a model, which may misread characters:\n{text}' if text else question
                    online = macvendor.enabled() and request.POST.get('mac_lookup') == '1'
                    with metrics.Timer('assistant_questions') as timer:
                        result = agent.run(agent_model, request.user, asked, conversation.turns if conversation else [],
                                           online=online, photo_text=text, written=question,
                                           scan=context['scan_available'] and request.POST.get('network_scan') == '1')
                        timer.outcome = 'stopped' if result['stopped'] else 'answered'
                    result['photo_text'] = text
                    agent.keep_cards(request.session, result['proposals'])
                    context.update(agent_result=result, question='')
            elif diagnostic:
                if not request.user.has_perm('infra.view_service'):
                    raise PermissionDenied
                try:
                    if not config:
                        raise ValidationError('Local diagnostics are disabled. You can still search for equipment.')
                    device = followup_device(request, followup) if followup is not None else None
                    result = diagnostic_context(config, question, device=device)
                    context.update(result, diagnostic_followup=signing.dumps({
                        'session': followup_session(request), 'user': request.user.pk,
                        'device': result['diagnostic_device'].pk, 'revision': result['diagnostic_device'].revision,
                    }, salt=DIAGNOSTIC_FOLLOWUP_SALT))
                    if followup is not None:
                        context['question'] = ''
                except signing.BadSignature:
                    context['error'] = 'The report is out of date or belongs to another session. Start a new diagnostic.'
                    status = 409
                except ValidationError as exc:
                    context['error'] = '; '.join(exc.messages)
                    status = 400
                except (OSError, ValueError, TypeError) as exc:
                    slow = isinstance(exc, TimeoutError) or isinstance(getattr(exc, 'reason', None), TimeoutError)
                    context['error'] = ('The model did not answer in time. Use a faster model, or raise the time limit in '
                                        'Assistant settings.' if slow else
                                        'Diagnostics failed. Try again or open the availability panel.')
                    status = 400
            else:
                try:
                    action = validated(direct_action(question) or model_action(question))
                    if action['action'] == 'status':
                        if not request.user.has_perm('infra.view_service'):
                            raise ValidationError('Your account cannot view service status.')
                        context.update(services_context())
                        context['show_status'] = True
                    elif action['action'] == 'lookup':
                        results = list(inventory(action['query']).prefetch_related('addresses')[:10])
                        context.update(results=results, searched=True)
                        if results and request.user.has_perm('infra.view_service'):
                            context.update(services_context(results), show_lookup_services=True)
                    elif action['action'] == 'move':
                        context.update(move_draft(request.user, action))
                    else:
                        context['error'] = 'Unknown command. Try search SRV-01, status or move SRV-01 #1 U7.'
                except (ValidationError, ValueError, OSError) as exc:
                    if isinstance(exc, ValidationError):
                        context['error'] = '; '.join(exc.messages)
                    elif isinstance(exc, ModelError):
                        context['error'] = str(exc)
                    elif isinstance(exc, OSError):
                        context['error'] = 'The model could not be reached. The commands below work without it.'
                    else:
                        context['error'] = 'The question could not be interpreted. Try one of the commands below.'
                    status = 400
        finally:
            guard.close()
        conversations.add_turn(request, conversation, question[:500], assistant_turn_summary(context),
                               'agent_result' in context)
        context['answered'] = True
        if status == 200 and not context.get('error'):
            context['question'] = ''
    conversation = conversations.owned(request, request.session.get(conversations.CURRENT_KEY))
    context.update(conversation=conversation, thread=conversation.turns if conversation else [],
                   conversations=request.user.conversations.defer('turns'))
    return render(request, 'infra/_assistant_body.html' if in_panel else 'infra/assistant.html', context, status=status)


def followup_session(request):
    return salted_hmac(DIAGNOSTIC_FOLLOWUP_SALT, request.session.session_key or '', algorithm='sha256').hexdigest()


def followup_device(request, token):
    payload = signing.loads(token, salt=DIAGNOSTIC_FOLLOWUP_SALT, max_age=DIAGNOSTIC_FOLLOWUP_MAX_AGE)
    if (not request.session.session_key or payload['user'] != request.user.pk or
            not constant_time_compare(payload['session'], followup_session(request))):
        raise signing.BadSignature
    device = Device.objects.select_related('rack').filter(pk=payload['device'], revision=payload['revision']).first()
    if device is None:
        raise signing.BadSignature
    return device


def diagnostic_context(config, question, *, device=None):
    if device is None:
        query = diagnostic_action(config, question, 'lookup')
        devices = list(inventory(query)[:2]) if query else []
        if len(devices) != 1:
            raise ValidationError('Provide the exact identifier of a single device, for example its asset ID. '
                                  'To look for new devices, untick Local diagnostics and tick Scan the network.')
        device = devices[0]
    hours = diagnostic_action(config, question, 'history')
    until = timezone.now()
    since = until - timedelta(hours=hours)
    context = services_context([device])
    rows = context['services'][:20]
    history = Observation.objects.filter(service_id__in=[row['obj'].pk for row in rows],
                                         timestamp__range=(since, until)).order_by().values('service_id').annotate(
        count=Count('pk'), failures=Count('pk', filter=Q(up=False)),
        last_failure=Max('timestamp', filter=Q(up=False)),
    )
    summaries = {item['service_id']: item for item in history}
    for row in rows:
        row['summary'] = summaries.get(row['obj'].pk)
    return {**context, 'diagnostic_device': device, 'diagnostic_rows': rows,
            'history_limited': context['more_services'] or len(context['services']) > len(rows),
            'history_hours': hours, 'history_since': since, 'history_until': until}


def move_draft(user, action):
    if not user.has_perms(('infra.change_device', 'infra.view_rack')):
        raise PermissionDenied
    candidates = list(Device.objects.select_related('rack').filter(asset_id__iexact=action['query'])[:2])
    ident = action['rack']
    racks = Rack.objects.filter(pk=int(ident[1:])) if ident.startswith('#') and ident[1:].isascii() and ident[1:].isdigit() and len(ident) <= 19 else Rack.objects.filter(name__iexact=ident)
    racks = list(racks[:2])
    if len(candidates) != 1 or len(racks) != 1:
        raise ValidationError('An unambiguous asset ID and rack are required. Give the rack ID as #number.')
    device = candidates[0]
    before = device.position
    if (device.rack_id, device.start_u) == (racks[0].pk, action['unit']):
        raise ValidationError('The device is already in that position.')
    device.rack, device.start_u = racks[0], action['unit']
    device.full_clean()
    payload = {'user': user.pk, 'device': device.pk, 'rack': device.rack_id,
               'unit': device.start_u, 'revision': device.revision}
    return {'approval': signing.dumps(payload, salt='infra.move'), 'before': before, 'after': device.position}


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_POST
def apply_proposal(request):
    try:
        data = agent.load_proposal(request.user, request.POST.get('token', ''))
        if data['kind'] == 'device':
            device = save_device_proposal(request, data)
            if device is None:
                messages.success(request, f'{len(data["plan"])} devices saved.')
                return redirect('device_list')
            messages.success(request, f'{device.asset_id} saved.')
        elif data['kind'] == 'ports':
            device = save_port_proposal(request, data)
            messages.success(request, f'{len(data["names"])} port(s) added to {device.asset_id}.')
        else:
            raise signing.BadSignature
    except signing.BadSignature:
        return render(request, 'infra/assistant.html', {'error': 'The proposal has expired or is invalid. Ask again.'}, status=400)
    except (ValidationError, ValueError, IntegrityError, OperationalError, Device.DoesNotExist) as exc:
        error = ' '.join(exc.messages) if isinstance(exc, ValidationError) else str(exc) if isinstance(exc, ValueError) \
            else 'The inventory changed while saving. Ask again for a new proposal.'
        return render(request, 'infra/assistant.html', {'error': f'Nothing was saved. {error}'}, status=409)
    return redirect('device', pk=device.pk)


def save_device_proposal(request, data):
    if not request.user.has_perms(agent.TOOLS['propose_device'][0]):
        raise PermissionDenied
    plan = data['plan']
    require_import_update_permission(request, plan)
    if any(item['shared_with'] for item in plan) and not request.POST.get('allow_duplicate'):
        raise ValidationError('An IP address is already recorded elsewhere. Confirm it on the card to save anyway.')
    apply_csv(data['rows'], plan, actor=request.user, source='Assistant')
    created = list(Device.objects.filter(asset_id__in=[item['asset_id'] for item in plan if item['action'] == 'create']))
    note_change([device.pk for device in created], request.user, 'Added from the assistant')
    if len(plan) > 1:
        return None
    return created[0] if created else Device.objects.get(pk=plan[0]['pk'])


def save_port_proposal(request, data):
    if not request.user.has_perms(agent.TOOLS['propose_ports'][0]):
        raise PermissionDenied
    with transaction.atomic():
        device = Device.objects.select_for_update().get(pk=data['device'])
        taken = {name.casefold() for name in device.network_ports.values_list('name', flat=True)}
        if any(name.casefold() in taken for name in data['names']):
            raise ValidationError('A port with one of these names was added in the meantime.')
        for name in data['names']:
            NetworkPort(device=device, name=name).save()
        note_change([device.pk], request.user, f'{len(data["names"])} network port(s) added from the assistant')
    return device


@login_required
@permission_required(('infra.view_device', 'infra.change_device', 'infra.view_rack'), raise_exception=True)
@require_POST
def apply_move(request):
    try:
        payload = signing.loads(request.POST.get('approval', ''), salt='infra.move', max_age=600)
        if payload['user'] != request.user.pk:
            raise PermissionDenied
        with transaction.atomic():
            device = Device.objects.select_for_update().select_related('rack').filter(pk=payload['device']).first() if transaction.get_connection().vendor == 'sqlite' else Device.objects.select_for_update().filter(pk=payload['device']).first()
            if not device or device.revision != payload['revision']:
                raise ValidationError('The device has changed. Prepare a new proposal.')
            rack = Rack.objects.filter(pk=payload['rack']).first()
            if not rack:
                raise ValidationError('The selected rack no longer exists.')
            before = device.position
            device.rack, device.start_u = rack, payload['unit']
            device.save()
            Change.objects.create(device=device, actor=request.user, before=before, after=device.position)
    except signing.BadSignature:
        return render(request, 'infra/assistant.html', {'error': 'The proposal has expired or is invalid.'}, status=400)
    except (ValidationError, OperationalError) as exc:
        error = '; '.join(exc.messages) if isinstance(exc, ValidationError) else 'The database is busy. Prepare a new proposal.'
        return render(request, 'infra/assistant.html', {'error': error}, status=409)
    messages.success(request, 'Move saved.')
    return redirect('device', pk=device.pk)


@login_required
@require_safe
def import_template(request):
    response = HttpResponse(IMPORT_TEMPLATE.read_bytes(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="yourinfra-import-template.csv"'
    return response


@login_required
@permission_required(('infra.view_device', 'infra.add_device', 'infra.add_address'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def import_csv(request):
    context = {}
    status = 200
    if request.method == 'POST':
        try:
            if 'approval' in request.POST:
                token = signing.loads(request.POST['approval'], salt='infra.csv', max_age=600)
                staged = request.session.get('csv_stage_v2')
                if not staged or token != staged['token']:
                    raise ValueError('The CSV preview has expired. Upload the file again.')
                require_import_update_permission(request, staged['plan'])
                if ('counts' not in staged and any(item['shared_with'] for item in staged['plan'])
                        and not request.POST.get('allow_duplicate')):
                    return render(request, 'infra/import.html', {
                        'rows': staged['plan'], 'approval': request.POST['approval'], 'needs_confirmation': True,
                        'error': 'Nothing was imported. Some IP addresses are already in use; '
                                 'confirm that below or fix the file.',
                    }, status=409)
                if 'counts' not in staged:
                    staged['counts'] = apply_csv(staged['rows'], staged['plan'], actor=request.user)
                    request.session['csv_stage_v2'] = staged
                counts = staged['counts']
                messages.success(request, f'Added: {counts["create"]}. Updated: {counts["update"]}. Unchanged: {counts["skip"]}.')
                return redirect('dashboard')
            file = request.FILES.get('csv')
            if not file:
                raise ValueError('Select a CSV file.')
            rows = parse_csv(file)
            plan = plan_csv(rows)
            require_import_update_permission(request, plan)
            token = secrets.token_urlsafe(24)
            request.session['csv_stage_v2'] = {'token': token, 'rows': rows, 'plan': plan}
            context.update(rows=plan, approval=signing.dumps(token, salt='infra.csv'),
                           needs_confirmation=any(item['shared_with'] for item in plan))
        except csv.Error as exc:
            context['error'] = f'The file could not be read as CSV: {exc}.'
            status = 400
        except signing.BadSignature:
            context['error'] = 'The preview has expired. Upload the file again.'
            status = 400
        except ValidationError as exc:
            context['error'] = f'Nothing was imported. {" ".join(exc.messages)} Upload the file again to check the current state.'
            status = 409
        except (IntegrityError, OperationalError):
            context['error'] = 'Conflict while saving. Upload the file again to check the current state.'
            status = 409
        except ValueError as exc:
            context['error'] = str(exc)
            status = 400
    return render(request, 'infra/import.html', context, status=status)


def require_import_update_permission(request, plan):
    if any(item['action'] == 'update' for item in plan) and not request.user.has_perm('infra.change_device'):
        raise PermissionDenied
    if any('rack' in item['fields'] for item in plan) and not request.user.has_perm('infra.view_rack'):
        raise ValueError('Placing devices in racks needs permission to view racks. Leave the rack column empty.')
