import secrets
from collections import Counter

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .dhcp import apply_plan, build_plan, parse_leases

MAX_BYTES = 256 * 1024
MAX_ROWS = 1000
PREVIEW_TTL = 600
PREVIEW_KEY = 'dhcp_preview_v3'
PREVIEW_SALT = 'infra.dhcp'


def review_rows(plan):
    rows = []
    for item in plan:
        address = item.get('address')
        device = address.device if address else item.get('device')
        rows.append({
            'status': item['status'], 'mac': item['mac'], 'ip': item['ip'],
            'hostname': item['hostname'], 'reason': item.get('reason', ''),
            'device_id': device.pk if device else None,
            'device': str(device) if device else '',
            'address_id': address.pk if address else None,
            'old_ip': address.ip if address else None,
            'role': address.role if address else '',
            'holders': [{'id': holder.pk, 'label': str(holder)} for holder in item.get('holders', [])],
        })
    return rows


@login_required
@permission_required(('infra.view_device', 'infra.change_address'), raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
@never_cache
def dhcp_sync(request):
    context = {}
    status = 200
    if request.method == 'POST':
        try:
            if 'approval' in request.POST:
                stage = request.session.get(PREVIEW_KEY)
                approval = signing.loads(request.POST['approval'], salt=PREVIEW_SALT, max_age=PREVIEW_TTL)
                if not stage or approval != [request.user.pk, stage['nonce']]:
                    raise ValueError('This preview is no longer available. Upload the file again.')
                with transaction.atomic():
                    plan = build_plan(stage['leases'], lock=True)
                    if review_rows(plan) != stage['rows']:
                        raise ValidationError('The inventory changed or leases expired since the preview.')
                    apply_plan(plan, actor=request.user)
                request.session.pop(PREVIEW_KEY, None)
                updated = sum(item['status'] == 'update' for item in plan)
                messages.success(request, f'DHCP sync complete. Updated {updated} addresses.')
                return redirect('dhcp_sync')

            request.session.pop(PREVIEW_KEY, None)
            upload = request.FILES.get('leases')
            if not upload:
                raise ValueError('Select a dnsmasq lease file.')
            if upload.size > MAX_BYTES:
                raise ValueError('The lease file must be 256 KiB or smaller.')
            leases = parse_leases(upload.read().decode('utf-8'), max_rows=MAX_ROWS)
            if not leases:
                raise ValueError('The file contains no leases.')
            rows = review_rows(build_plan(leases))
            counts = dict(Counter(row['status'] for row in rows))
            unknown = counts.get('untrusted', 0) + counts.get('unmatched', 0)
            displayed = sorted(rows, key=lambda row: row['status'] != 'conflict')
            context.update(rows=displayed, counts=counts, unknown_count=unknown)
            if counts.get('update'):
                nonce = secrets.token_urlsafe(24)
                request.session[PREVIEW_KEY] = {'nonce': nonce, 'leases': leases, 'rows': rows}
                context['approval'] = signing.dumps([request.user.pk, nonce], salt=PREVIEW_SALT)
        except UnicodeDecodeError:
            context['error'] = 'The lease file must be UTF-8.'
            status = 400
        except signing.BadSignature:
            context['error'] = 'This preview has expired or is invalid. Upload the file again.'
            status = 400
        except ValueError as exc:
            context['error'] = str(exc)
            status = 400
        except ValidationError as exc:
            request.session.pop(PREVIEW_KEY, None)
            context['error'] = f'No addresses were changed. {" ".join(exc.messages)} Upload the file again.'
            status = 409
        except (IntegrityError, OperationalError):
            context['error'] = 'No addresses were changed. Review the current inventory and try again.'
            status = 409
    return render(request, 'infra/dhcp_sync.html', context, status=status)
