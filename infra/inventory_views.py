"""Operator screens for browsing, searching and editing the inventory."""
from datetime import timedelta
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import agent
from .attention import WARRANTY_SOON_DAYS, unconnected_ports
from .duplicates import other_holders, shared_ips
from .forms import DEVICE_FIELDS, AddressFormSet, DeviceForm, RackForm, edit_token, rack_token
from .ipam import free_addresses, occupants_by_network, reservation_ranges
from .models import Address, Change, Device, Rack, Subnet
from .rules import STATE_PRIORITY, free_rack_starts
from .search import (clean_query, device_filter, exact_device_filter, exact_ip, full_ip, match_reason,
                     starts_with_ip)

PAGE_SIZE = 50
SEARCH_LIMIT = 8
FREE_CHOICES = 8  # enough for every address row added in one go
SORT_OPTIONS = {
    'name': ('Name', ('name', 'pk')),
    'asset_id': ('Asset ID', ('asset_id',)),
    'warranty': ('Warranty end', ('warranty_until', 'name', 'pk')),
}
WARRANTY_OPTIONS = {'expired': 'Expired', 'soon': f'Ends within {WARRANTY_SOON_DAYS} days', 'none': 'Not recorded'}
PLACEMENT_OPTIONS = {'racked': 'In a rack', 'unracked': 'Not in a rack'}
ADDRESS_OPTIONS = {'with_ip': 'Has an IP address', 'without_ip': 'No IP address', 'duplicate': 'Duplicate IP'}
MISSING_OPTIONS = {'location': 'No location'}
CABLING_OPTIONS = {'unconnected': 'Port without a cable'}
IP_MATCH_OPTIONS = {'prefix': 'Addresses starting with the search text'}
QUICK_FILTERS = (('All', {}), ('Not in a rack', {'placement': 'unracked'}),
                 ('Warranty expired', {'warranty': 'expired'}), ('Warranty ending', {'warranty': 'soon'}),
                 ('Duplicate IP', {'addresses': 'duplicate'}), ('No IP', {'addresses': 'without_ip'}),
                 ('No location', {'missing': 'location'}))


def filtered_devices(request):
    """Apply the filters held in the query string.

    Unknown values are ignored rather than rejected, so an old bookmark still opens.
    """
    params = request.GET
    can_view_racks = request.user.has_perm('infra.view_rack')
    can_view_ports = request.user.has_perm('infra.view_networkport')
    filters = {'q': clean_query(params.get('q')), 'location': clean_query(params.get('location')),
               'vendor': clean_query(params.get('vendor'))}
    for key, options in (('warranty', WARRANTY_OPTIONS), ('placement', PLACEMENT_OPTIONS),
                         ('addresses', ADDRESS_OPTIONS), ('sort', SORT_OPTIONS), ('ip_match', IP_MATCH_OPTIONS),
                         ('missing', MISSING_OPTIONS), ('cabling', CABLING_OPTIONS if can_view_ports else {})):
        filters[key] = params.get(key) if params.get(key) in options else ''
    rack = params.get('rack', '')
    filters['rack'] = rack if can_view_racks and rack.isascii() and rack.isdigit() and len(rack) < 19 else ''

    devices = Device.objects.select_related('rack').prefetch_related('addresses')
    if not full_ip(filters['q']):
        filters['ip_match'] = ''  # only a complete address has a separate "longer addresses" view
    if filters['ip_match']:
        devices = devices.filter(pk__in=starts_with_ip(filters['q'], Address))
    elif filters['q']:
        devices = devices.filter(device_filter(filters['q'], Address))
    if filters['location']:
        devices = devices.filter(Q(rack__location__icontains=filters['location']) |
                                 Q(rack__isnull=True, location__icontains=filters['location']))
    if filters['vendor']:
        devices = devices.filter(vendor__iexact=filters['vendor'])
    if filters['rack']:
        devices = devices.filter(rack_id=int(filters['rack']))
    if filters['placement']:
        devices = devices.filter(rack__isnull=filters['placement'] == 'unracked')
    today = timezone.now().date()
    if filters['warranty'] == 'expired':
        devices = devices.filter(warranty_until__lt=today)
    elif filters['warranty'] == 'soon':
        devices = devices.filter(warranty_until__range=(today, today + timedelta(days=WARRANTY_SOON_DAYS)))
    elif filters['warranty'] == 'none':
        devices = devices.filter(warranty_until__isnull=True)
    if filters['addresses'] == 'duplicate':
        devices = devices.filter(pk__in=Address.objects.filter(ip__in=shared_ips()).values('device_id'))
    elif filters['addresses']:
        with_ip = Q(pk__in=Address.objects.filter(ip__isnull=False).values('device_id'))
        devices = devices.filter(with_ip if filters['addresses'] == 'with_ip' else ~with_ip)
    if filters['missing'] == 'location':
        devices = devices.filter(rack__isnull=True, location='')
    if filters['cabling'] == 'unconnected':
        # A device with no ports is not a device with an uncabled port.
        devices = devices.filter(pk__in=unconnected_ports().values('device_id'))
    return devices.order_by(*SORT_OPTIONS[filters['sort'] or 'name'][1]), filters


def worst_state(device):
    """The most urgent state among a device's services, or None without services."""
    states = [service.state for service in device.services.all()]
    return min(states, key=STATE_PRIORITY.__getitem__) if states else None


def longer_address_count(filters, devices):
    """Devices left out because a complete address only matches exactly."""
    if filters['ip_match'] or not full_ip(filters['q']):
        return 0
    return Device.objects.filter(pk__in=starts_with_ip(filters['q'], Address)).exclude(
        pk__in=devices.values('pk')).count()


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_safe
def device_list(request):
    devices, filters = filtered_devices(request)
    can_view_services = request.user.has_perm('infra.view_service')
    if can_view_services:
        devices = devices.prefetch_related('services')
    page = Paginator(devices, PAGE_SIZE).get_page(request.GET.get('page'))
    if can_view_services:
        for device in page.object_list:
            device.service_state = worst_state(device)
    active = {key: value for key, value in filters.items() if value}
    narrowing = {key: value for key, value in active.items() if key != 'sort'}
    quick_filters = list(QUICK_FILTERS)
    if request.user.has_perm('infra.view_networkport'):
        quick_filters.append(('Uncabled ports', {'cabling': 'unconnected'}))
    chips = [(label, urlencode(params), narrowing == params) for label, params in quick_filters]
    page_ips = [address.ip for device in page.object_list for address in device.addresses.all() if address.ip]
    context = {
        'page': page, 'filters': filters, 'filtered': bool(narrowing), 'chips': chips,
        'query_string': urlencode(active), 'more_filters': sum(key not in ('q', 'ip_match') for key in active),
        'longer_count': longer_address_count(filters, devices),
        'longer_query': urlencode({**active, 'ip_match': 'prefix'}),
        'duplicate_ips': set(shared_ips().filter(ip__in=page_ips).values_list('ip', flat=True)),
        'vendors': Device.objects.exclude(vendor='').order_by('vendor').values_list('vendor', flat=True).distinct(),
        'warranty_options': WARRANTY_OPTIONS, 'placement_options': PLACEMENT_OPTIONS,
        'address_options': ADDRESS_OPTIONS, 'missing_options': MISSING_OPTIONS,
        'cabling_options': CABLING_OPTIONS if request.user.has_perm('infra.view_networkport') else {},
        'show_services': can_view_services,
        'sort_options': {key: label for key, (label, _) in SORT_OPTIONS.items()},
    }
    if request.user.has_perm('infra.view_rack'):
        context['racks'] = Rack.objects.all()
    return render(request, 'infra/device_list.html', context)


def result_group(title, queryset, query, more_url):
    devices = list(queryset[:SEARCH_LIMIT + 1])
    return {'title': title, 'rows': [(device, match_reason(device, query)) for device in devices[:SEARCH_LIMIT]],
            'more_url': more_url if len(devices) > SEARCH_LIMIT else ''}


def device_groups(query):
    base = Device.objects.select_related('rack').prefetch_related('addresses')
    list_url = f"{reverse('device_list')}?{urlencode({'q': query})}"
    exact = base.filter(exact_device_filter(query, Address))
    if full_ip(query):
        longer = base.filter(pk__in=starts_with_ip(query, Address)).exclude(pk__in=exact.values('pk'))
        return [result_group('Exact match', exact, query, list_url),
                result_group(f'Addresses starting with {query}', longer, query, f'{list_url}&ip_match=prefix')]
    first = list(exact[:SEARCH_LIMIT + 1])
    rest = base.filter(device_filter(query, Address)).exclude(pk__in=[device.pk for device in first])
    devices = first + list(rest[:max(SEARCH_LIMIT + 1 - len(first), 0)])
    return [{'title': 'Devices', 'more_url': list_url if len(devices) > SEARCH_LIMIT else '',
             'rows': [(device, match_reason(device, query)) for device in devices[:SEARCH_LIMIT]]}]


def search_results(user, query):
    results = {}
    if user.has_perm('infra.view_device'):
        groups = device_groups(query)
        results['no_exact_ip'] = bool(full_ip(query) and not groups[0]['rows'])
        results['device_groups'] = [group for group in groups if group['rows']]
        results['devices'] = [row for group in results['device_groups'] for row in group['rows']]
    if user.has_perm('infra.view_rack'):
        results['racks'] = list(Rack.objects.filter(
            Q(name__icontains=query) | Q(location__icontains=query))[:SEARCH_LIMIT])
    if user.has_perms(('infra.view_device', 'infra.view_subnet')):
        ip = exact_ip(query)
        subnets = []
        for subnet in Subnet.objects.select_related('vlan'):
            if (query.lower() in subnet.cidr.lower() or query.lower() in subnet.name.lower()
                    or (ip and subnet.occupies(ip))):
                subnets.append(subnet)
        results['subnets'] = subnets[:SEARCH_LIMIT]
    results['found'] = any(results.get(key) for key in ('devices', 'racks', 'subnets'))
    return results


@login_required
@require_safe
def search(request):
    query = clean_query(request.GET.get('q'))
    context = {'query': query}
    if query:
        context.update(search_results(request.user, query))
    in_panel = request.GET.get('panel') == '1'
    return render(request, 'infra/_search_results.html' if in_panel else 'infra/search.html', context)


def describe(device, fields):
    return [f"{name}: {getattr(device, name) if getattr(device, name) not in (None, '') else '—'}" for name in fields]


def address_lines(device):
    return {pk: ' '.join(filter(None, (ip, mac, f'({role})')))
            for pk, ip, mac, role in Address.objects.filter(device=device).values_list('pk', 'ip', 'mac', 'role')}


def record_change(device, actor, old_device, old_addresses):
    changed = [name for name in DEVICE_FIELDS
               if getattr(old_device, name) != getattr(device, name)]
    before, after = describe(old_device, changed), describe(device, changed)
    new_addresses = address_lines(device)
    for pk in sorted(set(old_addresses) | set(new_addresses)):
        old, new = old_addresses.get(pk), new_addresses.get(pk)
        if old != new:
            before.append(f'address: {old or "—"}')
            after.append(f'address: {new or "—"}')
    if before:
        Change.objects.create(device=device, actor=actor, before='; '.join(before), after='; '.join(after))


def warn_about_shared_addresses(request, device):
    ips = Address.objects.filter(device=device, ip__isnull=False).values_list('ip', flat=True)
    for other in other_holders(ips, device.pk)[:5]:
        messages.warning(request, f'{other.ip} is also recorded on {other.device}.')


def entered_ips(formset, stored):
    """IPs this submission adds or changes; unchanged ones were accepted earlier."""
    if formset is None:
        return set()
    return {form.cleaned_data['ip'] for form in formset.forms
            if form.cleaned_data.get('ip') and not form.cleaned_data.get('DELETE')
            and stored.get(form.instance.pk) != form.cleaned_data['ip']}


def unconfirmed_duplicates(data, formset, stored, device_pk):
    """Holders of entered IPs that the operator has not explicitly accepted."""
    holders = other_holders(entered_ips(formset, stored), device_pk)
    accepted = set(data.getlist('duplicate_ip')) if data.get('allow_duplicate') else set()
    return holders if {holder.ip for holder in holders} - accepted else []


@login_required
@permission_required(('infra.view_device', 'infra.add_device'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def device_create(request):
    return device_editor(request, None)


@login_required
@permission_required(('infra.view_device', 'infra.change_device'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def device_edit(request, pk):
    get_object_or_404(Device, pk=pk)
    return device_editor(request, pk)


def return_path(request):
    """A local page to go back to after saving; anything else is ignored."""
    target = request.POST.get('next') or request.GET.get('next') or ''
    safe = target.startswith('/') and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure())
    return target if safe else ''


def requested_ip(request):
    """The address a "use this IP" link asked to prefill, if it is one."""
    return exact_ip(request.GET.get('ip', ''))


def free_networks(user):
    """Per network, a few unrecorded addresses for the form to offer."""
    if not user.has_perm('infra.view_subnet'):
        return []
    occupants = occupants_by_network(Address.objects.filter(ip__isnull=False).only('pk', 'ip'))
    offers = []
    for subnet in Subnet.objects.all():
        free = free_addresses(subnet.network, occupants(subnet.network), FREE_CHOICES,
                              reservations=reservation_ranges(subnet.network, subnet.reservations))
        if free:
            offers.append({'subnet': subnet, 'free': free})
    return offers


def device_editor(request, pk):
    creating = pk is None
    next_path = return_path(request)
    user = request.user
    rights = {'can_add': user.has_perm('infra.add_address'),
              'can_change': not creating and user.has_perm('infra.change_address')}
    can_delete = not creating and user.has_perm('infra.delete_address')
    show_addresses = rights['can_add'] or (not creating and (rights['can_change'] or can_delete))
    data = request.POST if request.method == 'POST' else None
    status, conflict, duplicates = 200, '', []
    initial = {}
    proposed = proposed_row(request, pk) if data is None else None
    if data is None:
        # The rack view links here with the clicked position filled in, also to move a device.
        initial = {name: request.GET[name] for name in ('rack', 'start_u', 'height_u', 'face') if name in request.GET}
        if proposed:
            initial.update(proposed['fields'])
    try:
        with transaction.atomic():
            device = Device() if creating else Device.objects.select_for_update().get(pk=pk)
            token = '' if creating else edit_token(device)
            old_device = None if creating else Device.objects.get(pk=pk)
            old_addresses = {} if creating else address_lines(device)
            stored_ips = {} if creating else dict(Address.objects.filter(device=device).values_list('pk', 'ip'))
            form = DeviceForm(data, instance=device, initial=initial, can_place=user.has_perm('infra.view_rack'))
            formset = None
            if show_addresses:
                # Prefill only the unsubmitted form: as bound "initial" an untouched row would be ignored.
                prefill = requested_ip(request) if creating and data is None else None
                address = [{'ip': prefill}] if prefill else None
                if proposed and (proposed['ip'] or proposed['mac']):
                    address = [{'ip': proposed['ip'] or None, 'mac': proposed['mac'], 'role': proposed['role']}]
                formset = AddressFormSet(data, instance=device, prefix='addresses', initial=address, **rights)
                formset.can_delete = can_delete
            if data is not None:
                if not creating and data.get('state') != token:
                    conflict = ('This device changed after you opened the form. Nothing was saved. '
                                'Reload the current record and make your changes again.')
                    # Keep showing the stale token so that resubmitting cannot overwrite the newer data.
                    token, status = data.get('state', ''), 409
                else:
                    form_ok = form.is_valid()
                    addresses_ok = formset is None or formset.is_valid()
                    if form_ok and addresses_ok:
                        if not creating and not form.has_changed() and not (formset and formset.has_changed()):
                            messages.info(request, 'Nothing to save.')
                            return redirect(next_path or reverse('device', args=[pk]))
                        duplicates = unconfirmed_duplicates(data, formset, stored_ips, pk)
                    if form_ok and addresses_ok and not duplicates:
                        device = form.save()
                        if formset is not None:
                            formset.instance = device
                            formset.save()
                        if not creating:
                            record_change(device, user, old_device, old_addresses)
                        messages.success(request, 'Device added.' if creating else f'Changes to {device.name} saved.')
                        warn_about_shared_addresses(request, device)
                        return redirect(next_path or reverse('device', args=[device.pk]))
                    status = 409 if duplicates else 400
    except ValidationError as exc:
        conflict, status = '; '.join(exc.messages), 409
    except (IntegrityError, OperationalError):
        conflict, status = 'The record could not be saved because of a concurrent change. Try again.', 409
    return render(request, 'infra/device_form.html', {
        'form': form, 'formset': formset, 'creating': creating, 'device_pk': pk, 'state': token,
        'conflict': conflict, 'can_delete_addresses': can_delete, 'duplicates': duplicates,
        'duplicate_ips': sorted({holder.ip for holder in duplicates}), 'next': next_path,
        'free_networks': free_networks(user) if rights['can_add'] or rights['can_change'] else [],
        'position_prefilled': not creating and bool(initial) and not proposed,
        'from_proposal': bool(proposed),
    }, status=status)


def proposed_row(request, pk):
    """A row of an assistant card that this form was opened from, if it is meant for this form."""
    rows = agent.card_rows(request, request.GET.get('proposal'))
    try:
        row = rows[int(request.GET.get('row', 0))] if rows else None
    except (IndexError, ValueError):
        return None
    if row is None or row['pk'] != pk or row['action'] == 'skip':
        return None
    return row


def rack_usage(rack):
    """Occupied units, counted once however many faces use them."""
    used = set()
    for device in rack.device_set.all():
        if device.start_u is not None:
            used.update(range(device.start_u, device.start_u + device.height_u))
    return {'used': len(used), 'free': rack.units - len(used), 'percent': round(100 * len(used) / rack.units),
            'devices': len(rack.device_set.all())}


class RackFitForm(forms.Form):
    height = forms.IntegerField(label='Height (U)', min_value=1, max_value=32767, initial=2)
    face = forms.ChoiceField(choices=[('both', 'Both'), ('front', 'Front'), ('rear', 'Rear')])
    location = forms.CharField(max_length=160, required=False)


@login_required
@permission_required('infra.view_rack', raise_exception=True)
@require_safe
def rack_list(request):
    show_devices = request.user.has_perm('infra.view_device')
    racks = Rack.objects.prefetch_related('device_set') if show_devices else Rack.objects.all()
    fit_form = RackFitForm(request.GET if 'height' in request.GET else None) if show_devices else None
    fit = fit_form.cleaned_data if fit_form is not None and fit_form.is_valid() else None
    if fit and fit['location']:
        racks = racks.filter(location__icontains=fit['location'])
    rows = []
    for rack in racks:
        placements = []
        if fit:
            starts = free_rack_starts(rack.units, fit['height'], fit['face'], (
                (device.start_u, device.height_u, device.face) for device in rack.device_set.all()
            ))
            if not starts:
                continue
            placements = [(unit, urlencode({'rack': rack.pk, 'start_u': unit, 'height_u': fit['height'],
                                             'face': fit['face']})) for unit in starts[:10]]
        rows.append({'rack': rack, 'usage': rack_usage(rack) if show_devices else None,
                     'placements': placements, 'more_placements': len(starts) - len(placements) if fit else 0})
    return render(request, 'infra/rack_list.html', {'rows': rows, 'fit_form': fit_form, 'fit': fit})


@login_required
@permission_required(('infra.view_rack', 'infra.add_rack'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def rack_create(request):
    return rack_editor(request, None)


@login_required
@permission_required(('infra.view_rack', 'infra.change_rack'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def rack_edit(request, pk):
    get_object_or_404(Rack, pk=pk)
    return rack_editor(request, pk)


def rack_editor(request, pk):
    creating = pk is None
    data = request.POST if request.method == 'POST' else None
    status, conflict = 200, ''
    try:
        with transaction.atomic():
            # The row lock is the same one Device.save takes, so nothing can be
            # mounted above a new height while it is being checked.
            rack = Rack() if creating else Rack.objects.select_for_update().get(pk=pk)
            token = '' if creating else rack_token(rack)
            form = RackForm(data, instance=rack)
            if data is not None:
                if not creating and data.get('state') != token:
                    conflict = 'This rack changed after you opened the form. Nothing was saved.'
                    token, status = data.get('state', ''), 409
                elif form.is_valid():
                    rack = form.save()
                    messages.success(request, 'Rack added.' if creating else 'Changes saved.')
                    if request.user.has_perm('infra.view_device'):
                        return redirect('rack', pk=rack.pk)
                    return redirect('rack_list')
                else:
                    status = 400
    except (IntegrityError, OperationalError):
        conflict, status = 'The rack could not be saved because of a concurrent change. Try again.', 409
    return render(request, 'infra/rack_form.html', {
        'form': form, 'creating': creating, 'rack_pk': pk, 'state': token, 'conflict': conflict,
    }, status=status)


NOTE_LIMIT = 1000


@login_required
@permission_required(('infra.view_device', 'infra.change_device'), raise_exception=True)
@require_POST
def device_note(request, pk):
    """Append a dated line to the notes, without the edit form and its check for concurrent changes."""
    text = ' '.join(request.POST.get('note', '').split())
    if not text:
        messages.error(request, 'The note is empty.')
    elif len(text) > NOTE_LIMIT:
        messages.error(request, f'A note can have at most {NOTE_LIMIT} characters; this one has {len(text)}.')
    else:
        with transaction.atomic():
            device = get_object_or_404(Device.objects.select_for_update(), pk=pk)
            stamp = timezone.localtime().strftime('%Y-%m-%d %H:%M')
            line = f'{stamp} {request.user.get_username()}: {text}'
            device.notes = f'{device.notes.rstrip()}\n{line}' if device.notes.strip() else line
            device.save()
            Change.objects.create(device=device, actor=request.user, before='—', after='Note added')
        messages.success(request, 'Note added.')
    return redirect(reverse('device', args=[pk]) + '#notes-title')
