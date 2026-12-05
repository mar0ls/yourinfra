import hashlib
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone

from . import ratelimit
from .models import ApiToken

PAGE_SIZE = 50
MAX_PAGE = 10 ** 9  # keeps the SQL OFFSET within the database integer range


def authenticate_token(request):
    header = request.META.get('HTTP_AUTHORIZATION', '')
    if not header.startswith('Token '):
        return None
    raw = header[len('Token '):].strip()
    if not raw:
        return None
    key_hash = hashlib.sha256(raw.encode()).hexdigest()
    token = ApiToken.objects.select_related('user').filter(key_hash=key_hash).first()
    if not token or not token.user.is_active or (token.expires and token.expires <= timezone.now()):
        return None
    ApiToken.objects.filter(pk=token.pk).update(last_used=timezone.now())
    return token.user


def revoke_on_password_change(sender, instance, created, raw, update_fields, **kwargs):
    """A new or disabled password ends the account's API tokens, as it ends its other sessions."""
    if created or raw or (update_fields and 'password' not in update_fields):
        return
    # set_password keeps the raw value until the save is done. A hash upgraded at sign-in does not.
    if instance._password is None and instance.has_usable_password():
        return
    for token in ApiToken.objects.filter(user=instance):
        token.delete()  # one by one, so that each removal is audited


def api_login_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        who = ratelimit.identity(request)
        wait = ratelimit.exceeded('api-refused', who, settings.API_FAILURE_LIMIT, 300)
        if wait:
            return ratelimit.too_many(request, wait)
        user = authenticate_token(request)
        if user is None:
            header = request.META.get('HTTP_AUTHORIZATION', '')
            if header:
                ratelimit.hit('api-refused', who, settings.API_FAILURE_LIMIT, 300)
            detail = ('The token is not valid: it is wrong, expired or revoked, or its account is disabled.'
                      if header.startswith('Token ') else
                      'The Authorization header must start with the word Token, followed by the API key value.')
            return JsonResponse({'detail': detail}, status=401)
        wait = ratelimit.hit('api', user.pk, settings.API_RATE_LIMIT)
        if wait:
            return ratelimit.too_many(request, wait)
        request.user = user
        return view(request, *args, **kwargs)
    return wrapper


def api_permission_required(perm):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.has_perm(perm):
                return JsonResponse({'detail': 'The token has no permission for this resource.'}, status=403)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def paginate(request, queryset, serialize):
    try:
        page = min(max(int(request.GET.get('page', 1)), 1), MAX_PAGE)
    except ValueError:
        page = 1
    total = queryset.count()
    start = (page - 1) * PAGE_SIZE
    items = list(queryset[start:start + PAGE_SIZE])

    def page_url(target_page):
        params = request.GET.copy()
        params['page'] = target_page
        return f'{request.path}?{params.urlencode()}'

    return {
        'count': total,
        'next': page_url(page + 1) if start + PAGE_SIZE < total else None,
        'previous': page_url(page - 1) if page > 1 else None,
        'results': [serialize(item) for item in items],
    }
