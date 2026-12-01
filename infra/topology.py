from django.core.management.base import CommandError
from django.db.models import Q

from .models import Device, NetworkLink, NetworkPort


def resolve_device_or_raise(cache, label, asset_id):
    """Look up a device by asset_id, aborting the whole batch if it is unknown."""
    key = asset_id.casefold()
    if key not in cache:
        device = Device.objects.select_for_update().filter(asset_id__iexact=asset_id).first()
        if device is None:
            raise CommandError(f'{label}: device {asset_id!r} is not in the inventory.')
        cache[key] = device
    return cache[key]


def match_device_by_identifier(identifier):
    """Find exactly one device by asset_id or name; return None if zero or more than one match."""
    candidates = list(Device.objects.filter(asset_id__iexact=identifier) |
                      Device.objects.filter(name__iexact=identifier))
    return candidates[0] if len(candidates) == 1 else None


def already_linked(port):
    return port is not None and NetworkLink.objects.filter(Q(port_a=port) | Q(port_b=port)).exists()


def plan_link(seen_at, label, device_a, port_a_name, device_b, port_b_name):
    """Decide new/unchanged/conflict for one (device_a, port_a)<->(device_b, port_b) pair.

    `seen_at` tracks which label last claimed each (device, port) key within the
    current run, so the caller can detect the same port used twice in one batch.
    """
    limit = NetworkPort._meta.get_field('name').max_length
    if max(len(port_a_name), len(port_b_name)) > limit:
        raise CommandError(f'{label}: a port name is longer than {limit} characters.')
    key_a = (device_a.pk, port_a_name.casefold())
    key_b = (device_b.pk, port_b_name.casefold())
    if key_a == key_b:
        raise CommandError(f'{label}: a port cannot be linked to itself.')
    for key in (key_a, key_b):
        if key in seen_at and seen_at[key] != label:
            raise CommandError(f'{label}: port is already used by {seen_at[key]} in the same file.')
        seen_at[key] = label
    port_a = NetworkPort.objects.select_for_update().filter(device=device_a, name=port_a_name).first()
    port_b = NetworkPort.objects.select_for_update().filter(device=device_b, name=port_b_name).first()
    status = 'new'
    if port_a and port_b and NetworkLink.objects.filter(
            Q(port_a=port_a, port_b=port_b) | Q(port_a=port_b, port_b=port_a)).exists():
        status = 'unchanged'
    elif already_linked(port_a) or already_linked(port_b):
        raise CommandError(f'{label}: port is already used by another link in the inventory.')
    return {'device_a': device_a, 'port_a': port_a_name, 'device_b': device_b,
            'port_b': port_b_name, 'status': status}


def apply_link_plan(plan):
    for item in plan:
        if item['status'] == 'unchanged':
            continue
        port_a, _ = NetworkPort.objects.get_or_create(device=item['device_a'], name=item['port_a'])
        port_b, _ = NetworkPort.objects.get_or_create(device=item['device_b'], name=item['port_b'])
        NetworkLink.objects.create(port_a=port_a, port_b=port_b)
