from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Device


class AssistantPanelMode(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)
        Device.objects.create(asset_id='LAB-01', name='Test router')

    def test_full_page_still_renders_the_app_chrome(self):
        response = self.client.get('/assistant/')
        self.assertContains(response, '<nav aria-label="Main navigation">')
        self.assertContains(response, 'Infrastructure assistant')

    def test_panel_mode_renders_the_fragment_only_no_nav_or_doctype(self):
        response = self.client.get('/assistant/', {'panel': '1'})
        self.assertContains(response, 'Infrastructure assistant')
        self.assertNotContains(response, '<nav aria-label="Main navigation">')
        self.assertNotContains(response, '<!doctype html>')

    def test_panel_mode_post_also_returns_the_bare_fragment(self):
        response = self.client.post('/assistant/', {'question': 'search LAB-01', 'panel': '1'})
        self.assertContains(response, 'Test router')
        self.assertNotContains(response, '<!doctype html>')

    def test_panel_mode_thread_the_hidden_flag_through_the_composer_form_so_followups_stay_in_the_dock(self):
        response = self.client.get('/assistant/', {'panel': '1'})
        self.assertContains(response, '<input type="hidden" name="panel" value="1">')

    def test_full_page_composer_does_not_carry_the_panel_flag(self):
        response = self.client.get('/assistant/')
        self.assertNotContains(response, 'name="panel"')
