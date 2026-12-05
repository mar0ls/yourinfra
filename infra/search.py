"""Free-text matching shared by the global search and the device list."""
import re
from ipaddress import ip_address

from django.db.models import Q

MAX_QUERY_LENGTH = 120
DEVICE_TEXT_FIELDS = ('asset_id', 'name', 'serial', 'service_tag', 'vendor', 'model', 'location')
MAC_QUERY_RE = re.compile(r'[0-9a-f]+(?:[:.-][0-9a-f]*)*')
PARTIAL_IPV4_RE = re.compile(r'\d{1,3}\.[\d.]*')
PARTIAL_IPV6_RE = re.compile(r'[0-9a-f]{0,4}:[0-9a-f:]*')


def clean_query(raw):
    # PostgreSQL rejects NUL characters in query parameters.
    return (raw or '').replace('\x00', '').strip()[:MAX_QUERY_LENGTH]


def exact_ip(query):
    try:
        return str(ip_address(query))
    except ValueError:
        return None


def full_ip(query):
    """The address if the query is a complete one.

    A trailing colon marks a typed prefix: "fe80::" is valid on its own but is
    meant as the start of longer addresses.
    """
    return None if query.endswith(':') else exact_ip(query)


def mac_fragment(query):
    """Return the query in stored aa:bb:cc form if it can be part of a MAC address, else None.

    Accepts colon, dash and dotted (aabb.ccdd.eeff) notation, or bare hex digits.
    """
    lowered = query.lower()
    if not MAC_QUERY_RE.fullmatch(lowered) or exact_ip(lowered) or PARTIAL_IPV4_RE.fullmatch(lowered):
        return None
    digits = re.sub(r'[:.-]', '', lowered)
    if not 4 <= len(digits) <= 12:
        return None
    return ':'.join(digits[index:index + 2] for index in range(0, len(digits), 2))


def starts_with_ip(query, address_model):
    """Primary keys of devices with an address that begins with the query."""
    return address_model.objects.filter(ip__startswith=query.lower()).values('device_id')


def address_filters(query):
    """Q objects, relative to Address, that match a fragment of an IP or MAC."""
    filters = []
    if PARTIAL_IPV4_RE.fullmatch(query) or PARTIAL_IPV6_RE.fullmatch(query.lower()):
        filters.append(Q(ip__startswith=query.lower()))
    mac = mac_fragment(query)
    if mac:
        filters.append(Q(mac__contains=mac))
    return filters


def device_filter(query, address_model):
    """Match devices for a query.

    A complete IP address matches exactly, so 192.0.2.1 does not also list
    192.0.2.14; longer addresses are offered separately by the callers.
    """
    if full_ip(query):
        return exact_device_filter(query, address_model)
    match = Q()
    for field in DEVICE_TEXT_FIELDS:
        match |= Q(**{f'{field}__icontains': query})
    filters = address_filters(query)
    if filters:
        any_address = Q()
        for item in filters:
            any_address |= item
        # A subquery keeps one row per device, however many of its addresses match.
        match |= Q(pk__in=address_model.objects.filter(any_address).values('device_id'))
    return match


def exact_device_filter(query, address_model):
    match = Q(asset_id__iexact=query) | Q(serial__iexact=query) | Q(service_tag__iexact=query) | Q(name__iexact=query)
    ip, mac = exact_ip(query), mac_fragment(query)
    if ip:
        # Also matches other spellings of the same IPv6 address.
        match |= Q(pk__in=address_model.objects.filter(ip=ip).values('device_id'))
    if mac and len(mac) == 17:
        match |= Q(pk__in=address_model.objects.filter(mac=mac).values('device_id'))
    return match


def match_reason(device, query):
    """Say which stored value matched, so a result found by IP or MAC explains itself."""
    needle = query.lower()
    for field, label in (('asset_id', 'Asset ID'), ('name', 'Name'), ('serial', 'Serial number'),
                         ('service_tag', 'Service Tag'), ('vendor', 'Vendor'), ('model', 'Model'),
                         ('location', 'Location')):
        if needle in getattr(device, field).lower():
            return f'{label}: {getattr(device, field)}'
    ip, mac = exact_ip(query), mac_fragment(query)
    addresses = sorted(device.addresses.all(), key=lambda address: address.ip != ip)  # exact IP first
    for address in addresses:
        if address.ip and (address.ip == ip or address.ip.startswith(needle)):
            return f'IP: {address.ip}'
        if mac and mac in address.mac:
            return f'MAC: {address.mac}'
    return ''
