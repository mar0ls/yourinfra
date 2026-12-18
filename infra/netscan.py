"""Find the hosts of a private network with TCP connections, when a person asks for it.

A host counts as found when it accepts or refuses a connection, or when this host's ARP table has it.
The ARP table holds the LAN only if the application runs on the LAN itself (host networking), so from
a bridged container (and any container on macOS) there are no MAC addresses and hosts that drop
every connection are missed.
"""
import re
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from ipaddress import ip_network

PORTS = (22, 53, 80, 443, 445, 3389, 8006, 9100)
TIMEOUT = 0.7
SMALLEST_PREFIX = 24
WORKERS = 128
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


def scan(network):
    """[{ip, mac, name, ports}] of the hosts that answered, in address order."""
    hosts = [str(host) for host in network.hosts()]
    targets = [(host, port) for host in hosts for port in PORTS]
    answered = {}
    with ThreadPoolExecutor(WORKERS) as pool:
        for (host, port), state in zip(targets, pool.map(probe, targets)):
            if state is not None:
                answered.setdefault(host, [])
                if state:
                    answered[host].append(port)
    neighbours = arp_table()
    found = [host for host in hosts if host in answered or host in neighbours]
    # A proxy or a firewall that answers for every address makes the result worthless.
    if len(hosts) > 20 and len(found) > 0.95 * len(hosts) and not neighbours:
        raise ValueError('Something on the way answers for every address, so hosts cannot be told apart.')
    names = host_names(found)
    return [{'ip': host, 'mac': neighbours.get(host, ''), 'name': names.get(host, ''),
             'ports': answered.get(host, [])} for host in found]
