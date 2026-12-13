"""Which recorded addresses fall in a network, and which ones are still unrecorded."""
from bisect import bisect_left, bisect_right
from ipaddress import ip_address


def occupants_by_network(addresses):
    """Return a lookup of the addresses inside a network, parsing each IP only once."""
    ordered = {4: [], 6: []}
    for address in addresses:
        ip = ip_address(address.ip)
        ordered[ip.version].append((int(ip), address.pk, address))
    for items in ordered.values():
        items.sort(key=lambda item: item[:2])
    keys = {version: [item[0] for item in items] for version, items in ordered.items()}

    def inside(network):
        values = keys[network.version]
        start = bisect_left(values, int(network.network_address))
        end = bisect_right(values, int(network.broadcast_address))
        return [item[2] for item in ordered[network.version][start:end]]

    return inside


def reservation_ranges(network, text):
    """Parse inclusive IP ranges, or single IPs, within this network."""
    ranges = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        first, separator, last = line.strip().partition('-')
        try:
            lower = ip_address(first.strip())
            upper = ip_address(last.strip()) if separator else lower
        except ValueError as exc:
            raise ValueError(f'Line {line_number}: enter an IP address or an inclusive IP range.') from exc
        if getattr(lower, 'scope_id', None) or getattr(upper, 'scope_id', None):
            raise ValueError(f'Line {line_number}: omit the IPv6 scope identifier.')
        if lower not in network or upper not in network:
            raise ValueError(f'Line {line_number}: both endpoints must be in {network}.')
        if lower > upper:
            raise ValueError(f'Line {line_number}: put the lower address first.')
        ranges.append((int(lower), int(upper)))
    return sorted(ranges)


def available_ranges(network, recorded, reservations):
    """Yield inclusive gaps in the host pool without enumerating addresses."""
    first, last = int(network.network_address), int(network.broadcast_address)
    if network.prefixlen < network.max_prefixlen - 1:
        first += 1  # network address (IPv4) or subnet-router anycast (IPv6)
        if network.version == 4:
            last -= 1  # broadcast

    blocked = sorted([*reservations, *((value, value) for value in recorded)])
    for lower, upper in blocked:
        if lower > last:
            break
        if first < lower:
            yield first, lower - 1
        first = max(first, upper + 1)
    if first <= last:
        yield first, last


def merged_ranges(ranges):
    merged = []
    for lower, upper in sorted(ranges):
        if merged and lower <= merged[-1][1] + 1:
            previous_lower, previous_upper = merged[-1]
            merged[-1] = (previous_lower, max(previous_upper, upper))
        else:
            merged.append((lower, upper))
    return merged


def address_capacity(network, occupants, reservations):
    """Count distinct IPs, giving recorded addresses precedence over reservations."""
    recorded = sorted({int(ip_address(address.ip)) for address in occupants})
    reserved = sum(
        upper - lower + 1 - (bisect_right(recorded, upper) - bisect_left(recorded, lower))
        for lower, upper in merged_ranges(reservations)
    )
    # The host pool is what is left when nothing is recorded or reserved.
    pool = sum(upper - lower + 1 for lower, upper in available_ranges(network, (), ()))
    available = 0
    first_available = None
    for lower, upper in available_ranges(network, recorded, reservations):
        if first_available is None:
            first_available = str(type(network.network_address)(lower))
        available += upper - lower + 1
    return {'used': len(recorded), 'reserved': reserved, 'available': available, 'pool': pool,
            'first_free': first_available}


def free_addresses(network, occupants, count=1, *, reservations=()):
    """Return candidate host addresses, skipping recorded IPs and reserved intervals."""
    recorded = {int(ip_address(address.ip)) for address in occupants}
    make = type(network.network_address)  # ip_address() would read a small IPv6 number as IPv4
    found = []
    for lower, upper in available_ranges(network, recorded, reservations):
        take = min(upper - lower + 1, count - len(found))
        found.extend(str(make(value)) for value in range(lower, lower + take))
        if len(found) >= count:
            break
    return found
