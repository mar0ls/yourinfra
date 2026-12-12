import re
from collections import defaultdict
from time import time

from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Q

from .models import Address, Change
from .topology import match_device_by_identifier

MAC_RE = re.compile(r'([0-9a-f]{2}:){5}[0-9a-f]{2}')


def apply_plan(plan, *, actor=None):
    for item in plan:
        if item['status'] == 'update':
            address = item['address']
            before = f'{address.role}: {address.mac} {address.ip}'
            address.ip = item['ip']
            address.save(update_fields=['ip'])
            after = f'{address.role}: {address.mac} {address.ip}'
            Change.objects.create(device=address.device, actor=actor, before=f'DHCP — {before}', after=after)
        elif item['status'] == 'create':
            Address.objects.create(device=item['device'], ip=item['ip'], mac=item['mac'], role='dhcp')


def parse_leases(raw, *, max_rows=None):
    leases = []
    for index, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) < 3:
            raise ValueError(f'Row {index}: expected at least <expiry> <mac> <ip>.')
        expiry = fields[0]
        if not re.fullmatch(r'[0-9]{1,19}', expiry):
            raise ValueError(f'Row {index}: expected a Unix expiry timestamp or 0 for an infinite lease.')
        mac = fields[1].lower()
        hostname = fields[3] if len(fields) > 3 and fields[3] != '*' else ''
        if not MAC_RE.fullmatch(mac):
            raise ValueError(f'Row {index}: invalid MAC address {fields[1]!r}.')
        try:
            address = Address(ip=fields[2])
            address.clean_fields(exclude=['device'])
        except ValidationError as exc:
            raise ValueError(f'Row {index}: invalid IP address {fields[2]!r}.') from exc
        if max_rows is not None and len(leases) == max_rows:
            raise ValueError(f'The file contains more than {max_rows} leases.')
        leases.append({'mac': mac, 'ip': address.ip, 'hostname': hostname, 'expiry': int(expiry)})
    return leases


def build_plan(leases, trust_hostnames=False, *, lock=False):
    # PostgreSQL row locks cannot protect an IP that has no row yet. Block
    # address writes until the plan is applied, while allowing ordinary reads.
    # SQLite already starts write transactions in IMMEDIATE mode.
    if lock and connection.vendor == 'postgresql':
        table = connection.ops.quote_name(Address._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(f'LOCK TABLE {table} IN EXCLUSIVE MODE')
    now = time()
    ips_by_mac = defaultdict(set)
    macs_by_ip = defaultdict(set)
    hostnames_by_pair = defaultdict(set)
    for lease in leases:
        if not lease['expiry'] or lease['expiry'] > now:
            mac, ip = lease['mac'], lease['ip']
            ips_by_mac[mac].add(ip)
            macs_by_ip[ip].add(mac)
            hostnames_by_pair[mac, ip].add(lease['hostname'])

    by_mac, by_ip = recorded_addresses(list(ips_by_mac), list(macs_by_ip))
    plan = []
    seen = set()
    hostname_matches = {}
    for lease in leases:
        mac, ip = lease['mac'], lease['ip']
        pair = (mac, ip)
        if lease['expiry'] and lease['expiry'] <= now:
            item = {**lease, 'status': 'expired'}
        elif len(ips_by_mac[mac]) > 1 or len(macs_by_ip[ip]) > 1:
            item = {**lease, 'status': 'conflict', 'reason': 'active leases disagree on the MAC or IP'}
        elif len(hostnames_by_pair[pair]) > 1 and not by_mac[mac]:
            item = {**lease, 'status': 'conflict', 'reason': 'active leases disagree on the hostname for this MAC and IP'}
        elif pair in seen:
            item = {**lease, 'status': 'duplicate'}
        else:
            item = plan_lease(lease, by_mac[mac], by_ip[ip], trust_hostnames, hostname_matches)
            seen.add(pair)
        plan.append(item)
    return plan


def recorded_addresses(macs, ips):
    by_mac = defaultdict(list)
    by_ip = defaultdict(list)
    seen = set()
    # Bound SQL parameters even on SQLite builds with a 999-variable limit.
    batch_size = 400
    for start in range(0, max(len(macs), len(ips)), batch_size):
        rows = Address.objects.select_related('device').filter(
            Q(mac__in=macs[start:start + batch_size]) | Q(ip__in=ips[start:start + batch_size])
        ).order_by('pk')
        for address in rows:
            if address.pk not in seen:
                by_mac[address.mac].append(address)
                by_ip[address.ip].append(address)
                seen.add(address.pk)
    return by_mac, by_ip


def plan_lease(lease, matches, holders, trust_hostnames, hostname_matches):
    ip = lease['ip']
    if len(matches) > 1:
        return {**lease, 'status': 'conflict', 'reason': 'the MAC is recorded on multiple address records'}
    existing = matches[0] if matches else None
    other_holders = sorted((address for address in holders if address != existing), key=lambda address: address.pk)
    if other_holders:
        return {**lease, 'status': 'conflict', 'address': existing,
                'holders': [address.device for address in other_holders],
                'reason': f'the IP is already recorded on {other_holders[0].device}'}
    if existing:
        return {**lease, 'status': 'unchanged' if existing.ip == ip else 'update', 'address': existing}
    hostname = lease['hostname']
    if hostname and hostname not in hostname_matches:
        hostname_matches[hostname] = match_device_by_identifier(hostname)
    device = hostname_matches.get(hostname)
    status = 'unmatched' if device is None else 'create' if trust_hostnames else 'untrusted'
    return {**lease, 'status': status, 'device': device}
