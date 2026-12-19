"""Downloading the inventory from the application, in the formats of export_inventory."""
import csv
import io
import json
import logging

from django.contrib.auth.decorators import login_required, permission_required
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from . import audit
from .export import CSV_FIELDS, csv_rows, inventory_document
from .models import Device
from .remote import mremoteng_csv
from .throttle import client_address

log = logging.getLogger('infra.auth')
# The JSON document holds everything the application records about the network.
JSON_PERMISSIONS = ('infra.view_device', 'infra.view_rack', 'infra.view_subnet', 'infra.view_vlan',
                    'infra.view_networkport', 'infra.view_networklink', 'infra.view_service')


@login_required
@permission_required('infra.view_device', raise_exception=True)
@require_safe
def export(request):
    kind = request.GET.get('format')
    can_json = request.user.has_perms(JSON_PERMISSIONS)
    if kind not in ('csv', 'json', 'mremoteng') or (kind == 'json' and not can_json):
        rows, warnings = csv_rows()
        return render(request, 'infra/export.html', {'can_json': can_json, 'warnings': warnings,
                                                     'count': len(rows)}, status=400 if kind else 200)
    stamp = timezone.localtime().strftime('%Y%m%d-%H%M')
    if kind == 'json':
        payload = json.dumps(inventory_document(), ensure_ascii=False, indent=2) + '\n'
        content_type = 'application/json'
    elif kind == 'mremoteng':
        payload = mremoteng_csv(Device.objects.prefetch_related('addresses'))
        content_type = 'text/csv; charset=utf-8'
    else:
        rows, _ = csv_rows()
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer, lineterminator='\r\n')
        writer.writerow(CSV_FIELDS)
        writer.writerows(rows)
        # The byte order mark makes spreadsheets read the file as UTF-8; the importer accepts it.
        payload = '﻿' + buffer.getvalue()
        content_type = 'text/csv; charset=utf-8'
    log.info('inventory exported format=%s user=%r address=%s', kind, request.user.get_username(),
             client_address(request))
    audit.write('exported', 'inventory', '', f'{kind} file')
    response = HttpResponse(payload.encode(), content_type=content_type)
    extension = 'mremoteng.csv' if kind == 'mremoteng' else kind
    response['Content-Disposition'] = f'attachment; filename="yourinfra-{stamp}.{extension}"'
    response['Cache-Control'] = 'private, no-store'
    return response
