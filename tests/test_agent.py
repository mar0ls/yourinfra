import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.utils import timezone

from infra.models import Device, Observation, Service


def reply(**data):
    return {'message': {'content': json.dumps(data)}, 'done_reason': 'stop'}


@patch.dict('os.environ', {'YOURINFRA_AI': 'ollama', 'YOURINFRA_MODEL': 'fixture:test',
                           'YOURINFRA_AGENT': '1', 'YOURINFRA_AI_URL': 'http://127.0.0.1:11434'})
class DiagnosticAgent(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)
        device = Device.objects.create(asset_id='LAB-01', name='Test router', notes='Note not meant for the model')
        other = Device.objects.create(asset_id='LAB-02', name='Spare router')
        now = timezone.now()
        service = Service.objects.create(device=device, name='Test DNS', uptime_id=1, phase='down', last_seen=now)
        Service.objects.create(device=other, name='Other device service', uptime_id=2)
        for minutes, up in ((2, True), (1, False), (60 * 5, False)):
            Observation.objects.create(service=service, timestamp=now - timedelta(minutes=minutes), up=up, latency_ms=11)

    def ask(self, question='What happened on LAB-01 over the last hour?'):
        return self.client.post('/assistant/', {'mode': 'diagnostic', 'question': question})

    @patch('infra.assistant.request_json')
    def test_agent_reads_one_device_then_its_scoped_status_and_history(self, wire):
        wire.side_effect = [reply(action='find_device', query='LAB-01'), reply(action='read_history', hours=1)]
        result = self.ask()
        self.assertContains(result, 'Test router')
        self.assertContains(result, 'Test DNS')
        self.assertContains(result, 'Measurements: 2, failed: 1')
        self.assertContains(result, 'down')
        self.assertNotContains(result, 'Other device service')
        self.assertEqual(wire.call_count, 2)
        self.assertNotIn('Note not meant for the model', str(wire.call_args_list))
        self.assertNotIn('Test DNS', str(wire.call_args_list))

    @patch('infra.assistant.request_json')
    def test_agent_stops_when_device_is_ambiguous(self, wire):
        wire.return_value = reply(action='find_device', query='Router')
        self.assertContains(self.ask('What happened on Router over the last hour?'),
                            'Provide the exact identifier', status_code=400)
        wire.assert_called_once()

    @patch('infra.assistant.request_json')
    def test_agent_rejects_extra_arguments_for_another_device(self, wire):
        wire.side_effect = [reply(action='find_device', query='LAB-01'),
                            reply(action='read_history', hours=1, query='LAB-02')]
        response = self.ask()
        self.assertContains(response, 'Diagnostics failed', status_code=400)
        self.assertNotContains(response, 'Other device service', status_code=400)

    @patch('infra.assistant.request_json')
    def test_agent_checks_service_permission_before_contacting_model(self, wire):
        self.user.user_permissions.remove(Permission.objects.get(content_type__app_label='infra', codename='view_service'))
        self.assertEqual(self.ask().status_code, 403)
        wire.assert_not_called()

    @patch.dict('os.environ', {'YOURINFRA_AI_URL': 'http://192.0.2.5:11434'})
    @patch('infra.assistant.request_json')
    def test_agent_does_not_send_questions_to_a_non_loopback_model(self, wire):
        self.assertContains(self.ask(), 'Local diagnostics are disabled', status_code=400)
        wire.assert_not_called()

    def report(self, wire):
        wire.side_effect = [reply(action='find_device', query='LAB-01'), reply(action='read_history', hours=1)]
        response = self.ask()
        self.assertContains(response, 'Ask about this window')
        wire.reset_mock(side_effect=True)
        return response.context['diagnostic_followup']

    @patch('infra.assistant.request_json')
    def test_followup_reads_the_same_device_without_a_new_lookup(self, wire):
        token = self.report(wire)
        wire.return_value = reply(action='read_history', hours=24)
        response = self.client.post('/assistant/', {'followup': token, 'question': 'And over the last day?'})
        self.assertContains(response, 'Test router')
        self.assertContains(response, 'Measurements: 3, failed: 2')
        self.assertNotContains(response, 'Other device service')
        wire.assert_called_once()
        self.assertNotIn('LAB-01', str(wire.call_args))

    @patch('infra.assistant.request_json')
    def test_followup_cannot_be_used_in_another_session(self, wire):
        token = self.report(wire)
        other_session = Client()
        other_session.force_login(self.user)
        response = other_session.post('/assistant/', {'followup': token, 'question': 'And over the last day?'})
        self.assertContains(response, 'Start a new diagnostic', status_code=409)
        wire.assert_not_called()

    @patch('infra.assistant.request_json')
    def test_followup_rejects_changed_device(self, wire):
        token = self.report(wire)
        device = Device.objects.get(asset_id='LAB-01')
        device.name = 'Assignment changed'
        device.save()
        response = self.client.post('/assistant/', {'followup': token, 'question': 'And over the last day?'})
        self.assertContains(response, 'Start a new diagnostic', status_code=409)
        wire.assert_not_called()

    @patch('infra.assistant.request_json')
    def test_followup_rechecks_permissions(self, wire):
        token = self.report(wire)
        self.user.user_permissions.remove(Permission.objects.get(content_type__app_label='infra', codename='view_service'))
        response = self.client.post('/assistant/', {'followup': token, 'question': 'And over the last day?'})
        self.assertEqual(response.status_code, 403)
        wire.assert_not_called()
