"""Accounts and their permissions, edited inside the application."""
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from . import audit
from .account_forms import (AccountForm, account_token, held_permission_ids, managed_permissions, permission_groups,
                            selected_permission_ids)

User = get_user_model()
PAGE_SIZE = 50


def can_manage(actor, account, actor_permissions=None):
    """Whether the actor may open, change or remove the account.

    Setting a password is as good as signing in as that account, so without administrator status it is limited to
    accounts that hold nothing the actor lacks and cannot open Django administration.
    """
    if actor.is_superuser:
        return True
    if account.is_superuser or (account.is_staff and account.pk != actor.pk):
        return False
    if actor_permissions is None:
        actor_permissions = held_permission_ids(actor)
    return held_permission_ids(account) <= actor_permissions


def form_context(form, *, creating):
    return {
        'form': form, 'creating': creating,
        'permission_groups': permission_groups(form.fields['permissions'].queryset),
        'selected_ids': selected_permission_ids(form),
    }


@login_required
@permission_required('auth.view_user', raise_exception=True)
@require_safe
def accounts(request):
    query = request.GET.get('q', '').strip()[:120]
    rows = (User.objects.order_by('username').select_related('two_factor')
            .prefetch_related('user_permissions__content_type', 'groups__permissions'))
    if query:
        rows = rows.filter(Q(username__icontains=query) | Q(first_name__icontains=query) |
                           Q(last_name__icontains=query) | Q(email__icontains=query))
    page = Paginator(rows, PAGE_SIZE).get_page(request.GET.get('page'))
    actor_permissions = held_permission_ids(request.user)
    for account in page.object_list:
        account.infra_permissions = sum(
            1 for permission in account.user_permissions.all() if permission.content_type.app_label == 'infra')
        account.editable = can_manage(request.user, account, actor_permissions)
        account.removable = account.editable and account.pk != request.user.pk
        record = getattr(account, 'two_factor', None)
        account.has_two_factor = record is not None and record.confirmed is not None
    return render(request, 'infra/accounts.html', {
        'page': page, 'query': query,
        'query_string': urlencode({'q': query}) if query else '',
    })


@login_required
@permission_required('auth.add_user', raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def account_add(request):
    data = request.POST if request.method == 'POST' else None
    form = AccountForm(data, actor=request.user)
    if data is not None and form.is_valid():
        try:
            with transaction.atomic():
                account = form.save()
                audit.record('created', account)
        except IntegrityError:
            # Taken by another request between validation and the insert.
            form.add_error('username', 'A user with that username already exists.')
        else:
            messages.success(request, f'Account {account.get_username()} added.')
            return redirect('accounts')
    return render(request, 'infra/account_form.html', form_context(form, creating=True),
                  status=400 if data is not None else 200)


@login_required
@permission_required('auth.change_user', raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def account_edit(request, pk):
    account = get_object_or_404(User, pk=pk)
    if not can_manage(request.user, account):
        raise PermissionDenied
    if request.method == 'POST' and 'unlink_identity' in request.POST:
        identity = account.sso_identities.filter(pk=request.POST['unlink_identity'] or 0).first()
        if identity:
            identity.delete()
            audit.record('changed', account, detail='single sign-on identity unlinked')
            messages.success(request, f'{account.get_username()} is no longer linked to {identity.subject}. '
                                      'The next sign-in through the provider links it again by user name.')
        return redirect('account_edit', pk=account.pk)
    data = request.POST if request.method == 'POST' else None
    status = 200
    with transaction.atomic():
        account = User.objects.select_for_update().get(pk=pk)
        # Serialise changes that could remove the last active administrator.
        list(User.objects.select_for_update().filter(is_superuser=True, is_active=True))
        form = AccountForm(data, instance=account, actor=request.user)
        if data is not None:
            if form.is_valid():
                managed = managed_permissions()
                before = set(account.user_permissions.filter(pk__in=managed).values_list('pk', flat=True))
                changed = form.has_changed()
                account = form.save()
                after = set(account.user_permissions.filter(pk__in=managed).values_list('pk', flat=True))
                if form.password_changed or before != after:
                    changed = True
                if changed:
                    audit.record('changed', account, detail=form.summary(before != after))
                    messages.success(request, f'Account {account.get_username()} saved.')
                else:
                    messages.info(request, 'Nothing to save.')
                return redirect('accounts')
            status = 400
    context = {**form_context(form, creating=False), 'identities': account.sso_identities.all()}
    return render(request, 'infra/account_form.html', context, status=status)


@login_required
@permission_required('auth.delete_user', raise_exception=True)
@require_http_methods(['GET', 'HEAD', 'POST'])
def account_delete(request, pk):
    account = get_object_or_404(User, pk=pk)
    if not can_manage(request.user, account):
        raise PermissionDenied
    token, conflict, status = account_token(account), '', 200
    if request.method == 'POST':
        if request.POST.get('state') != token:
            conflict = 'This account changed after you opened the page. Check it and confirm again.'
        elif account.pk == request.user.pk:
            conflict = 'You cannot remove your own account.'
        else:
            try:
                with transaction.atomic():
                    list(User.objects.select_for_update().filter(is_superuser=True, is_active=True))
                    account = User.objects.get(pk=pk)
                    if account.is_superuser and account.is_active and not User.objects.filter(
                            is_superuser=True, is_active=True).exclude(pk=pk).exists():
                        conflict = 'At least one active administrator must remain.'
                    else:
                        name = account.get_username()
                        audit.record('removed', account)
                        account.delete()
                        messages.success(request, f'Account {name} removed.')
                        return redirect('accounts')
            except User.DoesNotExist:
                conflict = 'The account was already removed.'
        status = 409 if conflict else 200
    tokens = account.api_tokens.count()
    warning = (f'This also removes {tokens} API token{"" if tokens == 1 else "s"}. '
               'The audit log keeps the account name.')
    return render(request, 'infra/account_delete.html', {
        'account': account, 'title': f'Remove account {account.get_username()}?', 'state': token,
        'warning': warning, 'conflict': conflict, 'submit': 'Remove account',
    }, status=status)
