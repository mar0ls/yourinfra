from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import ApiToken, AuditEntry, Device

User = get_user_model()


def permission(app_label, codename):
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


def infra_permissions(*codenames):
    return Permission.objects.filter(content_type__app_label='infra', codename__in=codenames)


class AccountBase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='admin-password-123')
        self.operator = User.objects.create_user('operator', password='operator-password-123')
        self.client.force_login(self.admin)

    def account(self, username, **kwargs):
        return User.objects.create_user(username, password='account-password-123', **kwargs)


class AccountsPages(AccountBase):
    def test_the_list_needs_permission_to_view_accounts(self):
        self.client.get('/accounts/')
        self.client.logout()
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get('/accounts/').status_code, 403)
        self.operator.user_permissions.add(permission('auth', 'view_user'))
        self.assertEqual(self.client.get('/accounts/').status_code, 200)

    def test_creating_an_account_sets_its_permissions_and_is_audited(self):
        response = self.client.post('/accounts/add/', {
            'username': 'newcomer', 'first_name': 'New', 'last_name': 'Comer', 'email': 'new@example.com',
            'is_active': 'on', 'password1': 'very-secret-123', 'password2': 'very-secret-123',
            'permissions': [str(infra_permissions('view_device').get().pk)],
        })
        self.assertEqual(response.status_code, 302)
        account = User.objects.get(username='newcomer')
        self.assertTrue(account.check_password('very-secret-123'))
        self.assertTrue(account.has_perm('infra.view_device'))
        entry = AuditEntry.objects.get(kind='user', action='created')
        self.assertEqual(entry.actor_name, 'admin')
        self.assertEqual(entry.source, 'web')

    def test_a_new_account_needs_a_password(self):
        response = self.client.post('/accounts/add/', {'username': 'nobody'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username='nobody').exists())

    def test_the_form_hides_administrator_fields_from_non_administrators(self):
        manager = self.account('manager')
        manager.user_permissions.set([permission('auth', 'add_user'), permission('auth', 'change_user')])
        self.client.force_login(manager)
        response = self.client.get('/accounts/add/')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Administrator (all permissions)')
        self.assertNotContains(response, 'May open Django administration')

    def test_a_non_administrator_cannot_open_a_superuser_account(self):
        manager = self.account('manager')
        manager.user_permissions.set([permission('auth', 'change_user')])
        self.client.force_login(manager)
        self.assertEqual(self.client.get(f'/accounts/{self.admin.pk}/edit/').status_code, 403)

    def test_the_edit_form_marks_the_permissions_the_account_has(self):
        account = self.account('worker')
        account.user_permissions.add(infra_permissions('view_device').get())
        response = self.client.get(f'/accounts/{account.pk}/edit/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Can view device')
        self.assertContains(response, 'checked')
        self.assertContains(response, 'Can add API token')  # lets the account create its own tokens
        self.assertNotContains(response, 'Can change API token')
        self.assertNotContains(response, 'Can add observation')

    def test_permissions_the_form_does_not_manage_are_left_alone(self):
        account = self.account('worker')
        hidden = Permission.objects.get(content_type__app_label='infra', codename='view_change')
        account.user_permissions.add(hidden)
        response = self.client.post(f'/accounts/{account.pk}/edit/', {'username': 'worker', 'is_active': 'on'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(account.user_permissions.filter(pk=hidden.pk).exists())

    def test_editing_permissions_is_audited(self):
        account = self.account('worker')
        response = self.client.post(f'/accounts/{account.pk}/edit/', {
            'username': 'worker', 'is_active': 'on',
            'permissions': [str(infra_permissions('view_device').get().pk)],
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(account.user_permissions.filter(codename='view_device').exists())
        self.assertEqual(AuditEntry.objects.get(kind='user', action='changed').actor_name, 'admin')

    def test_an_administrator_cannot_deactivate_the_last_administrator(self):
        response = self.client.post(f'/accounts/{self.admin.pk}/edit/', {
            'username': 'admin', 'is_superuser': 'on', 'is_staff': 'on',
        })
        self.assertEqual(response.status_code, 400)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertTrue(self.admin.is_superuser)

    def test_an_administrator_cannot_deactivate_themselves(self):
        second = User.objects.create_superuser('second', password='second-password-123')
        response = self.client.post(f'/accounts/{self.admin.pk}/edit/', {
            'username': 'admin', 'is_superuser': 'on', 'is_staff': 'on',
        })
        self.assertEqual(response.status_code, 400)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertTrue(second.is_active)

    def test_disabling_an_account_stops_its_api_token(self):
        account = self.account('worker')
        token = ApiToken.issue(account, name='ci')
        response = self.client.post(f'/accounts/{account.pk}/edit/', {'username': 'worker'})
        self.assertEqual(response.status_code, 302)
        account.refresh_from_db()
        self.assertFalse(account.is_active)
        response = self.client.get('/api/v1/devices/', HTTP_AUTHORIZATION=f'Token {token}')
        self.assertEqual(response.status_code, 401)

    def test_an_administrator_cannot_remove_their_own_account(self):
        response = self.client.post(f'/accounts/{self.admin.pk}/delete/', {'state': 'wrong'})
        self.assertEqual(response.status_code, 409)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_the_last_administrator_cannot_be_removed(self):
        page = self.client.get(f'/accounts/{self.admin.pk}/delete/')
        state = page.context['state']
        response = self.client.post(f'/accounts/{self.admin.pk}/delete/', {'state': state})
        self.assertEqual(response.status_code, 409)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_removing_an_account_removes_its_tokens_and_keeps_the_audit_entry(self):
        account = self.account('worker')
        ApiToken.issue(account, name='ci')
        page = self.client.get(f'/accounts/{account.pk}/delete/')
        response = self.client.post(f'/accounts/{account.pk}/delete/', {'state': page.context['state']})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=account.pk).exists())
        self.assertFalse(ApiToken.objects.exists())
        entry = AuditEntry.objects.get(kind='user', action='removed')
        self.assertEqual(entry.actor_name, 'admin')
        self.assertEqual(entry.label, 'worker')

    def test_a_non_administrator_cannot_remove_an_administrator(self):
        manager = self.account('manager')
        manager.user_permissions.set([permission('auth', 'delete_user')])
        self.client.force_login(manager)
        self.assertEqual(self.client.get(f'/accounts/{self.admin.pk}/delete/').status_code, 403)

    def test_a_plain_operator_cannot_add_or_change_accounts(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get('/accounts/add/').status_code, 403)
        self.assertEqual(self.client.get(f'/accounts/{self.operator.pk}/edit/').status_code, 403)


class AuditPages(AccountBase):
    def setUp(self):
        super().setUp()
        Device.objects.create(asset_id='LAB-01', name='Server')

    def test_the_audit_log_needs_its_permission(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get('/audit/').status_code, 403)
        self.operator.user_permissions.add(permission('infra', 'view_auditentry'))
        self.assertEqual(self.client.get('/audit/').status_code, 200)

    def test_entries_can_be_filtered_by_source_action_kind_and_text(self):
        AuditEntry.objects.create(actor_name='robot', source='api', action='created',
                                  kind='network port', object_id='1', label='eno1 on LAB-01')
        response = self.client.get('/audit/?source=api&action=created&kind=network+port&q=eno1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([entry.label for entry in response.context['page'].object_list], ['eno1 on LAB-01'])
        response = self.client.get('/audit/?source=web')
        self.assertEqual(list(response.context['page'].object_list), [])

    def test_the_audit_log_is_paginated(self):
        for index in range(60):
            AuditEntry.objects.create(source='command', action='changed', kind='device',
                                      object_id=str(index), label=f'Device {index}')
        response = self.client.get('/audit/')
        self.assertEqual(len(response.context['page'].object_list), 50)
        self.assertTrue(response.context['page'].has_next)

    def test_the_navigation_links_appear_only_with_permission(self):
        response = self.client.get('/')
        self.assertContains(response, 'Audit log')
        self.assertContains(response, 'Accounts')
        self.operator.user_permissions.add(permission('infra', 'view_device'))
        self.client.force_login(self.operator)
        response = self.client.get('/devices/')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '>Audit log<')
        self.assertNotContains(response, '>Accounts<')


class AccountManagerLimits(TestCase):
    """An account manager is not an administrator: nothing here may lead to more access than they have."""

    def setUp(self):
        self.manager = get_user_model().objects.create_user('manager', password='correct-password-123')
        self.manager.user_permissions.set(Permission.objects.filter(
            codename__in=('view_user', 'add_user', 'change_user', 'delete_user', 'view_device')))
        self.client.force_login(self.manager)

    def account(self, name, *codenames, **extra):
        account = get_user_model().objects.create_user(name, password='correct-password-123', **extra)
        account.user_permissions.set(Permission.objects.filter(codename__in=codenames))
        return account

    def post(self, account, permissions=(), **extra):
        data = {'username': account.username, 'is_active': 'on', 'permissions': [
            p.pk for p in Permission.objects.filter(codename__in=permissions)], **extra}
        return self.client.post(f'/accounts/{account.pk}/edit/', data)

    def test_permissions_the_manager_lacks_cannot_be_granted(self):
        response = self.post(self.manager, ['view_device', 'delete_device'])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(get_user_model().objects.get(pk=self.manager.pk).has_perm('infra.delete_device'))

    def test_only_held_permissions_are_offered(self):
        form = self.client.get('/accounts/add/').context['form']
        offered = {p.codename for p in form.fields['permissions'].queryset}
        self.assertEqual(offered, {'view_device', 'view_user', 'add_user', 'change_user', 'delete_user'})

    def test_a_staff_account_cannot_be_taken_over(self):
        helper = self.account('helper', is_staff=True)
        response = self.post(helper, password1='taken-over-phrase-91', password2='taken-over-phrase-91')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.post(f'/accounts/{helper.pk}/delete/').status_code, 403)
        helper.refresh_from_db()
        self.assertTrue(helper.check_password('correct-password-123'))

    def test_an_account_with_wider_access_is_out_of_reach_even_when_disabled_or_through_a_group(self):
        from django.contrib.auth.models import Group
        direct = self.account('direct', 'delete_device', is_active=False)
        member = self.account('member')
        group = Group.objects.create(name='removers')
        group.permissions.set(Permission.objects.filter(codename='delete_device'))
        member.groups.add(group)
        for account in (direct, member):
            with self.subTest(account=account.username):
                self.assertEqual(self.client.get(f'/accounts/{account.pk}/edit/').status_code, 403)
        listed = {row.username: row.editable for row in self.client.get('/accounts/').context['page'].object_list}
        self.assertEqual((listed['direct'], listed['member'], listed['manager']), (False, False, True))

    def test_a_narrower_account_can_still_be_managed(self):
        viewer = self.account('viewer', 'view_device')
        self.assertEqual(self.post(viewer, []).status_code, 302)
        self.assertFalse(get_user_model().objects.get(pk=viewer.pk).has_perm('infra.view_device'))

    def test_the_own_password_is_changed_only_where_the_current_one_is_asked(self):
        response = self.post(self.manager, ['view_user', 'add_user', 'change_user', 'delete_user', 'view_device'],
                             password1='another-long-phrase-58', password2='another-long-phrase-58')
        self.assertContains(response, 'under &quot;Change password&quot;', status_code=400)
        self.manager.refresh_from_db()
        self.assertTrue(self.manager.check_password('correct-password-123'))


class AccountList(TestCase):
    def test_an_administrator_is_shown_with_all_permissions(self):
        self.client.force_login(get_user_model().objects.create_superuser('root', password='correct-password-123'))
        self.assertContains(self.client.get('/accounts/'), '<td data-label="Permissions">All</td>', html=True)
