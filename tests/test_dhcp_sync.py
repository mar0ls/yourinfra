from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import TestCase

from infra.dhcp import build_plan, parse_leases
from infra.models import Address, Change, Device


class DhcpSync(TestCase):
    def setUp(self):
        self.device = Device.objects.create(asset_id='LAB-01', name='Office host')
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'dnsmasq.leases'

    def run_sync(self, lines, *, apply=False, trust=True):
        self.file.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        output = StringIO()
        call_command('sync_dhcp_leases', str(self.file), apply=apply, trust_hostnames=trust, stdout=output)
        return output.getvalue()

    def test_address_mac_format_is_validated(self):
        with self.assertRaises(ValidationError):
            Address(device=self.device, ip='192.0.2.1', mac='not-a-mac').full_clean()

    def test_preview_changes_nothing_then_apply_creates_address_matched_by_hostname(self):
        lines = ['0 AA:BB:CC:DD:EE:01 192.0.2.50 LAB-01 *']
        self.assertIn('Preview', self.run_sync(lines))
        self.assertEqual(self.device.addresses.count(), 0)
        self.assertIn('New: 1', self.run_sync(lines, apply=True))
        address = self.device.addresses.get()
        self.assertEqual(address.ip, '192.0.2.50')
        self.assertEqual(address.mac, 'aa:bb:cc:dd:ee:01')
        self.assertEqual(address.role, 'dhcp')
        self.assertEqual(Change.objects.count(), 0)  # a new address is in the audit log, not the timeline

    def test_known_mac_with_new_ip_updates_and_logs_a_change(self):
        Address.objects.create(device=self.device, ip='192.0.2.50', mac='aa:bb:cc:dd:ee:01', role='dhcp')
        lines = ['0 aa:bb:cc:dd:ee:01 192.0.2.77 LAB-01 *']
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
        lines = ['0 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *']
        self.assertIn('Unchanged: 1', self.run_sync(lines, apply=True))
        self.assertEqual(Change.objects.count(), 0)

    def test_unmatched_hostname_is_skipped_without_aborting_matched_rows(self):
        lines = [
            '0 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *',
            '0 aa:bb:cc:dd:ee:02 192.0.2.51 UNKNOWN *',
        ]
        summary = self.run_sync(lines, apply=True)
        self.assertIn('New: 1', summary)
        self.assertIn('Unmatched: 1', summary)
        self.assertEqual(self.device.addresses.count(), 1)
        self.assertFalse(Address.objects.filter(mac='aa:bb:cc:dd:ee:02').exists())

    def test_ip_already_used_by_another_device_is_skipped_and_reported(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other host')
        Address.objects.create(device=other, ip='192.0.2.50', role='management')
        lines = ['0 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *',
                 '0 aa:bb:cc:dd:ee:02 192.0.2.51 LAB-01 *']
        output = self.run_sync(lines, apply=True)
        self.assertIn('Conflicts: 1', output)
        self.assertIn('already recorded on Other host [LAB-02]', output)
        self.assertEqual([address.ip for address in self.device.addresses.all()], ['192.0.2.51'])

    def test_preview_names_every_record_it_would_change(self):
        Address.objects.create(device=self.device, ip='192.0.2.50', mac='aa:bb:cc:dd:ee:01', role='dhcp')
        output = self.run_sync(['0 aa:bb:cc:dd:ee:01 192.0.2.77 x *',
                                '0 aa:bb:cc:dd:ee:02 192.0.2.78 lab-01 *'])
        self.assertIn('Update Office host [LAB-01]: aa:bb:cc:dd:ee:01 192.0.2.50 -> 192.0.2.77 (matched by MAC)',
                      output)
        self.assertIn('Add to Office host [LAB-01]: aa:bb:cc:dd:ee:02 192.0.2.78 (matched by hostname lab-01)',
                      output)
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.50')

    def test_hostnames_are_only_reported_unless_they_are_trusted(self):
        lines = ['0 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *']
        output = self.run_sync(lines, apply=True, trust=False)
        self.assertIn('Not trusted: 1', output)
        self.assertIn('Not added, hostnames are not trusted: aa:bb:cc:dd:ee:01 192.0.2.50 would go to Office host '
                      '[LAB-01] (hostname LAB-01); use --trust-hostnames', output)
        self.assertEqual(self.device.addresses.count(), 0)

    def test_a_known_mac_is_still_updated_without_trusting_hostnames(self):
        Address.objects.create(device=self.device, ip='192.0.2.50', mac='aa:bb:cc:dd:ee:01', role='dhcp')
        self.run_sync(['0 aa:bb:cc:dd:ee:01 192.0.2.77 other *'], apply=True, trust=False)
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.77')

    def test_conflicting_active_leases_are_skipped_in_either_order(self):
        first = '0 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *'
        for second in ('0 aa:bb:cc:dd:ee:02 192.0.2.50 LAB-01 *',
                       '0 aa:bb:cc:dd:ee:01 192.0.2.51 LAB-01 *'):
            for lines in ([first, second], [second, first]):
                with self.subTest(lines=lines):
                    output = self.run_sync(lines, apply=True)
                    self.assertIn('Conflicts: 2', output)
                    self.assertEqual(self.device.addresses.count(), 0)

    def test_duplicate_identical_lease_is_written_once(self):
        lease = '0 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *'
        self.assertIn('New: 1', self.run_sync([lease, lease], apply=True))
        self.assertEqual(self.device.addresses.count(), 1)

    def test_expired_lease_does_not_conflict_with_active_lease(self):
        self.assertIn('Expired: 1', self.run_sync([
            '1 aa:bb:cc:dd:ee:01 192.0.2.50 LAB-01 *',
            '0 aa:bb:cc:dd:ee:01 192.0.2.51 LAB-01 *',
        ], apply=True))
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.51')

    def test_maximum_web_batch_plans_addresses_in_bulk(self):
        rows = [f'0 02:00:00:00:{index // 256:02x}:{index % 256:02x} 10.1.{index // 254}.{index % 254 + 1} *'
                for index in range(1000)]
        with self.assertNumQueries(3):
            plan = build_plan(parse_leases('\n'.join(rows)))
        self.assertEqual(len(plan), 1000)
        self.assertTrue(all(item['status'] == 'unmatched' for item in plan))

    def test_control_characters_in_a_hostname_are_not_sent_to_the_terminal(self):
        output = self.run_sync(['0 aa:bb:cc:dd:ee:09 192.0.2.60 \x1b[2Jfake *'])
        self.assertNotIn('\x1b', output)
        self.assertIn('\\x1b[2Jfake', output)

    def test_invalid_mac_in_file_rejects_whole_file(self):
        with self.assertRaisesMessage(CommandError, 'invalid MAC address'):
            self.run_sync(['0 not-a-mac 192.0.2.50 LAB-01 *'], apply=True)
        self.assertEqual(self.device.addresses.count(), 0)
