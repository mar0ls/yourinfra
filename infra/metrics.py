"""Prometheus metrics at /metrics, read with the bearer token in YOURINFRA_METRICS_TOKEN.

Inventory figures are counted from the database when scraped. Assistant questions and scans are counted
in the file cache, so that every worker process adds to the same numbers; a cleared cache starts them
from zero, which Prometheus treats as a counter reset.
"""
import os
import time

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count
from django.http import Http404, HttpResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import Address, AuditEntry, Device, MonitorSync, Rack, Service, Subnet
from .throttle import exclusive

BUCKETS = (5, 15, 30, 60, 120, 300, 600)
KEY = 'metrics:events'


def observe(name, seconds, outcome):
    """Count one assistant question or scan, and with `seconds` how long it took; None for one that never started."""
    with exclusive('metrics'):
        events = cache.get(KEY) or {}
        entry = events.setdefault(name, {'outcomes': {}, 'sum': 0.0, 'buckets': [0] * len(BUCKETS), 'count': 0})
        entry['outcomes'][outcome] = entry['outcomes'].get(outcome, 0) + 1
        if seconds is None:
            cache.set(KEY, events, None)
            return
        entry['sum'] += seconds
        entry['count'] += 1
        for index, bound in enumerate(BUCKETS):
            if seconds <= bound:
                entry['buckets'][index] += 1
        cache.set(KEY, events, None)


class Timer:
    """`with Timer('agent_question') as timer: ... timer.outcome = 'stopped'`"""

    def __init__(self, name):
        self.name, self.outcome = name, 'ok'

    def __enter__(self):
        self.started = time.monotonic()
        return self

    def __exit__(self, kind, *_):
        observe(self.name, time.monotonic() - self.started, 'error' if kind else self.outcome)


def _escape(value):
    return str(value).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')


def _line(name, value, labels=None):
    text = ','.join(f'{key}="{_escape(label)}"' for key, label in (labels or {}).items())
    return f'{name}{{{text}}} {value}' if text else f'{name} {value}'


def render():
    out = []

    def gauge(name, help_text, rows):
        out.extend((f'# HELP {name} {help_text}', f'# TYPE {name} gauge'))
        out.extend(_line(name, value, labels) for labels, value in rows)

    gauge('yourinfra_devices', 'Recorded devices.', [(None, Device.objects.count())])
    gauge('yourinfra_devices_warranty_expired', 'Devices whose warranty has ended.',
          [(None, Device.objects.filter(warranty_until__lt=timezone.localdate()).count())])
    gauge('yourinfra_racks', 'Recorded racks.', [(None, Rack.objects.count())])
    gauge('yourinfra_networks', 'Recorded IP networks.', [(None, Subnet.objects.count())])
    gauge('yourinfra_addresses', 'Recorded IP and MAC addresses.', [(None, Address.objects.count())])
    states = {}
    for service in Service.objects.all():
        states[service.state] = states.get(service.state, 0) + 1
    gauge('yourinfra_services', 'Linked monitors by state.', [({'state': state}, count) for state, count in sorted(states.items())])
    last = MonitorSync.objects.order_by('-timestamp').first()
    if last:
        gauge('yourinfra_monitor_sync_timestamp_seconds', 'When the monitor was last read.',
              [(None, int(last.timestamp.timestamp()))])
        gauge('yourinfra_monitor_sync_ok', '1 when the last monitor read succeeded.', [(None, int(last.ok))])
    gauge('yourinfra_audit_entries', 'Entries in the audit log, by action.',
          [({'action': row['action']}, row['count'])
           for row in AuditEntry.objects.values('action').annotate(count=Count('pk')).order_by('action')])
    database = settings.DATABASES['default']
    if database['ENGINE'].endswith('sqlite3') and os.path.isfile(database['NAME']):
        gauge('yourinfra_database_bytes', 'Size of the SQLite file and its write-ahead log.',
              [(None, sum(os.path.getsize(path) for path in (database['NAME'], database['NAME'] + '-wal')
                          if os.path.isfile(path)))])

    events = cache.get(KEY) or {}
    for name, help_text in (('assistant_questions', 'Questions answered by a model, by outcome.'),
                            ('network_scans', 'Network scans, by outcome.')):
        entry = events.get(name, {'outcomes': {}, 'sum': 0.0, 'buckets': [0] * len(BUCKETS), 'count': 0})
        metric = f'yourinfra_{name}'
        out.extend((f'# HELP {metric}_total {help_text}', f'# TYPE {metric}_total counter'))
        out.extend(_line(f'{metric}_total', count, {'outcome': outcome})
                   for outcome, count in sorted(entry['outcomes'].items()))
        out.extend((f'# HELP {metric}_seconds How long those that started took.', f'# TYPE {metric}_seconds histogram'))
        out.extend(_line(f'{metric}_seconds_bucket', count, {'le': bound})
                   for bound, count in zip(BUCKETS, entry['buckets'], strict=True))
        out.append(_line(f'{metric}_seconds_bucket', entry['count'], {'le': '+Inf'}))
        out.append(_line(f'{metric}_seconds_sum', round(entry['sum'], 3)))
        out.append(_line(f'{metric}_seconds_count', entry['count']))
    return '\n'.join(out) + '\n'


@never_cache
@require_safe
def metrics(request):
    expected = settings.METRICS_TOKEN
    if not expected:
        raise Http404
    given = request.headers.get('Authorization', '')
    if not constant_time_compare(given, f'Bearer {expected}'):
        response = HttpResponse('A bearer token is required.', status=401, content_type='text/plain; charset=utf-8')
        response['WWW-Authenticate'] = 'Bearer'
        return response
    return HttpResponse(render(), content_type='text/plain; version=0.0.4; charset=utf-8')
