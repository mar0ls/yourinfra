"""The audit log, read-only and outside Django administration."""
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from .models import AuditEntry, Device, Rack

PAGE_SIZE = 50


@login_required
@permission_required('infra.view_auditentry', raise_exception=True)
@require_safe
def audit_log(request):
    sources = [value for value, _ in AuditEntry._meta.get_field('source').choices]
    actions = [value for value, _ in AuditEntry._meta.get_field('action').choices]
    kinds = list(AuditEntry.objects.order_by('kind').values_list('kind', flat=True).distinct())
    filters = {
        'q': request.GET.get('q', '').strip()[:120],
        'source': request.GET.get('source', ''),
        'action': request.GET.get('action', ''),
        'kind': request.GET.get('kind', ''),
        'from': parse_day(request.GET.get('from', '')),
        'to': parse_day(request.GET.get('to', '')),
    }
    filters['source'] = filters['source'] if filters['source'] in sources else ''
    filters['action'] = filters['action'] if filters['action'] in actions else ''
    filters['kind'] = filters['kind'] if filters['kind'] in kinds else ''

    entries = AuditEntry.objects.select_related('actor')
    if filters['q']:
        entries = entries.filter(Q(label__icontains=filters['q']) | Q(actor_name__icontains=filters['q']))
    for key in ('source', 'action', 'kind'):
        if filters[key]:
            entries = entries.filter(**{key: filters[key]})
    if filters['from']:
        entries = entries.filter(timestamp__gte=start_of(filters['from']))
    if filters['to']:
        entries = entries.filter(timestamp__lt=start_of(filters['to'] + timedelta(days=1)))
    page = Paginator(entries, PAGE_SIZE).get_page(request.GET.get('page'))
    link_records(page.object_list, request.user)
    active = {key: str(value) for key, value in filters.items() if value}
    return render(request, 'infra/audit_log.html', {
        'page': page, 'filters': filters, 'query_string': urlencode(active),
        'sources': AuditEntry._meta.get_field('source').choices,
        'actions': AuditEntry._meta.get_field('action').choices,
        'kinds': kinds,
    })


def parse_day(value):
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    # The first and last year overflow once a time zone or a day is added.
    return day if date.min.year < day.year < date.max.year else None


def start_of(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def link_records(entries, user):
    """Point entries at devices and racks that still exist, where the user may open them."""
    targets = {'device': (Device, 'device', 'infra.view_device'), 'rack': (Rack, 'rack', 'infra.view_rack')}
    for kind, (model, url_name, permission) in targets.items():
        ids = {entry.object_id for entry in entries if entry.kind == kind and entry.object_id.isdecimal()}
        if not ids or not user.has_perm(permission):
            continue
        existing = {str(pk) for pk in model.objects.filter(pk__in=ids).values_list('pk', flat=True)}
        for entry in entries:
            if entry.kind == kind and entry.object_id in existing:
                entry.link = reverse(url_name, args=[entry.object_id])
