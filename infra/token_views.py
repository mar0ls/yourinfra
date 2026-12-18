"""API tokens of the signed-in account."""
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .auth_views import _confirmed_password, password_recent
from .models import ApiToken

LIFETIMES = {'30': 30, '90': 90, '365': 365, 'never': None}


@sensitive_post_parameters('password')
@never_cache
@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
def api_tokens(request):
    can_issue = request.user.has_perm('infra.add_apitoken')
    context, status = {'can_issue': can_issue, 'lifetimes': LIFETIMES}, 200
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'revoke':
            token = ApiToken.objects.filter(user=request.user, pk=request.POST.get('token') or 0).first()
            if token:
                name = token.name
                token.delete()
                messages.success(request, f'Token {name} revoked.')
            return redirect('api_tokens')
        if action == 'issue' and can_issue:
            name = request.POST.get('name', '').strip()[:80]
            lifetime = request.POST.get('lifetime', '365')
            error = _confirmed_password(request)
            if not name:
                error = 'Give the token a name, for example the script that uses it.'
            elif lifetime not in LIFETIMES:
                error = 'Choose how long the token is valid.'
            if error:
                context.update(error=error, name=name, lifetime=lifetime)
                status = 400
            else:
                days = LIFETIMES[lifetime]
                expires = timezone.now() + timedelta(days=days) if days else None
                context['issued'] = ApiToken.issue(request.user, name=name, expires=expires)
                context['issued_name'] = name
    context['tokens'] = ApiToken.objects.filter(user=request.user)
    context['now'] = timezone.now()
    context['password_recent'] = password_recent(request)
    return render(request, 'infra/api_tokens.html', context, status=status)
