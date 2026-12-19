"""Read the neighbour tables of other hosts over SSH, so that a scan also sees their segments.

The hosts are named by an administrator. The private key is a file the host of the application
provides; give it its own key and restrict it on each source with
    restrict,command="ip neigh show" ssh-ed25519 AAAA...
so that it can read the table and nothing else.
"""
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from ipaddress import ip_address
from pathlib import Path

from django.conf import settings

from .models import Device

# The source's shell may be a Unix one or Windows cmd.exe, so nothing here is specific to either.
COMMAND = 'ip neigh show || arp -an || arp -a'
MAX_SOURCES = 20
TIMEOUT = 15
# No leading dash, so that a value can never be read as an ssh option.
SOURCE = re.compile(r'([A-Za-z_][A-Za-z0-9_.-]{0,31})@([A-Za-z0-9][A-Za-z0-9._-]{0,252})(?::(\d{1,5}))?')
IPV4 = re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])')
MAC = re.compile(r'(?<![0-9a-fA-F:-])(?:[0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2}(?![0-9a-fA-F:-])')


def parse_sources(text):
    """[(user, host, port)] from "user@host[:port]" entries, or ValueError naming the wrong one."""
    sources = []
    for entry in re.split(r'[\s,]+', text.strip()):
        if not entry:
            continue
        match = SOURCE.fullmatch(entry)
        if not match or not 1 <= int(match[3] or 22) <= 65535:
            raise ValueError(f'"{entry[:80]}" is not user@host or user@host:port.')
        sources.append((match[1], match[2], int(match[3] or 22)))
    if len(sources) > MAX_SOURCES:
        raise ValueError(f'At most {MAX_SOURCES} hosts.')
    return sources


def key_file():
    return os.getenv('YOURINFRA_SSH_KEY', '')


def parse_table(output):
    """{ip: mac} from `ip neigh`, or `arp -a` on Linux, macOS, BSD and Windows."""
    found = {}
    for line in output.splitlines():
        ip, mac = IPV4.search(line), MAC.search(line)
        if not ip or not mac or 'FAILED' in line:
            continue
        octets = [part.zfill(2) for part in re.split('[:-]', mac[0].lower())]
        try:
            address = ip_address(ip[0])
        except ValueError:
            continue
        # Broadcast, multicast and empty entries are not hosts.
        if address.is_private and not int(octets[0], 16) & 1 and set(octets) != {'00'}:
            found[str(address)] = ':'.join(octets)
    return found


def known_hosts_file():
    configured = os.getenv('YOURINFRA_SSH_KNOWN_HOSTS')
    if configured:
        return configured
    # Beside the database: what was trusted must outlive a cleared cache.
    database = settings.DATABASES['default']
    folder = Path(database['NAME']).parent if database['ENGINE'].endswith('sqlite3') else Path(settings.CACHE_DIR)
    return str(folder / 'known_hosts')


def locate(source):
    """(address to connect to, name its host key is stored under) of a source.

    A source named by asset ID follows the device: its current address is taken from the inventory,
    and the key stays with the device when that address changes.
    """
    _, host, port = source
    device = Device.objects.prefetch_related('addresses').filter(asset_id__iexact=host).first()
    if device is None:
        return host, host if port == 22 else f'[{host}]:{port}'
    addresses = sorted((address for address in device.addresses.all() if address.ip),
                       key=lambda address: address.role != 'management')
    return (addresses[0].ip if addresses else ''), f'yourinfra-device-{device.pk}'


def forget_host_key(source):
    """Drop the stored key, so that the next connection trusts what the host then shows."""
    name = locate(source)[1]
    path = known_hosts_file()
    if not os.path.isfile(path):
        return False
    done = subprocess.run(['ssh-keygen', '-R', name, '-f', path], capture_output=True, text=True, timeout=TIMEOUT)
    return done.returncode == 0 and 'found' in done.stdout + done.stderr


def explain(stderr, status):
    if 'HOST IDENTIFICATION HAS CHANGED' in stderr or 'Host key verification failed' in stderr:
        shown = re.search(r'SHA256:[A-Za-z0-9+/]+', stderr)
        return ('its host key is not the stored one' + (f' (it now shows {shown[0]})' if shown else '')
                + '. If it was reinstalled or replaced, use "Forget host key" in Assistant settings; '
                  'if not, another machine may be answering')
    lines = stderr.strip().splitlines()
    return lines[-1][:120] if lines else f'ssh ended with status {status}'


def read_source(source, location=None):
    """({ip: mac}, '') or ({}, the reason this host could not be read)."""
    user, host, port = source
    address, name = location or locate(source)
    if not os.path.isfile(key_file()):
        return {}, f'no key file at {key_file()}'
    if not address:
        return {}, f'{host} has no IP address in the inventory'
    known_hosts = known_hosts_file()
    command = ['ssh', '-F', '/dev/null', '-i', key_file(), '-p', str(port),
               '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'ConnectTimeout=5',
               # A host is trusted when first met; a changed key is refused.
               '-o', 'StrictHostKeyChecking=accept-new', '-o', f'UserKnownHostsFile={known_hosts}',
               '-o', f'HostKeyAlias={name}', '-o', 'CheckHostIP=no', f'{user}@{address}', COMMAND]
    try:
        Path(known_hosts).parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(command, capture_output=True, text=True, errors='replace', timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return {}, 'did not answer in time'
    except OSError:
        return {}, 'ssh could not be run'
    if done.returncode:
        return {}, explain(done.stderr, done.returncode)
    return parse_table(done.stdout[:500_000]), ''


def collect(sources):
    """({ip: (mac, host that knows it)}, [errors]) from all the sources."""
    if not sources:
        return {}, []
    if not key_file():
        return {}, ['No SSH key: set YOURINFRA_SSH_KEY to read the ARP sources.']
    table, errors = {}, []
    locations = [locate(source) for source in sources]  # the database is not read from the worker threads
    with ThreadPoolExecutor(len(sources)) as pool:
        for (_, host, _), (found, problem) in zip(sources, pool.map(read_source, sources, locations), strict=True):
            if problem:
                errors.append(f'{host}: {problem}')
            for ip, mac in found.items():
                table.setdefault(ip, (mac, host))
    return table, errors
