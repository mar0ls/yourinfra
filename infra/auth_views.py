from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.shortcuts import render
from django.utils import timezone

MAX_ATTEMPTS = 5
BASE_LOCKOUT_SECONDS = 30
MAX_LOCKOUT_SECONDS = 15 * 60
STATE_TTL_SECONDS = MAX_LOCKOUT_SECONDS * 4  # abandon stale per-IP state well after the longest lockout


def throttle_key(request):
    return f'login-throttle:{request.META.get("REMOTE_ADDR") or "unknown"}'


class ThrottledLoginView(LoginView):
    """Per-IP brute-force throttle: after MAX_ATTEMPTS failures, lock out for a
    duration that doubles each time this IP triggers another lockout (capped)."""

    template_name = 'infra/login.html'

    def dispatch(self, request, *args, **kwargs):
        state = cache.get(throttle_key(request))
        locked_until = state and state.get('locked_until')
        if locked_until and timezone.now().timestamp() < locked_until:
            remaining = int(locked_until - timezone.now().timestamp()) + 1
            return render(request, self.template_name, {
                'throttle_error': f'Too many failed sign-ins. Try again in {remaining} s.',
                'next': request.GET.get('next', ''),
            }, status=429)
        return super().dispatch(request, *args, **kwargs)

    def form_invalid(self, form):
        key = throttle_key(self.request)
        state = cache.get(key) or {'attempts': 0, 'lockouts': 0}
        state['attempts'] += 1
        if state['attempts'] >= MAX_ATTEMPTS:
            lockout_seconds = min(BASE_LOCKOUT_SECONDS * (2 ** state['lockouts']), MAX_LOCKOUT_SECONDS)
            state['locked_until'] = timezone.now().timestamp() + lockout_seconds
            state['lockouts'] += 1
            state['attempts'] = 0
        cache.set(key, state, STATE_TTL_SECONDS)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(throttle_key(self.request))
        return super().form_valid(form)
