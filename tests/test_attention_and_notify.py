import io
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from infra.models import Address, Device, NetworkLink, NetworkPort, Rack


def grant(user, *codenames):
    user.user_permissions.set(Permission.objects.filter(
        content_type__app_label='infra', codename__in=codenames))
    return user


class AttentionDashboard(TestCase):
    def setUp(self):
        self.user = grant(get_user_model().objects.create_user('agent', password='whatever-123'),
                          *Permission.objects.filter(content_type__app_label='infra')
                          .values_list('codename', flat=True))
        self.client.force_login(self.user)
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.located = Device.objects.create(asset_id='LOC-01', name='Located', location='Shelf')
        self.unlocated = Device.objects.create(asset_id='NO-LOC', name='No location')
        self.racked = Device.objects.create(asset_id='RACK-01', name='Racked', rack=self.rack,
                                            start_u=1, height_u=1)
        self.unconnected = NetworkPort.objects.create(device=self.unlocated, name='eno1')
        self.no_ports = Device.objects.create(asset_id='NO-PORTS', name='No ports', location='Shelf')
        left = NetworkPort.objects.create(device=self.located, name='eno1')
        right = NetworkPort.objects.create(device=self.racked, name='eno1')
        NetworkLink.objects.create(port_a=left, port_b=right)
        today = timezone.now().date()
        self.unlocated.warranty_until = today - timedelta(days=1)
        self.unlocated.save()
        self.located.warranty_until = today + timedelta(days=10)
        self.located.save()
        Address.objects.create(device=self.located, ip='192.0.2.1')
        Address.objects.create(device=self.racked, ip='192.0.2.1')

    def test_the_overview_counts_and_links_the_new_attention_items(self):
        response = self.client.get('/')
        self.assertEqual(response.context['unlocated_count'], 1)
        self.assertEqual(response.context['unconnected_count'], 1)
        self.assertEqual(response.context['expired_count'], 1)
        self.assertEqual(response.context['expiring_count'], 1)
        self.assertContains(response, '?missing=location')
        self.assertContains(response, '?cabling=unconnected')
        self.assertContains(response, 'No location')

    def test_the_cabling_item_needs_permission_to_view_ports(self):
        viewer = grant(get_user_model().objects.create_user('viewer', password='whatever-123'),
                       'view_device')
        self.client.force_login(viewer)
        response = self.client.get('/')
        self.assertEqual(response.context['unconnected_count'], 0)
        self.assertNotContains(response, '?cabling=unconnected')

    def test_the_device_list_filters_by_missing_location(self):
        response = self.client.get('/devices/?missing=location')
        rows = list(response.context['page'].object_list)
        self.assertEqual([device.asset_id for device in rows], ['NO-LOC'])

    def test_the_device_list_filters_by_uncabled_ports(self):
        response = self.client.get('/devices/?cabling=unconnected')
        rows = list(response.context['page'].object_list)
        self.assertEqual([device.asset_id for device in rows], ['NO-LOC'])

    def test_a_device_without_ports_is_not_a_cabling_problem(self):
        response = self.client.get('/devices/?cabling=unconnected')
        self.assertNotIn('NO-PORTS', [device.asset_id for device in response.context['page'].object_list])

    def test_the_cabling_filter_is_ignored_without_permission(self):
        viewer = grant(get_user_model().objects.create_user('viewer', password='whatever-123'),
                       'view_device')
        self.client.force_login(viewer)
        response = self.client.get('/devices/?cabling=unconnected')
        self.assertEqual(response.context['filters']['cabling'], '')
        self.assertEqual(len(response.context['page'].object_list), 4)


class NotifyAttention(TestCase):
    def setUp(self):
        self.folder_device = Device.objects.create(asset_id='NO-LOC', name='No location')
        NetworkPort.objects.create(device=self.folder_device, name='eno1')

    def run_command(self, **options):
        stdout = io.StringIO()
        call_command('notify_attention', stdout=stdout, **options)
        return stdout.getvalue()

    @override_settings(YOURINFRA_NTFY_URL='', YOURINFRA_NOTIFY_EMAIL_TO='', EMAIL_HOST='')
    def test_preview_prints_the_digest_and_makes_no_network_call(self):
        with patch('infra.notify.send_ntfy') as ntfy, patch('infra.notify.send_email') as email:
            text = self.run_command()
        ntfy.assert_not_called()
        email.assert_not_called()
        self.assertIn('YourInfra needs attention:', text)
        self.assertIn('- Devices without a location: 1', text)
        self.assertIn('- Ports without a cable: 1', text)
        self.assertIn('No channel is configured', text)

    @override_settings(YOURINFRA_NTFY_URL='https://ntfy.example/yourinfra',
                       YOURINFRA_NTFY_TOKEN='secret-token',
                       YOURINFRA_PUBLIC_URL='https://inventory.example')
    def test_sending_posts_the_digest_to_ntfy_with_the_token_but_not_in_the_text(self):
        with patch('infra.notify.send_ntfy') as ntfy:
            text = self.run_command(send=True)
        self.assertEqual(ntfy.call_count, 1)
        url, token, message = ntfy.call_args[0]
        self.assertEqual(url, 'https://ntfy.example/yourinfra')
        self.assertEqual(token, 'secret-token')
        self.assertIn('https://inventory.example/devices/?missing=location', message)
        self.assertNotIn('secret-token', text)
        self.assertIn('Sent to ntfy.', text)

    @override_settings(EMAIL_HOST='smtp.example', YOURINFRA_NOTIFY_EMAIL_TO='ops@example.com, lab@example.com')
    def test_sending_uses_every_configured_email_address(self):
        with patch('infra.notify.send_email') as email:
            text = self.run_command(send=True)
        self.assertEqual(email.call_count, 1)
        recipients, message = email.call_args[0]
        self.assertEqual(recipients, ['ops@example.com', 'lab@example.com'])
        self.assertIn('Devices without a location', message)
        self.assertIn('Sent to e-mail.', text)

    @override_settings(YOURINFRA_NTFY_URL='https://ntfy.example/yourinfra',
                       EMAIL_HOST='smtp.example', YOURINFRA_NOTIFY_EMAIL_TO='ops@example.com')
    def test_one_failed_channel_does_not_stop_the_other_but_the_command_fails(self):
        with patch('infra.notify.send_ntfy', side_effect=OSError('down')), \
                patch('infra.notify.send_email') as email:
            with self.assertRaisesMessage(CommandError, 'ntfy: down'):
                self.run_command(send=True)
        self.assertEqual(email.call_count, 1)

    @override_settings(YOURINFRA_NTFY_URL='', YOURINFRA_NOTIFY_EMAIL_TO='', EMAIL_HOST='')
    def test_sending_without_a_channel_is_an_error(self):
        with self.assertRaisesMessage(CommandError, 'No channel is configured'):
            self.run_command(send=True)

    def test_an_invalid_email_address_is_rejected_before_sending(self):
        with self.assertRaisesMessage(CommandError, 'Not an e-mail address'):
            self.run_command(send=True, email_to='not-an-address')

    @override_settings(YOURINFRA_NTFY_URL='https://ntfy.example/yourinfra')
    def test_nothing_to_report_sends_nothing(self):
        Device.objects.all().delete()
        with patch('infra.notify.send_ntfy') as ntfy:
            text = self.run_command(send=True)
        ntfy.assert_not_called()
        self.assertIn('nothing needs attention', text)
