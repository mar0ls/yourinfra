"""IP addresses recorded on more than one device.

This is allowed (separate private networks, virtual addresses), so every writer
asks for confirmation instead of the database forbidding it.
"""
from django.db.models import Count

from .models import Address


def shared_ips():
    """Subquery of the IPs that appear on at least two devices."""
    return (Address.objects.filter(ip__isnull=False).values('ip')
            .annotate(holders=Count('device', distinct=True)).filter(holders__gt=1).values('ip'))


def other_holders(ips, device_pk=None):
    """Addresses with one of these IPs that belong to a different device."""
    return list(Address.objects.select_related('device').filter(ip__in=list(ips))
                .exclude(device_id=device_pk).order_by('ip', 'device__name', 'pk'))
