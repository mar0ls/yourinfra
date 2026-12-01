from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from infra.models import Change, Device, Observation, Service


class DeviceTimeline(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='infra', codename__in=('view_device', 'view_service'),
        ))
        self.client.force_login(self.user)
        self.device = Device.objects.create(asset_id='LAB-01', name='Router Lab')
        self.service = Service.objects.create(device=self.device, name='Test DNS', uptime_id=901)

    def observe(self, when, up):
        Observation.objects.create(service=self.service, timestamp=when, up=up, latency_ms=12.0)

    def test_merges_change_and_service_transitions_newest_first(self):
        now = timezone.now()
        self.observe(now - timedelta(minutes=60), True)
        self.observe(now - timedelta(minutes=50), True)   # repeats 'up': no event
        self.observe(now - timedelta(minutes=40), False)  # transition up -> down
        self.observe(now - timedelta(minutes=30), False)  # repeats 'down': no event
        self.observe(now - timedelta(minutes=20), True)   # transition down -> up
        change = Change.objects.create(device=self.device, actor=self.user, before='Lab A U1', after='Lab B U2')
        self.observe(change.timestamp + timedelta(seconds=5), False)  # transition up -> down, after the change

        response = self.client.get(f'/devices/{self.device.pk}/timeline/')
        self.assertEqual(response.status_code, 200)
        events = response.context['events']
        self.assertEqual([e['kind'] for e in events], ['transition', 'change', 'transition', 'transition'])
        self.assertEqual([e.get('up') for e in events if e['kind'] == 'transition'], [False, True, False])
        self.assertEqual(events[1]['before'], 'Lab A U1')
        self.assertEqual(events[1]['after'], 'Lab B U2')
        # Newest event first, oldest last, chronologically consistent across kinds.
        timestamps = [e['timestamp'] for e in events]
        self.assertEqual(timestamps, sorted(timestamps, reverse=True))
        self.assertContains(response, 'Test DNS')
        self.assertContains(response, 'Lab A U1')

    def test_hides_service_transitions_without_service_permission_but_keeps_changes(self):
        self.observe(timezone.now() - timedelta(minutes=10), False)
        Change.objects.create(device=self.device, actor=self.user, before='Lab A U1', after='Lab B U2')
        self.user.user_permissions.remove(Permission.objects.get(content_type__app_label='infra', codename='view_service'))

        response = self.client.get(f'/devices/{self.device.pk}/timeline/')
        self.assertEqual(response.status_code, 200)
        events = response.context['events']
        self.assertEqual([e['kind'] for e in events], ['change'])
        self.assertContains(response, 'Lab A U1')
        self.assertContains(response, 'do not have permission')

    def test_timeline_requires_authentication(self):
        self.client.logout()
        self.assertEqual(self.client.get(f'/devices/{self.device.pk}/timeline/').status_code, 302)
