import logging

from django.contrib import messages
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.shortcuts import render
from django.urls import reverse_lazy

from . import throttle

log = logging.getLogger('infra.auth')


class ThrottledLoginView(LoginView):
    template_name = 'infra/login.html'

    def post(self, request, *args, **kwargs):
        address = throttle.client_address(request)
        username = request.POST.get('username', '')
        self.attempt = throttle.keys(address, username)
        wait, self.locked = throttle.reserve(self.attempt)
        if wait:
            log.warning('sign-in blocked user=%r address=%s', username[:150], address)
            return render(request, self.template_name, {
                'throttle_error': f'Too many failed sign-ins. Try again in {wait} s.',
                'next': request.GET.get('next', ''),
            }, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        throttle.succeeded(self.attempt, self.locked)
        return super().form_valid(form)


class PasswordChange(PasswordChangeView):
    template_name = 'infra/password_change.html'
    success_url = reverse_lazy('password_change')

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'label_suffix': ''}

    def form_valid(self, form):
        response = super().form_valid(form)
        log.info('password changed user=%r address=%s', self.request.user.get_username(),
                 throttle.client_address(self.request))
        messages.success(self.request, 'Password changed.')
        return response
