"""Add, edit and remove networks and VLANs."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .forms import SubnetForm, VlanForm, subnet_token, vlan_token
from .models import Subnet, Vlan

VIEW = ('infra.view_device', 'infra.view_subnet')
VLAN_VIEW = (*VIEW, 'infra.view_vlan')
CONCURRENT = 'Nothing was saved because of a concurrent change. Try again.'
CHANGED = 'This record changed after you opened the form. Nothing was saved.'


def network_url(subnet):
    return f"{reverse('subnets')}?subnet={subnet.pk}#subnet-{subnet.pk}"


def record_editor(request, *, model, pk, make_form, token_of, titles, destination):
    """Create or edit one network or VLAN, refusing to overwrite newer data."""
    creating = pk is None
    if not creating:
        get_object_or_404(model, pk=pk)
    data = request.POST if request.method == 'POST' else None
    status, conflict = 200, ''
    try:
        with transaction.atomic():
            record = model() if creating else model.objects.select_for_update().get(pk=pk)
            token = '' if creating else token_of(record)
            form = make_form(data, record)
            if data is not None:
                if not creating and data.get('state') != token:
                    conflict, token, status = CHANGED, data.get('state', ''), 409
                elif not form.is_valid():
                    status = 400
                else:
                    record = form.save()
                    return destination(record)
    except (IntegrityError, OperationalError, model.DoesNotExist):
        conflict, status = CONCURRENT, 409
    return render(request, 'infra/network_form.html', {
        'form': form, 'title': titles[0] if creating else titles[1], 'submit': titles[0] if creating else 'Save changes',
        'state': token, 'conflict': conflict, 'creating': creating, 'is_network': model is Subnet,
    }, status=status)


def subnet_editor(request, pk):
    def saved(subnet):
        messages.success(request, f'Network {subnet.cidr} saved.')
        overlapping = [other.cidr for other in Subnet.objects.exclude(pk=subnet.pk)
                       if other.network.version == subnet.network.version and other.network.overlaps(subnet.network)]
        if overlapping:
            messages.warning(request, f'{subnet.cidr} overlaps {", ".join(overlapping[:5])}.')
        return redirect(network_url(subnet))

    can_view_vlan = request.user.has_perm('infra.view_vlan')
    initial = {}
    if pk is None and can_view_vlan and request.GET.get('vlan', '').isdecimal():
        initial['vlan'] = request.GET['vlan']
    return record_editor(
        request, model=Subnet, pk=pk, token_of=subnet_token, destination=saved,
        make_form=lambda data, record: SubnetForm(data, instance=record, initial=initial, can_view_vlan=can_view_vlan),
        titles=('Add network', 'Edit network'))


@login_required
@permission_required((*VIEW, 'infra.add_subnet'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def subnet_create(request):
    return subnet_editor(request, None)


@login_required
@permission_required((*VIEW, 'infra.change_subnet'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def subnet_edit(request, pk):
    return subnet_editor(request, pk)


@login_required
@permission_required((*VIEW, 'infra.delete_subnet'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def subnet_delete(request, pk):
    subnet = get_object_or_404(Subnet, pk=pk)
    token, status, conflict = subnet_token(subnet), 200, ''
    if request.method == 'POST':
        if request.POST.get('state') != token:
            conflict, status = CHANGED, 409
        else:
            subnet.delete()
            messages.success(request, f'Network {subnet.cidr} removed.')
            return redirect('subnets')
    return render(request, 'infra/network_delete.html', {
        'title': f'Remove network {subnet.cidr}?', 'state': token, 'conflict': conflict, 'submit': 'Remove network',
        'warning': 'Only the network definition is removed. IP addresses stay recorded on their devices.',
    }, status=status)


def vlan_editor(request, pk):
    def saved(vlan):
        messages.success(request, f'{vlan} saved.')
        return redirect('subnets')

    return record_editor(request, model=Vlan, pk=pk, token_of=vlan_token, destination=saved,
                         make_form=lambda data, record: VlanForm(data, instance=record),
                         titles=('Add VLAN', 'Edit VLAN'))


@login_required
@permission_required((*VLAN_VIEW, 'infra.add_vlan'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def vlan_create(request):
    return vlan_editor(request, None)


@login_required
@permission_required((*VLAN_VIEW, 'infra.change_vlan'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def vlan_edit(request, pk):
    return vlan_editor(request, pk)


@login_required
@permission_required((*VLAN_VIEW, 'infra.delete_vlan'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def vlan_delete(request, pk):
    vlan = get_object_or_404(Vlan, pk=pk)
    status, conflict = 200, ''
    networks, ports = vlan.subnets.count(), vlan.ports.count()
    if request.method == 'POST':
        try:
            vlan.delete()
        except (ProtectedError, IntegrityError):
            conflict, status = 'This VLAN is in use, so it was not removed.', 409
        else:
            messages.success(request, f'VLAN {pk} removed.')
            return redirect('subnets')
    in_use = networks or ports
    return render(request, 'infra/network_delete.html', {
        'title': f'Remove {vlan}?', 'conflict': conflict, 'submit': '' if in_use else 'Remove VLAN',
        'warning': (f'Used by {networks} network{"" if networks == 1 else "s"} and {ports} '
                    f'port{"" if ports == 1 else "s"}. Move them to another VLAN first.') if in_use else '',
    }, status=status)
