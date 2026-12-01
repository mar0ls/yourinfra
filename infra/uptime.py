import os
from datetime import timedelta
from urllib.parse import urlsplit

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import MonitorSync, Observation, Service
from .transport import request_json

PHASES = {'up', 'down', 'pending', 'recovering', 'unknown'}
MAX_LATENCY_MS = 10 ** 9
CLOCK_SKEW = timedelta(minutes=5)


def sample_fields(sample):
    if not isinstance(sample, dict) or not isinstance(sample.get('timestamp'), str):
        raise ValueError('Invalid uptime sample')
    ts = parse_datetime(sample['timestamp'])
    ms = sample.get('latency_ms')
    # The range test also rejects NaN, infinity and integers too large for a float.
    if (ts is None or timezone.is_naive(ts) or type(sample.get('up')) is not bool
            or type(ms) not in (float, int) or not 0 <= ms <= MAX_LATENCY_MS):
        raise ValueError('Invalid uptime sample fields')
    if ts > timezone.now() + CLOCK_SKEW:
        raise ValueError('Uptime sample from the future')
    return {'timestamp': ts, 'up': sample['up'], 'latency_ms': ms}


@transaction.atomic
def apply_snapshot(snapshot):
    if snapshot is None:
        snapshot = []  # Go serializes a nil slice as null.
    if not isinstance(snapshot, list):
        raise ValueError('Invalid uptime snapshot')
    remote = {}
    for entry in snapshot:
        if not isinstance(entry, dict) or not isinstance(entry.get('monitor'), dict):
            raise ValueError('Invalid uptime monitor')
        monitor = entry['monitor']
        ident = monitor.get('id')
        if type(ident) is not int or ident < 1 or ident in remote or type(monitor.get('enabled')) is not bool:
            raise ValueError('Invalid or duplicate uptime monitor ID')
        remote[ident] = entry
    cutoff = timezone.now() - timedelta(days=30)
    count = 0
    for service in Service.objects.select_for_update().order_by('pk'):
        entry = remote.get(service.uptime_id)
        if entry is None or not entry['monitor']['enabled']:
            service.phase = 'paused' if entry else 'missing'
            service.save(update_fields=['phase'])
            continue
        phase = entry.get('phase')
        if phase not in PHASES:
            raise ValueError('Invalid uptime phase')
        current = entry.get('current')
        if current is None:
            service.phase, service.last_seen, service.latency_ms = 'unknown', None, None
            service.save(update_fields=['phase', 'last_seen', 'latency_ms'])
            continue
        current = sample_fields(current)
        history = entry.get('history') or []
        if not isinstance(history, list):
            raise ValueError('Invalid uptime history')
        samples = [sample_fields(s) for s in history] + [current]
        Observation.objects.bulk_create(
            [Observation(service=service, **s) for s in samples if s['timestamp'] >= cutoff],
            ignore_conflicts=True,
        )
        service.phase = phase
        service.last_seen = current['timestamp']
        service.latency_ms = current['latency_ms']
        service.save(update_fields=['phase', 'last_seen', 'latency_ms'])
        count += 1
    Observation.objects.filter(timestamp__lt=cutoff).delete()
    MonitorSync.objects.update_or_create(pk=1, defaults={'ok': True})
    return count


def fetch_snapshot():
    base = os.getenv('YOURINFRA_UPTIME_URL', '').rstrip('/')
    parts = urlsplit(base)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError('Set a valid YOURINFRA_UPTIME_URL')
    return request_json(base + '/api/status', token=os.getenv('YOURINFRA_UPTIME_TOKEN', ''))
