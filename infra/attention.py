"""What the overview and the notification command consider worth a look."""
from datetime import timedelta

from django.utils import timezone

from .duplicates import shared_ips
from .models import Device, NetworkPort

WARRANTY_SOON_DAYS = 90

ITEMS = (
    ('warranty_expired', 'Warranty expired', '/devices/?warranty=expired&sort=warranty'),
    ('warranty_soon', f'Warranty ending within {WARRANTY_SOON_DAYS} days', '/devices/?warranty=soon&sort=warranty'),
    ('duplicate_ips', 'IP addresses recorded on more than one device', '/devices/?addresses=duplicate'),
    ('unlocated', 'Devices without a location', '/devices/?missing=location'),
    ('unconnected_ports', 'Ports without a cable', '/devices/?cabling=unconnected'),
)


def unlocated_devices():
    return Device.objects.filter(rack__isnull=True, location='')


def unconnected_ports():
    return NetworkPort.objects.filter(link_a__isnull=True, link_b__isnull=True)


def snapshot(limit=6):
    today = timezone.now().date()
    soon = today + timedelta(days=WARRANTY_SOON_DAYS)
    expiring = Device.objects.filter(warranty_until__lte=soon).order_by('warranty_until', 'name')
    return {
        'today': today,
        'warranty_expired': expiring.filter(warranty_until__lt=today).count(),
        'warranty_soon': expiring.filter(warranty_until__gte=today).count(),
        'expiring': list(expiring[:limit]),
        'duplicate_ips': shared_ips().count(),
        'unlocated': unlocated_devices().count(),
        'unconnected_ports': unconnected_ports().count(),
    }


def summary():
    counts = snapshot(limit=0)
    return [{'key': key, 'label': label, 'path': path, 'count': counts[key]}
            for key, label, path in ITEMS if counts[key]]


def digest(public_url=''):
    """The text sent by notify_attention, and whether anything needs attention."""
    items = summary()
    if not items:
        return 'YourInfra: nothing needs attention.', False
    base = public_url.strip().rstrip('/')
    lines = ['YourInfra needs attention:']
    for item in items:
        line = f"- {item['label']}: {item['count']}"
        if base:
            line += f' — {base}{item["path"]}'
        lines.append(line)
    return '\n'.join(lines), True
