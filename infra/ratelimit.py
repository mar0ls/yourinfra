"""Request limits per client address and per account, shared by all worker processes."""
import time
from ipaddress import ip_address, ip_network

from django.conf import settings
from django.core.cache import caches
from django.http import HttpResponse, JsonResponse
from django.urls import reverse

from .throttle import client_address, exclusive

EXEMPT = ('/healthz/',)


def identity(request):
    """The client address. An IPv6 client usually holds a whole /64, so that is counted as one."""
    address = client_address(request)
    try:
        if ip_address(address).version == 6:
            return str(ip_network(f'{address}/64', strict=False).network_address)
    except ValueError:
        pass
    return address


def _window(key, window, now):
    slot = int(now // window)
    stored = caches['limits'].get(key)
    return slot, stored[1] if stored and stored[0] == slot else 0


def exceeded(name, who, limit, window=60):
    """Seconds to wait if the limit is already used up, without counting anything."""
    if not limit:
        return 0
    now = time.time()
    with exclusive('limits'):
        _, count = _window(f'{name}:{who}', window, now)
    return int(window - now % window) + 1 if count >= limit else 0


def hit(name, who, limit, window=60):
    """Count one event. Returns the seconds to wait when it is over the limit, otherwise 0."""
    if not limit:
        return 0
    now = time.time()
    key = f'{name}:{who}'
    with exclusive('limits'):
        slot, count = _window(key, window, now)
        if count >= limit:
            return int(window - now % window) + 1
        caches['limits'].set(key, (slot, count + 1), window * 2)
    return 0


def too_many(request, wait):
    message = f'Too many requests. Try again in {wait} s.'
    if request.path_info.startswith('/api/'):
        response = JsonResponse({'detail': message}, status=429)
    else:
        response = HttpResponse(message, status=429, content_type='text/plain; charset=utf-8')
    response['Retry-After'] = str(wait)
    return response


class RateLimit:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info not in EXEMPT:
            wait = hit('requests', identity(request), settings.RATE_LIMIT)
            if not wait and request.method == 'POST' and request.path_info == reverse('assistant') \
                    and request.user.is_authenticated and ('question' in request.POST or 'example' in request.POST):
                # Each question may call a language model and hold a worker for many seconds.
                wait = hit('assistant', request.user.pk, settings.ASSISTANT_RATE_LIMIT)
            if wait:
                return too_many(request, wait)
        return self.get_response(request)
