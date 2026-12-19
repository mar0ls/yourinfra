import hashlib
import json
import re
from ipaddress import ip_address, ip_network

from django import forms
from django.core.exceptions import NON_FIELD_ERRORS, PermissionDenied
from django.db.models import Q
from django.forms.models import BaseInlineFormSet, inlineformset_factory

from .models import Address, Device, NetworkLink, NetworkPort, Rack, Service, Subnet, Vlan

PLACEMENT_FIELDS = ('rack', 'start_u', 'height_u', 'face')
# Phone keyboards capitalise and "correct" identifiers otherwise.
LITERAL = {'autocapitalize': 'off', 'autocorrect': 'off', 'spellcheck': 'false'}
MAX_RACK_UNITS = 100  # keeps the elevation page usable
DEVICE_FIELDS = ('asset_id', 'name', 'vendor', 'model', 'serial', 'service_tag',
                 *PLACEMENT_FIELDS, 'location', 'management_url', 'warranty_until', 'notes')


def edit_token(device):
    """Fingerprint of everything the edit form can overwrite.

    The device revision alone is not enough: DHCP sync, the API and the admin
    change addresses without touching the device row.
    """
    addresses = list(Address.objects.filter(device=device).order_by('pk').values_list('pk', 'ip', 'mac', 'role'))
    return hashlib.sha256(json.dumps([device.revision, addresses]).encode()).hexdigest()


def rack_token(rack):
    """Fingerprint of everything the rack form can overwrite."""
    return hashlib.sha256(json.dumps([rack.name, rack.location, rack.units]).encode()).hexdigest()


class RackForm(forms.ModelForm):
    units = forms.IntegerField(label='Height (U)', min_value=1, max_value=MAX_RACK_UNITS, initial=42)

    class Meta:
        model = Rack
        fields = ('name', 'location', 'units')
        labels = {'name': 'Rack name', 'location': 'Location'}
        help_texts = {'location': 'Room, building or site.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, label_suffix='', **kwargs)

    def clean_units(self):
        units = self.cleaned_data['units']
        if self.instance.pk:
            tops = [(device.start_u + device.height_u - 1, device)
                    for device in self.instance.device_set.filter(start_u__isnull=False)]
            if tops:
                top, device = max(tops, key=lambda item: item[0])
                if units < top:
                    raise forms.ValidationError(f'{device} reaches U{top}. Move it first or keep at least {top}U.')
        return units


class DeviceForm(forms.ModelForm):
    class Meta:
        model = Device
        fields = DEVICE_FIELDS
        labels = {'model': 'Model', 'serial': 'Serial number', 'service_tag': 'Service Tag', 'rack': 'Rack',
                  'start_u': 'Lowest U', 'height_u': 'Height (U)', 'face': 'Rack face', 'notes': 'Notes'}
        widgets = {'warranty_until': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
                   'notes': forms.Textarea(attrs={'rows': 4})}

    def __init__(self, *args, can_place, **kwargs):
        super().__init__(*args, label_suffix='', **kwargs)
        if can_place:
            self.fields['rack'].empty_label = 'Not in a rack'
        else:
            # Choosing a rack lists every rack, so it needs permission to view them.
            for name in PLACEMENT_FIELDS:
                del self.fields[name]
        for name in ('asset_id', 'serial', 'service_tag', 'management_url'):
            self.fields[name].widget.attrs.update(LITERAL)
        for name in ('asset_id', 'serial', 'service_tag'):
            self.fields[name].widget.attrs['data-scan'] = ''

    def clean(self):
        data = super().clean()
        if data.get('rack') and data.get('location'):
            data['location'] = ''  # it describes where the device is when it is not in a rack
        return data

    def _update_errors(self, errors):
        # Model validation may blame a field this form does not show; keep the message visible.
        error_dict = getattr(errors, 'error_dict', {})
        for name in [name for name in error_dict if name != NON_FIELD_ERRORS and name not in self.fields]:
            error_dict.setdefault(NON_FIELD_ERRORS, []).extend(error_dict.pop(name))
        super()._update_errors(errors)


PORT_RANGE = re.compile(r'(.*)\[(\d+)-(\d+)\](.*)')
MAX_PORT_RANGE = 96


def expand_port_names(name):
    """ether[1-24] gives ether1 to ether24; a name without brackets is returned as it is."""
    match = PORT_RANGE.fullmatch(name)
    if not match:
        return [name]
    prefix, first, last, suffix = match.group(1), int(match.group(2)), int(match.group(3)), match.group(4)
    if first > last or last - first + 1 > MAX_PORT_RANGE:
        raise forms.ValidationError(f'A range runs from a lower to a higher number, at most {MAX_PORT_RANGE} ports.')
    width = len(match.group(2)) if match.group(2).startswith('0') else 0
    return [f'{prefix}{number:0{width}d}{suffix}' for number in range(first, last + 1)]


def port_link(port):
    """The link a port takes part in, from either side, or None."""
    return NetworkLink.objects.select_related('port_a__device', 'port_b__device').filter(
        Q(port_a=port) | Q(port_b=port)).first()


def port_peer(port):
    link = port_link(port)
    if link is None:
        return None
    return link.port_b if link.port_a_id == port.pk else link.port_a


def port_token(port):
    """Fingerprint of everything the port form can overwrite."""
    peer = port_peer(port)
    return hashlib.sha256(json.dumps([port.name, port.vlan_id, peer.pk if peer else None]).encode()).hexdigest()


class PortForm(forms.Form):
    """A port together with the cable plugged into it."""
    name = forms.CharField(label='Port name', max_length=80, help_text='As labelled on the device, e.g. eno1 or Gi0/1.')
    RANGE_HELP = ' To add several, put a range in brackets: ether[1-24] or Gi0/[1-48].'
    vlan = forms.ModelChoiceField(Vlan.objects.all(), label='Access VLAN', required=False, empty_label='None')
    peer_device = forms.ModelChoiceField(Device.objects.none(), label='Connected to device', required=False,
                                         empty_label='Not connected')
    peer_port = forms.CharField(label='Port on that device', max_length=80, required=False,
                                help_text='An existing port is reused; a new name creates the port.')

    def __init__(self, *args, port, rights, **kwargs):
        peer = port_peer(port) if port.pk else None
        kwargs['initial'] = {'name': port.name, 'vlan': port.vlan_id,
                             'peer_device': peer.device_id if peer else None, 'peer_port': peer.name if peer else ''}
        super().__init__(*args, label_suffix='', **kwargs)
        self.port, self.peer = port, peer
        self.fields['peer_device'].queryset = Device.objects.all()  # a loop between two own ports is valid
        if port.pk and not rights['change_port']:
            self.fields['name'].disabled = self.fields['vlan'].disabled = True
        if not rights['view_vlan']:
            del self.fields['vlan']  # choosing a VLAN lists them all
        # Replacing a cable removes one link and adds another.
        can_edit_link = rights['add_link'] if peer is None else rights['delete_link']
        if not can_edit_link:
            self.fields['peer_device'].disabled = self.fields['peer_port'].disabled = True
        self.rights = rights
        self.created_peer = None
        self.names = []
        for name in ('name', 'peer_port'):
            self.fields[name].widget.attrs.update(LITERAL)
        if not port.pk:
            self.fields['name'].help_text += self.RANGE_HELP
        self.fields['peer_port'].widget.attrs['list'] = 'peer-port-names'

    def clean_name(self):
        name = self.cleaned_data['name']
        self.names = expand_port_names(name) if not self.port.pk else [name]
        if any(len(each) > 80 for each in self.names):
            raise forms.ValidationError('A port name can have at most 80 characters.')
        taken = [each for each in self.names if NetworkPort.objects.filter(
            device_id=self.port.device_id, name__iexact=each).exclude(pk=self.port.pk).exists()]
        if len(taken) == 1 and len(self.names) == 1:
            raise forms.ValidationError('This device already has a port with that name.')
        if taken:
            raise forms.ValidationError(f'This device already has {", ".join(taken[:5])}.')
        return name

    def clean(self):
        data = super().clean()
        device, name = data.get('peer_device'), data.get('peer_port', '')
        self.peer_target = None
        if bool(device) != bool(name):
            self.add_error('peer_port' if device else 'peer_device',
                           'Give both the device and its port, or leave both empty to disconnect.')
            return data
        if device and len(self.names) > 1:
            self.add_error('peer_device', 'A cable is recorded for one port at a time. Add the ports first.')
            return data
        if not device:
            return data
        own_names = {value.casefold() for value in (self.port.name, data.get('name', '')) if value}
        if device.pk == self.port.device_id and name.casefold() in own_names:
            self.add_error('peer_port', 'A port cannot be connected to itself.')
            return data
        existing = NetworkPort.objects.filter(device=device, name__iexact=name).first()
        if existing:
            other = port_peer(existing)
            if other and other.pk != self.port.pk:
                self.add_error('peer_port', f'That port is already connected to {other.device} port {other.name}.')
        elif not self.rights['add_port']:
            self.add_error('peer_port', 'No such port, and you do not have permission to create one.')
        self.peer_target = (device, existing, name)
        if self.peer is not None and not self.rights['add_link'] and (not existing or existing.pk != self.peer.pk):
            self.add_error('peer_device', 'You do not have permission to add a link.')
        return data

    def save(self):
        """Write the port and its cable. Call inside a transaction."""
        port = self.port
        port.name = self.names[0] if len(self.names) > 1 else self.cleaned_data['name']
        if 'vlan' in self.fields:
            port.vlan = self.cleaned_data['vlan']
        port.full_clean()
        port.save()
        for name in self.names[1:]:
            NetworkPort.objects.create(device_id=port.device_id, name=name, vlan=port.vlan)
        target = None
        if self.peer_target:
            device, existing, name = self.peer_target
            target = existing
            if target is None:
                target = self.created_peer = NetworkPort.objects.create(device=device, name=name)
        current = port_link(port)
        current_peer = port_peer(port)
        if (current_peer.pk if current_peer else None) != (target.pk if target else None):
            if current:
                current.delete()
            if target:
                NetworkLink.objects.create(port_a=port, port_b=target)
        return port


class ServiceForm(forms.ModelForm):
    uptime_id = forms.IntegerField(label='Monitor ID', min_value=0, max_value=2 ** 63 - 1,
                                   help_text='The ID of the monitor in uptime-mini (or your compatible server).')
    interval = forms.IntegerField(label='Check interval (seconds)', min_value=1, max_value=86400, initial=30,
                                  help_text='Data older than a few intervals is shown as stale.')

    class Meta:
        model = Service
        fields = ('name', 'uptime_id', 'interval')
        labels = {'name': 'Service name'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, label_suffix='', **kwargs)
        if self.instance.pk:
            # Stored measurements belong to this monitor; link a new service instead.
            self.fields['uptime_id'].disabled = True


def service_token(service):
    return hashlib.sha256(json.dumps([service.name, service.uptime_id, service.interval]).encode()).hexdigest()


def subnet_token(subnet):
    return hashlib.sha256(json.dumps([subnet.cidr, subnet.name, subnet.vlan_id, subnet.reservations,
                                      subnet.scan_policy, subnet.scan_exclude, subnet.scan_gently]).encode()).hexdigest()


class SubnetForm(forms.ModelForm):
    class Meta:
        model = Subnet
        fields = ('cidr', 'name', 'vlan', 'reservations', 'scan_policy', 'scan_exclude', 'scan_gently')
        labels = {'cidr': 'Network (CIDR)', 'name': 'Name', 'vlan': 'VLAN'}
        widgets = {'reservations': forms.Textarea(attrs={'rows': 4}), 'scan_exclude': forms.Textarea(attrs={'rows': 3})}
        help_texts = {
            'cidr': 'Network address and prefix length, e.g. 192.0.2.0/24 or 2001:db8::/64.',
            'reservations': 'One address or inclusive range per line, e.g. 192.0.2.1 or 192.0.2.20 - 192.0.2.99. '
                            'Suggestions skip these addresses in this network.',
            'scan_policy': 'What the assistant may do here when a person asks for a scan. Services are named with Nerva.',
            'scan_exclude': 'Addresses and ranges, one per line, that receive nothing from the scan.',
            'scan_gently': 'Fewer connections at a time, for fragile devices or strict firewalls.',
        }

    def __init__(self, *args, can_view_vlan, **kwargs):
        super().__init__(*args, label_suffix='', **kwargs)
        self.fields['scan_policy'].required = False
        if can_view_vlan:
            self.fields['vlan'].empty_label = 'None'
        else:
            del self.fields['vlan']  # choosing a VLAN lists them all

    def clean_scan_policy(self):
        return self.cleaned_data['scan_policy'] or self.instance.scan_policy

    def clean_cidr(self):
        value = self.cleaned_data['cidr'].strip()
        if '/' not in value:
            raise forms.ValidationError('Include the prefix length, e.g. /24.')
        try:
            network = ip_network(value, strict=False)
        except ValueError as exc:
            raise forms.ValidationError('This is not a valid network.') from exc
        if ip_address(value.split('/')[0]) != network.network_address:
            raise forms.ValidationError(f'That is an address inside a network. Did you mean {network}?')
        return str(network)


def vlan_token(vlan):
    return hashlib.sha256(json.dumps([vlan.pk, vlan.name]).encode()).hexdigest()


class VlanForm(forms.ModelForm):
    id = forms.IntegerField(label='VLAN number', min_value=1, max_value=4094)

    class Meta:
        model = Vlan
        fields = ('id', 'name')
        labels = {'name': 'Name'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, label_suffix='', **kwargs)
        self.existing = not self.instance._state.adding
        if self.existing:
            self.fields['id'].disabled = True  # networks and ports refer to the number

    def clean_id(self):
        number = self.cleaned_data['id']
        # The number is the primary key: saving a taken one would overwrite that VLAN.
        if not self.existing and Vlan.objects.filter(pk=number).exists():
            raise forms.ValidationError(f'VLAN {number} already exists.')
        return number

    def save(self):
        vlan = super().save(commit=False)
        vlan.save(force_insert=not self.existing)
        return vlan


class BaseAddressFormSet(BaseInlineFormSet):
    def __init__(self, *args, can_add, can_change, **kwargs):
        self.can_add, self.can_change = can_add, can_change
        super().__init__(*args, form_kwargs={'label_suffix': ''}, **kwargs)
        self.extra = 1 if can_add else 0

    def add_fields(self, form, index):
        super().add_fields(form, index)
        for name in ('ip', 'mac'):
            form.fields[name].widget.attrs.update(LITERAL)
        form.fields['mac'].widget.attrs['data-scan'] = ''
        if index is not None and index < self.initial_form_count() and not self.can_change:
            for name in ('ip', 'mac', 'role'):
                form.fields[name].disabled = True

    def clean(self):
        if not self.can_add and any(form.has_changed() for form in self.extra_forms):
            raise PermissionDenied
        super().clean()


AddressFormSet = inlineformset_factory(
    Device, Address, formset=BaseAddressFormSet, fields=('ip', 'mac', 'role'), extra=1, can_delete=True,
    labels={'ip': 'IP address', 'mac': 'MAC address', 'role': 'Role'},
)
