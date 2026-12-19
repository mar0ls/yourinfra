"""Audit log of inventory writes, sessions, scans and exports, and of authentication events."""
import logging
from contextvars import ContextVar

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.core.exceptions import ObjectDoesNotExist
from django.db.models.signals import post_save, pre_delete

from .models import Address, ApiToken, AssistantSettings, AuditEntry, Device, NetworkLink, NetworkPort, Rack, Service, Subnet, Vlan
from .throttle import client_address

AUDITED = (Address, ApiToken, AssistantSettings, Device, NetworkLink, NetworkPort, Rack, Service, Subnet, Vlan)
# Written by the monitor sync on every run; not an edit by anyone.
MEASURED_FIELDS = {'phase', 'last_seen', 'latency_ms'}

log = logging.getLogger('infra.auth')
_request = ContextVar('audit_request', default=None)


class AuditMiddleware:
    """Makes the current request available to the model signals."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _request.set(request)
        try:
            return self.get_response(request)
        finally:
            _request.reset(token)


def describe(instance):
    try:
        if isinstance(instance, (Address, Service)):
            return f'{instance} on {instance.device.asset_id}'
        return str(instance)
    except ObjectDoesNotExist:
        return f'#{instance.pk}'


def record(action, instance, detail=''):
    write(action, str(instance._meta.verbose_name), str(instance.pk),
          f'{describe(instance)}: {detail}' if detail else describe(instance))


def write(action, kind, object_id, label):
    request = _request.get()
    user = getattr(request, 'user', None)
    if user is not None and not user.is_authenticated:
        user = None
    source = 'command' if request is None else 'api' if request.path.startswith('/api/') else 'web'
    limit = AuditEntry._meta.get_field('label').max_length
    AuditEntry.objects.create(
        actor=user, actor_name=user.get_username() if user else '', source=source, action=action,
        kind=kind, object_id=object_id, label=label[:limit])


def saved(sender, instance, created, raw, update_fields, **kwargs):
    if raw or (update_fields and set(update_fields) <= MEASURED_FIELDS):
        return
    record('created' if created else 'changed', instance)


def removing(sender, instance, **kwargs):
    # Before the delete, while related rows needed for the label still exist.
    record('removed', instance)


def signed_in(sender, request, user, **kwargs):
    log.info('signed in user=%r address=%s', user.get_username(), client_address(request) if request else '-')


def signed_out(sender, request, user, **kwargs):
    if user is not None:
        log.info('signed out user=%r address=%s', user.get_username(), client_address(request))


def sign_in_failed(sender, credentials, request=None, **kwargs):
    log.warning('sign-in failed user=%r address=%s', str(credentials.get('username', ''))[:150],
                client_address(request) if request else '-')


def connect():
    for model in AUDITED:
        post_save.connect(saved, sender=model, dispatch_uid=f'audit-save-{model.__name__}')
        pre_delete.connect(removing, sender=model, dispatch_uid=f'audit-delete-{model.__name__}')
    user_logged_in.connect(signed_in, dispatch_uid='audit-signed-in')
    user_logged_out.connect(signed_out, dispatch_uid='audit-signed-out')
    user_login_failed.connect(sign_in_failed, dispatch_uid='audit-sign-in-failed')
