import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from threading import Thread
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from infra.models import Device, Rack, Service


class Availability(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='infra', codename__in=('view_device', 'view_service'),
        ))
        self.client.force_login(self.user)

    def test_imported_failure_is_visible_and_filterable(self):
        rack = Rack.objects.create(name='A', location='Lab north')
        router = Device.objects.create(asset_id='LAB-01', name='Router Lab', rack=rack, start_u=1)
        switch = Device.objects.create(asset_id='LAB-02', name='Switch Lab', location='Office')
        Service.objects.create(device=router, name='Test DNS', uptime_id=41)
        Service.objects.create(device=switch, name='Test HTTP', uptime_id=42)
        now = timezone.now().isoformat()
        payload = [
            {'monitor': {'id': ident, 'enabled': True}, 'phase': phase,
             'current': {'timestamp': now, 'up': phase == 'up', 'latency_ms': 17}}
            for ident, phase in ((41, 'down'), (42, 'up'))
        ]
        requests = []

        class StatusHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200 if len(requests) == 1 else 503)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, format, *args):
                pass

        with HTTPServer(('127.0.0.1', 0), StatusHandler) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                with patch.dict('os.environ', {'YOURINFRA_UPTIME_URL': f'http://127.0.0.1:{server.server_port}',
                                               'YOURINFRA_UPTIME_TOKEN': ''}):
                    call_command('sync_uptime', stdout=StringIO())
                    with self.assertRaises(CommandError):
                        call_command('sync_uptime', stdout=StringIO())
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(requests, ['/api/status', '/api/status'])
        response = self.client.get('/availability/', {'location': 'Lab north', 'state': 'down'})
        self.assertContains(response, 'Test DNS')
        self.assertContains(response, 'Sync failed')
        self.assertContains(response, f'/devices/{router.pk}/')
        self.assertNotContains(response, 'Test HTTP')
        self.assertNotContains(self.client.get('/availability/', {'device': 'LAB-02', 'state': 'down'}), 'Test DNS')

    def test_availability_requires_service_permission(self):
        self.user.user_permissions.remove(Permission.objects.get(content_type__app_label='infra', codename='view_service'))
        self.assertEqual(self.client.get('/availability/').status_code, 403)

    def test_unknown_state_filter_is_rejected(self):
        self.assertContains(self.client.get('/availability/', {'state': 'invalid'}), 'Unknown service state', status_code=400)


class UntrustedSamples(TestCase):
    def setUp(self):
        from infra.models import Device, Service
        Service.objects.create(device=Device.objects.create(asset_id='A', name='A'), name='web', uptime_id=1)

    def snapshot(self, **current):
        sample = {'timestamp': '2026-01-01T00:00:00Z', 'up': True, 'latency_ms': 1, **current}
        return [{'monitor': {'id': 1, 'enabled': True}, 'phase': 'up', 'current': sample}]

    def test_future_and_out_of_range_samples_are_rejected_as_invalid(self):
        from infra.uptime import apply_snapshot
        for current in ({'timestamp': '2999-01-01T00:00:00Z'}, {'latency_ms': 10 ** 400},
                        {'latency_ms': float('inf')}, {'latency_ms': float('nan')}, {'latency_ms': -1}):
            with self.subTest(current=str(current)[:60]), self.assertRaises(ValueError):
                apply_snapshot(self.snapshot(**current))

    def test_deeply_nested_json_is_an_invalid_response(self):
        from io import BytesIO
        from unittest.mock import patch

        from infra.transport import request_json
        body = BytesIO(b'[' * 200_000)
        with patch('infra.transport.build_opener') as opener, self.assertRaises(ValueError):
            opener.return_value.open.return_value.__enter__.return_value = body
            request_json('http://monitor.invalid/api/status')
