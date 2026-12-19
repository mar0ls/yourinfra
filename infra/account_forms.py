import hashlib
import json

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import Q

from . import throttle, two_factor

User = get_user_model()
INFRA_PERMISSIONS = Permission.objects.none()  # replaced in __init__ so migrations can import this module
# The permissions the application actually checks. Timeline, observation and token
# permissions belong to /admin/ and Django internals and would only confuse this form.
MANAGED_CODENAMES = frozenset({
    'view_device', 'add_device', 'change_device', 'delete_device',
    'connect_device',
    'view_address', 'add_address', 'change_address', 'delete_address',
    'view_rack', 'add_rack', 'change_rack', 'delete_rack',
    'view_subnet', 'add_subnet', 'change_subnet', 'delete_subnet',
    'view_vlan', 'add_vlan', 'change_vlan', 'delete_vlan',
    'view_networkport', 'add_networkport', 'change_networkport', 'delete_networkport',
    'view_networklink', 'add_networklink', 'delete_networklink',
    'view_service', 'add_service', 'change_service', 'delete_service',
    'view_auditentry',
    'add_apitoken',
})


ACCOUNT_CODENAMES = frozenset({'view_user', 'add_user', 'change_user', 'delete_user'})


def managed_permissions():
    return (Permission.objects.filter(
        Q(content_type__app_label='infra', codename__in=MANAGED_CODENAMES)
        | Q(content_type__app_label='auth', content_type__model='user', codename__in=ACCOUNT_CODENAMES))
        .select_related('content_type').order_by('content_type__model', 'codename'))


def held_permission_ids(user):
    """Permissions given directly or through a group, whether or not the account is active."""
    held = {permission.pk for permission in user.user_permissions.all()}
    held.update(permission.pk for group in user.groups.all() for permission in group.permissions.all())
    return held


def permission_groups(permissions):
    """Permissions grouped by the record they apply to."""
    groups, by_model = [], {}
    for permission in permissions:
        model = permission.content_type.model_class()
        label = model._meta.verbose_name_plural if model else permission.content_type.name
        group = by_model.get(permission.content_type_id)
        if group is None:
            group = {'label': label[:1].upper() + label[1:], 'permissions': []}
            by_model[permission.content_type_id] = group
            groups.append(group)
        group['permissions'].append(permission)
    return groups


def selected_permission_ids(form):
    """The checked permissions on a bound or unbound form, as strings."""
    if form.is_bound:
        return {str(value) for value in (form['permissions'].value() or [])}
    initial = form.fields['permissions'].initial
    if hasattr(initial, 'values_list'):
        return {str(pk) for pk in initial.values_list('pk', flat=True)}
    return {str(value) for value in (initial or [])}


def account_token(account):
    return hashlib.sha256(json.dumps(
        [account.pk, account.get_username(), account.is_active, account.is_superuser]).encode()).hexdigest()


class AccountForm(forms.ModelForm):
    password1 = forms.CharField(label='Password', required=False, strip=False, widget=forms.PasswordInput)
    password2 = forms.CharField(label='Confirm password', required=False, strip=False, widget=forms.PasswordInput)
    permissions = forms.ModelMultipleChoiceField(
        queryset=INFRA_PERMISSIONS, label='Permissions', required=False,
        widget=forms.CheckboxSelectMultiple)
    is_staff = forms.BooleanField(label='May open Django administration', required=False)
    is_superuser = forms.BooleanField(label='Administrator (all permissions)', required=False)

    class Meta:
        model = User
        fields = ('username', 'first_name', 'last_name', 'email', 'is_active')

    def __init__(self, *args, actor, **kwargs):
        self.actor = actor
        super().__init__(*args, label_suffix='', **kwargs)
        offered = managed_permissions()
        if not actor.is_superuser:
            offered = offered.filter(pk__in=held_permission_ids(actor))  # nobody hands out more than they have
        self.fields['permissions'].queryset = offered
        self.password_changed = False
        if not actor.is_superuser:
            # Giving these away is reserved for administrators; the view already
            # refuses to open a superuser account for anyone else.
            self.fields.pop('is_staff')
            self.fields.pop('is_superuser')
        if self.instance.pk and self.instance.pk != actor.pk and two_factor.enabled(self.instance):
            self.fields['reset_two_factor'] = forms.BooleanField(
                label='Turn off two-factor sign-in', required=False,
                help_text='For an account that has lost its authenticator and recovery codes.')
        if self.instance.pk:
            self.fields['permissions'].initial = self.instance.user_permissions.filter(pk__in=offered)
        else:
            self.fields['is_active'].initial = True
            self.fields['password1'].required = self.fields['password2'].required = True

    def clean(self):
        data = super().clean()
        password1, password2 = data.get('password1') or '', data.get('password2') or ''
        if (password1 or password2) and self.instance.pk == self.actor.pk:
            # That page asks for the current password; an unattended session must not be enough.
            self.add_error('password1', 'Change your own password under "Change password".')
        elif password1 or password2:
            if password1 != password2:
                self.add_error('password2', 'The passwords do not match.')
            else:
                try:
                    validate_password(password1, self.instance)
                except ValidationError as exc:
                    self.add_error('password1', list(exc.messages))
        if self.instance.pk == self.actor.pk and data.get('is_active') is False:
            self.add_error('is_active', 'You cannot deactivate your own account.')
        if self.instance.pk and self.instance.is_superuser and self.instance.is_active:
            still_admin = (data.get('is_superuser', True) and bool(data.get('is_active')))
            if not still_admin and not User.objects.filter(
                    is_superuser=True, is_active=True).exclude(pk=self.instance.pk).exists():
                self.add_error('is_active', 'At least one active administrator must remain.')
        return data

    def summary(self, permissions_changed):
        """What an edit changed, for the audit log; never the values of secrets."""
        parts = []
        if 'is_active' in self.changed_data:
            parts.append('enabled' if self.cleaned_data['is_active'] else 'disabled')
        if self.password_changed:
            parts.append('new password')
        if permissions_changed:
            parts.append('permissions')
        if {'is_staff', 'is_superuser'} & set(self.changed_data):
            parts.append('administrator access')
        if {'username', 'first_name', 'last_name', 'email'} & set(self.changed_data):
            parts.append('details')
        return ', '.join(parts)

    def save(self, commit=True):
        account = super().save(commit=False)
        password = self.cleaned_data.get('password1')
        if password:
            account.set_password(password)
            self.password_changed = True
        if 'is_staff' in self.fields:
            account.is_staff = self.cleaned_data['is_staff']
        if 'is_superuser' in self.fields:
            account.is_superuser = self.cleaned_data['is_superuser']
        if commit:
            account.save()
            selected = self.cleaned_data['permissions']
            account.user_permissions.remove(*account.user_permissions.filter(
                pk__in=self.fields['permissions'].queryset))
            account.user_permissions.add(*selected)
            if self.cleaned_data.get('reset_two_factor'):
                two_factor.disable(account)
            if password:
                throttle.unlock(account.get_username())
        return account
