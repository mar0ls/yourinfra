from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import TestCase

from infra.assistant import agent_config, model_config
from infra.crypto import unseal
from infra.models import AssistantSettings, AuditEntry, Conversation, Device

PASSWORD = 'long-enough-password'
URL = '/assistant/settings/'
ENV = {'YOURINFRA_AI': 'off', 'YOURINFRA_ALLOW_CLOUD': ''}


def values(**changes):
    return {'provider': 'vllm', 'model': 'm', 'url': 'http://127.0.0.1:8000/v1', 'new_token': 'secret-token',
            'agent': 'on', 'vision_model': '', 'password': PASSWORD, 'action': 'save', **changes}


@patch.dict('os.environ', ENV)
class SettingsPageTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.org', PASSWORD)
        self.client.force_login(self.admin)

    def test_saved_settings_override_the_environment(self):
        self.assertIsNone(agent_config())
        self.assertEqual(self.client.post(URL, values()).status_code, 302)
        self.assertEqual(agent_config(), ('vllm', 'm', 'http://127.0.0.1:8000/v1/chat/completions', 'secret-token'))
        saved = AssistantSettings.objects.get()
        self.assertNotIn('secret-token', saved.token)
        self.assertEqual(unseal(saved.token), 'secret-token')

    def test_the_change_is_audited_without_the_token(self):
        self.client.post(URL, values())
        entry = AuditEntry.objects.get(kind='assistant settings')
        self.assertEqual(entry.actor_name, 'admin')
        self.assertNotIn('secret', entry.label)

    def test_a_stored_token_is_not_shown_and_not_sent_to_another_server(self):
        self.client.post(URL, values())
        self.assertNotContains(self.client.get(URL), 'secret-token')
        self.client.post(URL, values(new_token=''))
        self.assertEqual(model_config()[3], 'secret-token')
        self.client.post(URL, values(new_token='', url='http://127.0.0.2:8000'))
        self.assertEqual(model_config()[3], '')

    def test_the_password_is_required(self):
        response = self.client.post(URL, values(password='wrong'))
        self.assertContains(response, 'The password is not correct.', status_code=400)
        self.assertFalse(AssistantSettings.objects.exists())

    def test_an_internet_address_needs_the_cloud_opt_in(self):
        response = self.client.post(URL, values(url='http://8.8.8.8:8000'))
        self.assertContains(response, 'YOURINFRA_ALLOW_CLOUD', status_code=400)
        with patch.dict('os.environ', {'YOURINFRA_ALLOW_CLOUD': '1'}):
            self.assertEqual(self.client.post(URL, values(url='http://8.8.8.8:8000')).status_code, 302)

    def test_openai_cannot_be_enabled_from_the_page_alone(self):
        response = self.client.post(URL, values(provider='openai'))
        self.assertContains(response, 'OPENAI_API_KEY', status_code=400)

    def test_testing_the_connection_saves_nothing(self):
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"ok": true}'}}]}
        with patch('infra.assistant.request_json', return_value=answer):
            self.assertContains(self.client.post(URL, values(action='test')), 'The model m answered.')
        self.assertFalse(AssistantSettings.objects.exists())

    def test_reset_returns_to_the_environment(self):
        self.client.post(URL, values())
        self.client.post(URL, values(action='reset'))
        self.assertFalse(AssistantSettings.objects.exists())
        self.assertIsNone(model_config())

    def test_only_administrators_may_open_it(self):
        self.client.force_login(User.objects.create_user('staff', is_staff=True))
        self.assertEqual(self.client.get(URL).status_code, 403)
        self.assertEqual(self.client.post(URL, values()).status_code, 403)


@patch.dict('os.environ', ENV)
class ConversationTests(TestCase):
    def setUp(self):
        self.user = self.operator('one')
        self.client.force_login(self.user)
        Device.objects.create(asset_id='LAB-01', name='Test router')

    def operator(self, name):
        user = User.objects.create_user(name)
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        return user

    def ask(self, question):
        return self.client.post('/assistant/', {'question': question})

    def test_a_new_conversation_keeps_the_old_one(self):
        self.ask('search LAB-01')
        self.client.post('/assistant/', {'new_conversation': '1'})
        self.ask('status')
        self.assertEqual(Conversation.objects.filter(user=self.user).count(), 2)

    def test_one_conversation_can_be_opened_and_deleted(self):
        self.ask('search LAB-01')
        first = Conversation.objects.get()
        self.client.post('/assistant/', {'new_conversation': '1'})
        self.ask('status')
        self.assertContains(self.client.post('/assistant/', {'open_conversation': first.pk}), 'Found 1 device')
        self.client.post('/assistant/', {'delete_conversation': first.pk})
        self.assertEqual([item.title for item in Conversation.objects.all()], ['status'])

    def test_another_account_cannot_reach_a_conversation(self):
        self.ask('search LAB-01')
        theirs = Conversation.objects.get()
        self.client.force_login(self.operator('two'))
        response = self.client.post('/assistant/', {'open_conversation': theirs.pk})
        self.assertNotContains(response, 'search LAB-01')
        self.client.post('/assistant/', {'delete_conversation': theirs.pk})
        self.client.post('/assistant/', {'clear_history': '1'})
        self.client.post('/assistant/', {'question': 'status', 'conversation': theirs.pk})
        theirs.refresh_from_db()
        self.assertEqual(len(theirs.turns), 1)

    def test_old_conversations_are_dropped(self):
        for number in range(22):
            self.client.post('/assistant/', {'new_conversation': '1'})
            self.ask(f'search {number}')
        self.assertEqual(Conversation.objects.count(), 20)

    def test_managing_conversations_is_not_counted_as_asking(self):
        with self.settings(ASSISTANT_RATE_LIMIT=1):
            self.ask('status')
            self.assertEqual(self.client.post('/assistant/', {'new_conversation': '1'}).status_code, 200)
            self.assertEqual(self.ask('status').status_code, 429)
