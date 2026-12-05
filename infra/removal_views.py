"""Removing a device with everything recorded on it, and removing an empty rack."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .changes import note_change
from .forms import edit_token, rack_token
from .models import Change, Device, NetworkLink, NetworkPort, Rack, Service

CHANGED = 'This record changed after you opened the page. Check what will be removed and confirm again.'


def device_parts(device):
    links = NetworkLink.objects.filter(Q(port_a__device=device) | Q(port_b__device=device)).select_related(
        'port_a__device', 'port_b__device')
    return {
        'addresses': device.addresses.count(),
        'ports': NetworkPort.objects.filter(device=device).count(),
        'links': list(links),
        'services': Service.objects.filter(device=device).count(),
        'changes': Change.objects.filter(device=device).count(),
    }


def counted(count, one, many):
    return f'{count} {one if count == 1 else many}'


def missing_permissions(user, parts):
    needed = {'infra.delete_networkport': parts['ports'], 'infra.delete_networklink': parts['links'],
              'infra.delete_service': parts['services']}
    return [perm.split('.')[1] for perm, count in needed.items() if count and not user.has_perm(perm)]


@login_required
@permission_required(('infra.view_device', 'infra.delete_device'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def device_delete(request, pk):
    device = get_object_or_404(Device.objects.select_related('rack'), pk=pk)
    parts = device_parts(device)
    if missing_permissions(request.user, parts):
        raise PermissionDenied
    token, conflict, status = edit_token(device), '', 200
    if request.method == 'POST':
        try:
            with transaction.atomic():
                device = Device.objects.select_for_update().get(pk=pk)
                parts = device_parts(device)
                if request.POST.get('state') != edit_token(device):
                    conflict, status = CHANGED, 409
                else:
                    name = str(device)
                    neighbours = {end.device_id for link in parts['links'] for end in (link.port_a, link.port_b)}
                    neighbours.discard(device.pk)
                    for link in parts['links']:
                        link.delete()
                    Service.objects.filter(device=device).delete()
                    NetworkPort.objects.filter(device=device).delete()
                    Change.objects.filter(device=device).delete()
                    device.delete()
                    note_change(neighbours, request.user, 'Cable removed together with the device at its other end')
                    messages.success(request, f'{name} removed.')
                    return redirect('device_list')
        except Device.DoesNotExist:
            messages.info(request, 'The device was already removed.')
            return redirect('device_list')
        except (IntegrityError, OperationalError):
            conflict, status = CHANGED, 409
    lost = [counted(count, one, many) for count, one, many in (
        (parts['addresses'], 'address', 'addresses'),
        (parts['ports'], 'port', 'ports'),
        (len(parts['links']), 'cable, also from the other device', 'cables, also from the other devices'),
        (parts['services'], 'monitored service and its measurements', 'monitored services and their measurements'),
        (parts['changes'], 'timeline entry', 'timeline entries'),
    ) if count]
    warning = ('This also removes ' + ', '.join(lost) + '. The audit log keeps a record of the removal.'
               if lost else 'The audit log keeps a record of the removal.')
    return render(request, 'infra/confirm_delete.html', {
        'device': device, 'title': f'Remove {device.name}?', 'warning': warning,
        'back': reverse('device', args=[device.pk]), 'submit': 'Remove device', 'state': token, 'conflict': conflict,
    }, status=status)


@login_required
@permission_required(('infra.view_rack', 'infra.delete_rack'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def rack_delete(request, pk):
    rack = get_object_or_404(Rack, pk=pk)
    back = reverse('rack', args=[rack.pk]) if request.user.has_perm('infra.view_device') else reverse('rack_list')
    token, conflict, status = rack_token(rack), '', 200
    devices = rack.device_set.count()
    if request.method == 'POST':
        try:
            with transaction.atomic():
                rack = Rack.objects.select_for_update().get(pk=pk)
                devices = rack.device_set.count()
                if request.POST.get('state') != rack_token(rack):
                    conflict, status = CHANGED, 409
                elif devices:
                    conflict, status = 'Move or remove the devices in this rack first.', 409
                else:
                    name = str(rack)
                    rack.delete()
                    messages.success(request, f'Rack {name} removed.')
                    return redirect('rack_list')
        except Rack.DoesNotExist:
            return redirect('rack_list')
    return render(request, 'infra/rack_delete.html', {
        'rack': rack, 'devices': devices, 'back': back, 'state': token, 'conflict': conflict,
    }, status=status)
