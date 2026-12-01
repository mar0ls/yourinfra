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


def free_addresses(network, occupants, count=1):
    """The lowest host addresses that none of the occupants uses.

    "Free" only means unrecorded: a DHCP pool or an undocumented host may hold it.
    The cost grows with the recorded addresses, not with the size of the network.
    """
    first, last = int(network.network_address), int(network.broadcast_address)
    if network.prefixlen < network.max_prefixlen - 1:
        first += 1  # network address (IPv4) or subnet-router anycast (IPv6)
        if network.version == 4:
            last -= 1  # broadcast
    used = {int(ip_address(address.ip)) for address in occupants}
    make = type(network.network_address)  # ip_address() would read a small IPv6 number as IPv4
    found = []
    candidate = first
    while candidate <= last and len(found) < count:
        if candidate not in used:
            found.append(str(make(candidate)))
        candidate += 1
    return found
