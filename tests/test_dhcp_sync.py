from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import TestCase

from infra.models import Address, Change, Device


class DhcpSync(TestCase):
    def setUp(self):
        self.device = Device.objects.create(asset_id='LAB-01', name='Office host')
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'dnsmasq.leases'

    def run_sync(self, lines, *, apply=False):
        self.file.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        output = StringIO()
        call_command('sync_dhcp_leases', str(self.file), apply=apply, stdout=output)
        return output.getvalue()

    def test_address_mac_format_is_validated(self):
        with self.assertRaises(ValidationError):
            Address(device=self.device, ip='192.0.2.1', mac='not-a-mac').full_clean()

    def test_preview_changes_nothing_then_apply_creates_address_matched_by_hostname(self):
        lines = ['1732740000 AA:BB:CC:DD:EE:01 192.0.2.50 LAB-01 *']
        self.assertIn('Preview', self.run_sync(lines))
        self.assertEqual(self.device.addresses.count(), 0)
        self.assertIn('New: 1', self.run_sync(lines, apply=True))
        address = self.device.addresses.get()
        self.assertEqual(address.ip, '192.0.2.50')
        self.assertEqual(address.mac, 'aa:bb:cc:dd:ee:01')
        self.assertEqual(address.role, 'dhcp')
        self.assertEqual(Change.objects.count(), 0)  # a brand-new record logs nothing

    def test_known_mac_with_new_ip_updates_and_logs_a_change(self):
        Address.objects.create(device=self.device, ip='192.0.2.50', mac='aa:bb:cc:dd:ee:01', role='dhcp')
        lines = ['1732740000 aa:bb:cc:dd:ee:01 192.0.2.77 LAB-01 *']
        self.assertIn('Updated: 1', self.run_sync(lines, apply=True))
        address = self.device.addresses.get()
        self.assertEqual(address.ip, '192.0.2.77')
        change = Change.objects.get()
        self.assertEqual(change.device, self.device)
        self.assertIsNone(change.actor)
        self.assertIn('192.0.2.50', change.before)
        self.assertIn('192.0.2.77', change.after)

    def test_known_mac_with_same_ip_is_unchanged_and_idempotent(self):
        Address.objects.create(device=self.device, ip='192.0.2.50', mac='aa:bb:cc:dd:ee:01', role='dhcp')
        lines = ['1732740000 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *']
        self.assertIn('Unchanged: 1', self.run_sync(lines, apply=True))
        self.assertEqual(Change.objects.count(), 0)

    def test_unmatched_hostname_is_skipped_without_aborting_matched_rows(self):
        lines = [
            '1732740000 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *',
            '1732740001 aa:bb:cc:dd:ee:02 192.0.2.51 UNKNOWN *',
        ]
        summary = self.run_sync(lines, apply=True)
        self.assertIn('New: 1', summary)
        self.assertIn('Unmatched: 1', summary)
        self.assertEqual(self.device.addresses.count(), 1)
        self.assertFalse(Address.objects.filter(mac='aa:bb:cc:dd:ee:02').exists())

    def test_ip_already_used_by_another_device_is_rejected(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other host')
        Address.objects.create(device=other, ip='192.0.2.50', role='management')
        lines = ['1732740000 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *']
        with self.assertRaisesMessage(CommandError, 'is already assigned to another device'):
            self.run_sync(lines, apply=True)
        self.assertEqual(self.device.addresses.count(), 0)

    def test_invalid_mac_in_file_rejects_whole_file(self):
        with self.assertRaisesMessage(CommandError, 'invalid MAC address'):
            self.run_sync(['1732740000 not-a-mac 192.0.2.50 LAB-01 *'], apply=True)
        self.assertEqual(self.device.addresses.count(), 0)
