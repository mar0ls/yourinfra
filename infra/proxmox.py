import os
import re
from urllib.parse import urlsplit

from .transport import request_json

MAC_IN_NET_RE = re.compile(r'=([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})')


def proxmox_config():
    base = os.getenv('YOURINFRA_PROXMOX_URL', '').rstrip('/')
    token = os.getenv('YOURINFRA_PROXMOX_TOKEN', '')
    fingerprint = os.getenv('YOURINFRA_PROXMOX_FINGERPRINT', '')
    if not base and not token:
        return None
    parts = urlsplit(base)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment):
        raise ValueError('YOURINFRA_PROXMOX_URL must be a valid https://host:port address.')
    if not token or '!' not in token or '=' not in token:
        raise ValueError("YOURINFRA_PROXMOX_TOKEN must look like 'user@realm!tokenid=secret'.")
    if not fingerprint:
        raise ValueError('Set YOURINFRA_PROXMOX_FINGERPRINT (SHA-256 fingerprint of the Proxmox host certificate).')
    return base, token, fingerprint


def _get_list(base, token, fingerprint, path):
    result = _get(base, token, fingerprint, path)
    if not isinstance(result, list):
        raise ValueError(f'Invalid Proxmox response for {path} (expected a list).')
    return result


def _get_dict(base, token, fingerprint, path):
    result = _get(base, token, fingerprint, path)
    if not isinstance(result, dict):
        raise ValueError(f'Invalid Proxmox response for {path} (expected an object).')
    return result


def _get(base, token, fingerprint, path):
    headers = {'Authorization': f'PVEAPIToken={token}'}
    result = request_json(f'{base}/api2/json{path}', headers=headers, fingerprint=fingerprint, timeout=10)
    if not isinstance(result, dict) or 'data' not in result:
        raise ValueError(f'Invalid Proxmox response for {path}.')
    return result['data']


def extract_macs(config):
    macs = []
    for key, value in config.items():
        if re.fullmatch(r'net\d+', key) and isinstance(value, str):
            match = MAC_IN_NET_RE.search(value)
            if match:
                macs.append(match.group(1).lower())
    return macs


def fetch_guests():
    """Return every QEMU VM and LXC container known to the configured Proxmox cluster.

    Raises ValueError if YOURINFRA_PROXMOX_* is unset or malformed, matching the
    fetch_snapshot()/sync_uptime convention elsewhere in this app.
    """
    config = proxmox_config()
    if config is None:
        raise ValueError('Set YOURINFRA_PROXMOX_URL and YOURINFRA_PROXMOX_TOKEN.')
    base, token, fingerprint = config
    guests = []
    for node in _get_list(base, token, fingerprint, '/nodes'):
        node_name = node['node']
        for kind in ('qemu', 'lxc'):
            for guest in _get_list(base, token, fingerprint, f'/nodes/{node_name}/{kind}'):
                vm_config = _get_dict(base, token, fingerprint, f'/nodes/{node_name}/{kind}/{guest["vmid"]}/config')
                guests.append({
                    'node': node_name, 'kind': kind, 'vmid': guest['vmid'],
                    'name': guest.get('name') or f'{kind}-{guest["vmid"]}',
                    'status': guest.get('status', ''), 'macs': extract_macs(vm_config),
                })
    return guests
