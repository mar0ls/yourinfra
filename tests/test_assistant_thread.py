from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Device


class AssistantThreadHistory(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)
        Device.objects.create(asset_id='LAB-01', name='Test router')

    def test_a_question_is_remembered_on_the_very_next_fresh_get_simulating_a_refresh(self):
        self.client.post('/assistant/', {'question': 'search LAB-01'})
        refreshed = self.client.get('/assistant/')  # a brand new request, like hitting F5
        self.assertContains(refreshed, 'search LAB-01')
        self.assertContains(refreshed, 'Found 1 device')

    def test_two_questions_both_persist_in_chronological_order(self):
        self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.client.post('/assistant/', {'question': 'status'})
        response = self.client.get('/assistant/')
        content = response.content.decode()
        self.assertLess(content.index('search LAB-01'), content.index('>status<'))

    def test_an_error_turn_is_logged_too_not_silently_dropped(self):
        self.client.post('/assistant/', {'question': 'something completely unintelligible???'})
        response = self.client.get('/assistant/')
        self.assertContains(response, 'Error:')

    def test_clearing_history_empties_it_for_the_next_request(self):
        self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.client.post('/assistant/', {'clear_history': '1'})
        response = self.client.get('/assistant/')
        self.assertNotContains(response, 'search LAB-01')
        self.assertNotContains(response, 'assistant-thread')

    def test_clear_in_panel_mode_returns_the_bare_fragment_not_the_full_page(self):
        response = self.client.post('/assistant/', {'clear_history': '1', 'panel': '1'})
        self.assertNotContains(response, '<!doctype html>')

    def test_history_is_capped_so_it_cannot_grow_without_bound(self):
        for i in range(30):
            self.client.post('/assistant/', {'question': f'search LAB-0{i % 10}'})
        self.assertEqual(len(self.client.session['assistant_thread']), 20)

    def test_a_bare_page_load_with_no_questions_asked_shows_no_history_section(self):
        response = self.client.get('/assistant/')
        self.assertNotContains(response, 'assistant-thread')

    def test_resubmitting_the_identical_last_question_does_not_duplicate_the_entry(self):
        # A browser reload after a POST resubmits the form; this must not double the history.
        self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.assertEqual(len(self.client.session['assistant_thread']), 1)

    def test_asking_the_same_question_again_later_after_something_else_does_add_a_new_entry(self):
        self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.client.post('/assistant/', {'question': 'status'})
        self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.assertEqual(len(self.client.session['assistant_thread']), 3)
