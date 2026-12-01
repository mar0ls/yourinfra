from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.utils import timezone

from infra.models import Address, Change, Device, Observation, Rack, Service


class Flow(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.device = Device.objects.create(name='Dell R440', asset_id='LAB-01', service_tag='ABC1234', rack=self.rack, start_u=2)

    def test_dashboard_requires_authentication(self):
        self.client.logout()
        self.assertEqual(self.client.get('/').status_code, 302)

    def test_non_staff_can_log_in(self):
        self.client.logout()
        self.user.set_password('only-in-test-local-123')
        self.user.save()
        response = self.client.post('/login/', {'username': self.user.username, 'password': 'only-in-test-local-123'}, follow=True)
        self.assertContains(response, 'Infrastructure overview')

    def test_rack_collision_rejected_without_a_write(self):
        Device.objects.create(name='Occupied', asset_id='LAB-04', rack=self.rack, start_u=7)
        reply = self.client.post('/assistant/', {'question': f'move LAB-01 #{self.rack.pk} U7'})
        self.assertContains(reply, 'Collides', status_code=400)
        self.device.refresh_from_db()
        self.assertEqual(self.device.start_u, 2)

    def test_lookup_naturally_shows_service_tag_and_services(self):
        Service.objects.create(device=self.device, name='Production API', uptime_id=42)
        Address.objects.create(device=self.device, ip='192.0.2.81')
        other = Device.objects.create(name='Switch', asset_id='LAB-02')
        Service.objects.create(device=other, name='Unrelated service', uptime_id=43)
        reply = self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.assertContains(reply, 'ABC1234')
        self.assertContains(reply, '192.0.2.81')
        self.assertContains(reply, 'Production API')
        self.assertNotContains(reply, 'Unrelated service')

    def test_lookup_only_shows_services_with_permission(self):
        Service.objects.create(device=self.device, name='Production API', uptime_id=42)
        self.user.user_permissions.remove(Permission.objects.get(codename='view_service', content_type__app_label='infra'))
        reply = self.client.post('/assistant/', {'question': 'search LAB-01'})
        self.assertContains(reply, 'Dell R440')
        self.assertNotContains(reply, 'Production API')

    def test_non_staff_can_log_out_but_get_cannot_log_out(self):
        self.assertEqual(self.client.get('/logout/').status_code, 405)
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertRedirects(self.client.post('/logout/'), '/login/')
        self.assertRedirects(self.client.get('/'), '/login/?next=/')

    def test_logout_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post('/logout/').status_code, 403)
        self.assertEqual(client.get('/').status_code, 200)

    def test_outage_is_not_hidden_by_the_display_limit(self):
        Service.objects.bulk_create([
            Service(device=self.device, name=f'A healthy {i:03d}', uptime_id=i, phase='up', last_seen=timezone.now())
            for i in range(1, 101)
        ])
        Service.objects.create(device=self.device, name='Z failing', uptime_id=101, phase='down', last_seen=timezone.now())
        reply = self.client.post('/assistant/', {'question': 'status'})
        self.assertContains(reply, 'Z failing')
        self.assertContains(reply, 'Showing the first 100')
        self.assertNotContains(reply, 'A healthy 100')

    def test_assistant_lookup_and_confirm_move(self):
        self.assertContains(self.client.post('/assistant/', {'question': 'search ABC1234'}), 'Dell R440')
        reply = self.client.post('/assistant/', {'question': f'move LAB-01 #{self.rack.pk} U7'})
        self.assertContains(reply, 'Approve move')
        token = reply.context['approval']
        self.device.refresh_from_db()
        self.assertEqual(self.device.start_u, 2)
        self.assertEqual(self.client.post('/assistant/apply/', {'approval': token}).status_code, 302)
        self.device.refresh_from_db()
        self.assertEqual(self.device.start_u, 7)
        self.assertEqual(Change.objects.count(), 1)
        self.assertContains(self.client.post('/assistant/apply/', {'approval': token}), 'has changed', status_code=409)

    def test_monitor_results_are_linked_and_idempotent(self):
        from infra.uptime import apply_snapshot
        service = Service.objects.create(device=self.device, name='HTTPS', uptime_id=42)
        sample = {'timestamp': timezone.now().isoformat(), 'up': False, 'latency_ms': 19}
        snapshot = [{'monitor': {'id': 42, 'enabled': True}, 'phase': 'pending', 'current': sample, 'history': [sample]}]
        apply_snapshot(snapshot)
        apply_snapshot(snapshot)
        self.assertEqual(Observation.objects.count(), 1)
        self.assertContains(self.client.get('/'), 'state-pending')
        self.assertContains(self.client.get('/'), 'Pending')  # display label, not the raw internal slug
        self.assertContains(self.client.post('/assistant/', {'question': 'status'}), service.name)

    def test_csv_preview_and_duplicate_import(self):
        csv = b'asset_id,name,ip\nLAB-02,Switch,192.0.2.8\n'
        preview = self.client.post('/import/', {'csv': BytesIO(csv)})
        self.assertContains(preview, 'LAB-02')
        self.assertFalse(Device.objects.filter(asset_id='LAB-02').exists())
        for _ in range(2):
            self.assertEqual(self.client.post('/import/', {'approval': preview.context['approval']}).status_code, 302)
        self.assertEqual(Device.objects.get(asset_id='LAB-02').addresses.count(), 1)

    @patch('infra.assistant.request_json')
    def test_provider_only_receives_question_and_returns_typed_action(self, wire):
        from infra.assistant import model_action
        wire.return_value = {'message': {'content': '{"action":"lookup","query":"ABC1234"}'}, 'done_reason': 'stop'}
        with patch.dict('os.environ', {'YOURINFRA_AI': 'ollama', 'YOURINFRA_MODEL': 'configured:test'}):
            self.assertEqual(model_action('Find ABC1234'), {'action': 'lookup', 'query': 'ABC1234'})
        self.assertIn('Find ABC1234', str(wire.call_args))
        self.assertNotIn('Dell R440', str(wire.call_args))
