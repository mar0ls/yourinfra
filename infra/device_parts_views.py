"""Ports, cables and monitored services, edited from the device they belong to."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .changes import note_change
from .forms import PortForm, ServiceForm, port_link, port_peer, port_token, service_token
from .models import Device, NetworkLink, NetworkPort, Service

PORT_VIEW = ('infra.view_device', 'infra.view_networkport', 'infra.view_networklink')
SERVICE_VIEW = ('infra.view_device', 'infra.view_service')
CONCURRENT = 'Nothing was saved because of a concurrent change. Try again.'
CHANGED = 'This record changed after you opened the form. Nothing was saved.'


def port_rights(user):
    return {name: user.has_perm(f'infra.{codename}') for name, codename in (
        ('add_port', 'add_networkport'), ('change_port', 'change_networkport'), ('add_link', 'add_networklink'),
        ('delete_link', 'delete_networklink'), ('view_vlan', 'view_vlan'))}


def render_form(request, device, form, *, title, back, submit, state='', conflict='', status=200, ports=None):
    return render(request, 'infra/part_form.html', {
        'device': device, 'form': form, 'title': title, 'back': back, 'submit': submit,
        'state': state, 'conflict': conflict, 'reload': request.path, 'peer_ports': ports,
    }, status=status)


PORT_LIST_LIMIT = 5000


def ports_by_device():
    """Port names per device, with what each is connected to, for the "port on that device" suggestions."""
    peers = {}
    for link in NetworkLink.objects.select_related('port_a__device', 'port_b__device')[:PORT_LIST_LIMIT]:
        peers[link.port_a_id] = f'{link.port_b.device.name} {link.port_b.name}'
        peers[link.port_b_id] = f'{link.port_a.device.name} {link.port_a.name}'
    ports = {}
    for pk, device_id, name in NetworkPort.objects.order_by('device_id', 'name').values_list(
            'pk', 'device_id', 'name')[:PORT_LIST_LIMIT]:
        ports.setdefault(str(device_id), []).append([name, peers.get(pk, '')])
    return ports


@login_required
@permission_required((*PORT_VIEW, 'infra.add_networkport'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def port_create(request, pk):
    return port_editor(request, pk, None)


@login_required
@permission_required(PORT_VIEW, raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def port_edit(request, pk, port_pk):
    rights = port_rights(request.user)
    if not (rights['change_port'] or rights['add_link'] or rights['delete_link']):
        raise PermissionDenied
    return port_editor(request, pk, port_pk)


def port_editor(request, device_pk, port_pk):
    device = get_object_or_404(Device, pk=device_pk)
    if port_pk is not None:
        get_object_or_404(NetworkPort, pk=port_pk, device=device)
    back = reverse('device_connections', args=[device.pk])
    data = request.POST if request.method == 'POST' else None
    status, conflict = 200, ''
    try:
        with transaction.atomic():
            if port_pk is None:
                port, token = NetworkPort(device=device), ''
            else:
                port = NetworkPort.objects.select_for_update().get(pk=port_pk, device=device)
                token = port_token(port)
            form = PortForm(data, port=port, rights=port_rights(request.user))
            if data is not None:
                if port_pk is not None and data.get('state') != token:
                    conflict, token, status = CHANGED, data.get('state', ''), 409
                elif not form.is_valid():
                    status = 400
                elif port_pk is not None and not form.has_changed():
                    messages.info(request, 'Nothing to save.')
                    return redirect(back)
                else:
                    old_peer = form.peer
                    port = form.save()
                    new_peer = port_peer(port)
                    affected = [device.pk]
                    if (old_peer and old_peer.pk) != (new_peer and new_peer.pk):
                        affected += [peer.device_id for peer in (old_peer, new_peer) if peer]
                    note_change(affected, request.user,
                                'Network port added' if port_pk is None else 'Network port or cabling changed')
                    created = form.created_peer
                    if len(form.names) > 1:
                        messages.success(request, f'{len(form.names)} ports added, {form.names[0]} to {form.names[-1]}.')
                    else:
                        messages.success(request, f'Port {port.name} saved.' + (
                            f' Port {created.name} was created on {created.device}.' if created else ''))
                    return redirect(back)
    except ValidationError as exc:
        conflict, status = '; '.join(exc.messages), 409
    except (IntegrityError, OperationalError, NetworkPort.DoesNotExist):
        conflict, status = CONCURRENT, 409
    return render_form(request, device, form, title='Add port' if port_pk is None else 'Edit port', back=back,
                       submit='Add port' if port_pk is None else 'Save port', state=token, conflict=conflict,
                       status=status, ports=ports_by_device() if 'peer_device' in form.fields else None)


@login_required
@permission_required((*PORT_VIEW, 'infra.delete_networkport'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def port_delete(request, pk, port_pk):
    port = get_object_or_404(NetworkPort.objects.select_related('device'), pk=port_pk, device_id=pk)
    peer = port_peer(port)
    if peer and not request.user.has_perm('infra.delete_networklink'):
        raise PermissionDenied
    back = reverse('device_connections', args=[pk])
    token, status, conflict = port_token(port), 200, ''
    if request.method == 'POST':
        try:
            with transaction.atomic():
                port = NetworkPort.objects.select_for_update().select_related('device').get(pk=port.pk)
                if request.POST.get('state') != port_token(port):
                    # The cable shown on the confirmation page is no longer the one that would go.
                    conflict, status = CHANGED, 409
                else:
                    link = port_link(port)
                    affected = [port.device_id, *([peer.device_id] if peer else [])]
                    if link:
                        link.delete()
                    name = port.name
                    port.delete()
                    note_change(affected, request.user, 'Network port removed')
                    messages.success(request, f'Port {name} removed.')
                    return redirect(back)
        except (IntegrityError, OperationalError, NetworkPort.DoesNotExist):
            conflict, status = CONCURRENT, 409
    warning = f'The cable to {peer.device} port {peer.name} will be removed too.' if peer else ''
    return render(request, 'infra/confirm_delete.html', {
        'device': port.device, 'title': f'Remove port {port.name}?', 'warning': warning, 'back': back,
        'submit': 'Remove port', 'state': token, 'conflict': conflict,
    }, status=status)


@login_required
@permission_required((*SERVICE_VIEW, 'infra.add_service'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def service_create(request, pk):
    return service_editor(request, pk, None)


@login_required
@permission_required((*SERVICE_VIEW, 'infra.change_service'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def service_edit(request, pk, service_pk):
    return service_editor(request, pk, service_pk)


def service_editor(request, device_pk, service_pk):
    device = get_object_or_404(Device, pk=device_pk)
    if service_pk is not None:
        get_object_or_404(Service, pk=service_pk, device=device)
    back = reverse('device', args=[device.pk])
    data = request.POST if request.method == 'POST' else None
    status, conflict = 200, ''
    try:
        with transaction.atomic():
            if service_pk is None:
                service, token = Service(device=device), ''
            else:
                service = Service.objects.select_for_update().get(pk=service_pk, device=device)
                token = service_token(service)
            form = ServiceForm(data, instance=service)
            if data is not None:
                if service_pk is not None and data.get('state') != token:
                    conflict, token, status = CHANGED, data.get('state', ''), 409
                elif not form.is_valid():
                    status = 400
                else:
                    if service_pk is None:
                        form.save()
                        note_change([device.pk], request.user, 'Monitored service linked')
                    elif form.has_changed():
                        # Only the edited columns: a running sync owns the measured ones.
                        form.instance.save(update_fields=['name', 'interval'])
                    messages.success(request, 'Service saved. Its state appears after the next sync.'
                                     if service_pk is None else 'Service saved.')
                    return redirect(back)
    except (IntegrityError, OperationalError, Service.DoesNotExist):
        conflict, status = CONCURRENT, 409
    return render_form(request, device, form, title='Link a monitor' if service_pk is None else 'Edit service',
                       back=back, submit='Link monitor' if service_pk is None else 'Save service', state=token,
                       conflict=conflict, status=status)


@login_required
@permission_required((*SERVICE_VIEW, 'infra.delete_service'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def service_delete(request, pk, service_pk):
    service = get_object_or_404(Service.objects.select_related('device'), pk=service_pk, device_id=pk)
    back = reverse('device', args=[pk])
    if request.method == 'POST':
        with transaction.atomic():
            service.delete()
            note_change([pk], request.user, 'Monitored service removed')
        messages.success(request, 'Service removed.')
        return redirect(back)
    count = service.observations.count()
    return render(request, 'infra/confirm_delete.html', {
        'device': service.device, 'title': f'Remove service {service.name}?', 'back': back, 'submit': 'Remove service',
        'warning': f'{count} stored measurement{"" if count == 1 else "s"} will be deleted. '
                   'The monitor itself keeps running in uptime-mini.',
    })
