import hashlib
from functools import wraps

from django.http import JsonResponse
from django.utils import timezone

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


def api_login_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        user = authenticate_token(request)
        if user is None:
            return JsonResponse({'detail': 'The Authorization header must start with the word Token, followed by the API key value.'}, status=401)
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
