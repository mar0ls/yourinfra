"""Find the hosts of a private network with TCP connections, when a person asks for it.

A host counts as found when it accepts or refuses a connection, or when this host's ARP table has it.
The ARP table holds the LAN only if the application runs on the LAN itself (host networking), so from
a bridged container (and any container on macOS) there are no MAC addresses and hosts that drop
every connection are missed.
"""
import json
import re
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from ipaddress import ip_address, ip_network

from . import probes

PORTS = (22, 53, 80, 443, 445, 3389, 8006, 9100)
TIMEOUT = 0.7
SMALLEST_PREFIX = 24
WORKERS = 128
GENTLE_WORKERS = 32
NERVA_AT_ONCE = 12
PORT_TIME_LIMIT = 12
# The ports whose services are read. 9100 is left alone: a raw printer port prints what it receives.
SERVICE_PORTS = (21, 22, 23, 25, 53, 80, 110, 139, 143, 389, 443, 445, 515, 548, 554, 631, 636, 993, 995, 1433,
                 1521, 1883, 2049, 2375, 3000, 3128, 3306, 3389, 5000, 5001, 5432, 5900, 5985, 6379, 6443, 8000,
                 8006, 8080, 8081, 8086, 8443, 8888, 9000, 9090, 9200, 10000, 27017, 32400)
NAME_TIME_LIMIT = 5
ARP_TABLE = '/proc/net/arp'
ARP_LINE = re.compile(r'\(([\d.]+)\) at ((?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}) ')


def private_network(cidr):
    """The network, or ValueError with the reason it is not scanned."""
    network = ip_network(cidr)
    if network.version != 4 or not network.is_private or network.is_loopback or network.is_link_local:
        raise ValueError('Only private IPv4 networks are scanned.')
    if network.prefixlen < SMALLEST_PREFIX:
        raise ValueError(f'Only networks of /{SMALLEST_PREFIX} or smaller are scanned.')
    return network


def probe(target):
    """True when the port is open, False when the host refused, None when nothing answered."""
    try:
        with socket.create_connection(target, timeout=TIMEOUT):
            return True
    except ConnectionRefusedError:
        return False
    except OSError:
        return None


def arp_table():
    """{ip: mac} of the neighbours this host knows, from /proc on Linux and from `arp -an` on macOS and BSD."""
    try:
        with open(ARP_TABLE, encoding='ascii') as handle:
            rows = [line.split() for line in handle.readlines()[1:]]
    except OSError:
        return arp_command()
    return {row[0]: row[3].lower() for row in rows
            if len(row) > 3 and int(row[2], 16) & 2 and row[3] != '00:00:00:00:00:00'}


def arp_command():
    try:
        output = subprocess.run(['arp', '-an'], capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    found = {}
    for address, mac in ARP_LINE.findall(output):
        octets = [part.zfill(2) for part in mac.lower().split(':')]  # macOS drops leading zeros
        if not int(octets[0], 16) & 1:  # broadcast and multicast entries are not hosts
            found[address] = ':'.join(octets)
    return found


def host_names(addresses):
    """Reverse DNS names of the addresses that answer in time."""
    pool = ThreadPoolExecutor(32)
    lookups = {pool.submit(socket.gethostbyaddr, address): address for address in addresses}
    names = {}
    try:
        for done in as_completed(lookups, timeout=NAME_TIME_LIMIT):
            if not done.exception():
                names[lookups[done]] = done.result()[0]
    except TimeoutError:
        pass
    pool.shutdown(wait=False, cancel_futures=True)
    return names


def plain(text):
    """A service banner is written by the scanned host: keep only what a product name needs."""
    return ' '.join(re.sub(r'[^A-Za-z0-9 ._()+/-]+', '', text or '').split())[:60]


def described(answer):
    """'ssh OpenSSH_for_Windows_9.5' from one answer of nerva. Its guessed CPEs are left out: they are often wrong."""
    details = answer.get('metadata') or {}
    headers = details.get('response_headers') or {}
    protocol = plain(answer.get('protocol'))
    banner = str(details.get('banner') or '').partition('\n')[0].strip()
    if banner.startswith('SSH-'):
        name = banner.split('-', 2)[-1]
    else:
        name = (answer.get('version') or ''.join(headers.get('Server') or []) or details.get('title')
                or next((item for item in details.get('technologies') or [] if item != 'HSTS'), '')
                or details.get('netbios_computer_name') or '')
    # The version a Windows or Samba server reports over SMB is the same made-up number.
    if protocol == 'smb':
        name = details.get('netbios_computer_name') or ''
    return ' '.join(filter(None, (protocol, plain(str(name)))))


def fingerprint(program, target, gently, deadline):
    """The description of one open port, or None when nerva did not identify it in time.

    One process for each port: some ports hang it, and with a list of targets it prints nothing until the end.
    """
    seconds = min(PORT_TIME_LIMIT, deadline - time.monotonic())
    if seconds < 1:
        return None
    host, port = target
    command = [program, '--json', '-w', '2000', *(['-H', '1', '-R', '5'] if gently else []), '-t', f'{host}:{port}']
    try:
        output = subprocess.run(command, capture_output=True, timeout=seconds).stdout
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or b''
    except OSError:
        return None
    for line in output.decode('utf-8', 'replace').splitlines():
        try:
            return described(json.loads(line))
        except (ValueError, TypeError, AttributeError):
            continue  # a log message, or a line cut off by the time limit
    return None


def services(addresses, gently=False, seconds=60):
    """({ip: ['22/tcp ssh OpenSSH_9.2', ...]}, what could not be read or ''), without root.

    Nerva names the ports and our own probes look at those it could not. Every open port is listed.
    """
    targets = [(str(ip_address(address)), port) for address in addresses for port in SERVICE_PORTS]
    with ThreadPoolExecutor(GENTLE_WORKERS if gently else WORKERS) as pool:
        opened = [target for target, state in zip(targets, pool.map(probe, targets), strict=True) if state]
    program = shutil.which('nerva')
    named = {}
    if program and opened:
        deadline = time.monotonic() + seconds
        with ThreadPoolExecutor(1 if gently else NERVA_AT_ONCE) as pool:
            answers = pool.map(lambda target: fingerprint(program, target, gently, deadline), opened)
            named = {target: text for target, text in zip(opened, answers, strict=True) if text is not None}
    # Nerva's answer is thin when it is only the protocol, or the status line of a page that wants a login.
    thin = [target for target in opened if named.get(target, '').partition(' ')[2] in ('', 'Unauthorized')]
    with ThreadPoolExecutor(1 if gently else NERVA_AT_ONCE) as pool:
        for target, text in zip(thin, pool.map(lambda target: probes.identify(*target), thin), strict=True):
            words = plain(text.removesuffix('?'))
            # A guess from the port number never replaces a protocol that was seen.
            if words and not (text.endswith('?') and named.get(target)):
                named[target] = words + ('?' if text.endswith('?') else '')
    found = {}
    for host, port in opened:
        found.setdefault(host, []).append(' '.join(filter(None, (f'{port}/tcp', named.get((host, port), '')))))
    unnamed = sum(named.get(target, '?').endswith('?') for target in opened)
    if not opened or not unnamed:
        return found, ''
    if not program:
        return found, 'nerva is not installed, so most services are not named'
    return found, f'{unnamed} of {len(opened)} open port(s) not identified'


def scan(network, remote=dict, excluded=(), gently=False):
    """[{ip, mac, name, ports, seen_by}] of the hosts that were found, in address order.

    `remote()` gives {ip: (mac, host)}, the neighbour tables of other hosts. It is called after the
    probes: they make a router on the way to the network look up every address that is in use.
    """
    hosts = [str(host) for host in network.hosts()
             if not any(first <= int(host) <= last for first, last in excluded)]
    targets = [(host, port) for host in hosts for port in PORTS]
    answered = {}
    with ThreadPoolExecutor(GENTLE_WORKERS if gently else WORKERS) as pool:
        for (host, port), state in zip(targets, pool.map(probe, targets), strict=True):
            if state is not None:
                answered.setdefault(host, [])
                if state:
                    answered[host].append(port)
    local = arp_table()
    wanted = set(hosts)
    others = {ip: entry for ip, entry in remote().items() if ip in wanted}
    neighbours = {**{ip: mac for ip, (mac, _) in others.items()}, **local}
    found = [host for host in hosts if host in answered or host in neighbours]
    # A proxy or a firewall that answers for every address makes the result worthless.
    if len(hosts) > 20 and len(found) > 0.95 * len(hosts) and not neighbours:
        raise ValueError('Something on the way answers for every address, so hosts cannot be told apart.')
    names = host_names(found)
    return [{'ip': host, 'mac': neighbours.get(host, ''), 'name': names.get(host, ''),
             'ports': answered.get(host, []), 'seen_by': others.get(host, ('', ''))[1]} for host in found]
