"""The audit log, read-only and outside Django administration."""
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .models import AuditEntry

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
    page = Paginator(entries, PAGE_SIZE).get_page(request.GET.get('page'))
    active = {key: value for key, value in filters.items() if value}
    return render(request, 'infra/audit_log.html', {
        'page': page, 'filters': filters, 'query_string': urlencode(active),
        'sources': AuditEntry._meta.get_field('source').choices,
        'actions': AuditEntry._meta.get_field('action').choices,
        'kinds': kinds,
    })
