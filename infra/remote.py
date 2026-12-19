"""Opening remote sessions to devices: links for local programs, mRemoteNG and Apache Guacamole.

No login or password of a device is stored here. The local program or Guacamole asks for them.
"""
import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import time
from urllib.parse import urlencode

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.contrib.auth.decorators import login_required, permission_required
from django.http import Http404, HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from . import audit
from .models import Address, Device
from .throttle import client_address

log = logging.getLogger('infra.auth')
PROTOCOLS = {'ssh': ('SSH', '22'), 'rdp': ('RDP', '3389'), 'vnc': ('VNC', '5900')}
TOKEN_SECONDS = 60
# Windows signs its own RDP certificate: trust it when first met, as for an SSH host key.
EXTRA_PARAMETERS = {'rdp': {'cert-tofu': 'true'}}
MREMOTENG_FIELDS = ('Name', 'Id', 'Parent', 'NodeType', 'Description', 'Hostname', 'Protocol', 'Port')


def guacamole():
    """(address, key) of the gateway, or None when it is not set up."""
    url, key = os.getenv('YOURINFRA_GUACAMOLE_URL', '').rstrip('/'), os.getenv('YOURINFRA_GUACAMOLE_KEY', '')
    if url.startswith(('http://', 'https://')) and re.fullmatch(r'[0-9a-fA-F]{32}', key):
        return url, bytes.fromhex(key)
    return None


def guacamole_data(key, username, name, protocol, host):
    """The `data` parameter of Guacamole's encrypted JSON authentication: one connection, valid briefly."""
    document = json.dumps({
        'username': username, 'expires': int((time.time() + TOKEN_SECONDS) * 1000),
        'connections': {name: {'protocol': protocol,
                               'parameters': {'hostname': host, 'port': PROTOCOLS[protocol][1],
                                              **EXTRA_PARAMETERS.get(protocol, {})}}},
    }).encode()
    signed = hmac.new(key, document, hashlib.sha256).digest() + document
    padder = padding.PKCS7(128).padder()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).encryptor()  # the format fixes a zero IV
    return base64.b64encode(encryptor.update(padder.update(signed) + padder.finalize()) + encryptor.finalize()).decode()


def mremoteng_csv(devices):
    """A connection list for File > Import in mRemoteNG. Its reader has no quoting."""
    def plain(value):
        return re.sub(r'[;\r\n"]+', ' ', value).strip()

    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer, delimiter=';', lineterminator='\r\n', quoting=csv.QUOTE_NONE)
    writer.writerow(MREMOTENG_FIELDS)
    for device in devices:
        address = main_address(device.addresses.all())
        if address:
            writer.writerow([plain(device.name), f'yourinfra-{device.pk}', '', 'Connection', plain(device.asset_id),
                             address.ip, 'SSH2', '22'])
    return buffer.getvalue()


@never_cache
@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_safe
def rdp_file(request, pk, address_pk):
    """A .rdp file: Windows and Microsoft's macOS client open it, while few systems handle rdp:// links."""
    device = get_object_or_404(Device, pk=pk)
    address = get_object_or_404(Address, pk=address_pk, device=device, ip__isnull=False)
    lines = [f'full address:s:{address.ip}', 'prompt for credentials:i:1']
    user = request.GET.get('user', '')
    # One line of the file per value: a name with a line break could add settings of its own.
    if re.fullmatch(r'[\w.@\\-]{1,64}', user):
        lines.append(f'username:s:{user}')
    response = HttpResponse(''.join(f'{line}\r\n' for line in lines), content_type='application/x-rdp')
    name = re.sub(r'[^A-Za-z0-9._-]+', '-', device.asset_id).strip('-.') or 'device'
    response['Content-Disposition'] = f'attachment; filename="{name}.rdp"'
    return response


def main_address(addresses):
    """The address to connect to: the management one, or else the first with an IP."""
    with_ip = [address for address in addresses if address.ip]
    return next((address for address in with_ip if address.role == 'management'), with_ip[0] if with_ip else None)


@never_cache
@login_required
@permission_required(('infra.view_device', 'infra.connect_device'), raise_exception=True)
@require_safe
def connect(request, pk, address_pk, protocol):
    gateway = guacamole()
    if gateway is None or protocol not in PROTOCOLS:
        raise Http404
    # A link on another site must not start a session in this browser.
    if request.headers.get('Sec-Fetch-Site') == 'cross-site':
        return HttpResponseForbidden('Open the session from the device page.')
    device = get_object_or_404(Device, pk=pk)
    address = get_object_or_404(Address, pk=address_pk, device=device, ip__isnull=False)
    url, key = gateway
    data = guacamole_data(key, request.user.get_username(), f'{device.asset_id} {PROTOCOLS[protocol][0]}',
                          protocol, address.ip)
    log.info('remote session protocol=%s device=%s ip=%s user=%r address=%s', protocol, device.asset_id,
             address.ip, request.user.get_username(), client_address(request))
    if request.method == 'HEAD':
        return HttpResponse()
    audit.record('opened', device, f'{PROTOCOLS[protocol][0]} to {address.ip}')
    return HttpResponseRedirect(f'{url}/?{urlencode({"data": data})}')
