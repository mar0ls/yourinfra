from io import StringIO
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase

from infra.models import Address, Change, Device

# Response shapes and the net0 string format follow a Proxmox VE 9.0 API
# (pvesh get /nodes, .../qemu, .../qemu/<vmid>/config); all values are placeholders.
NODES = {'data': [{'node': 'pve1', 'status': 'online', 'maxcpu': 4, 'maxmem': 34359738368}]}
QEMU_LIST = {'data': [
    {'vmid': 101, 'name': 'app-server', 'status': 'running', 'tags': 'docker;ubuntu'},
    {'vmid': 105, 'name': 'dev-box', 'status': 'running', 'tags': 'dev'},
]}
QEMU_CONFIG = {
    101: {'data': {'name': 'app-server', 'net0': 'virtio=BC:24:11:00:00:01,bridge=vmbr0,firewall=1',
                   'memory': '12288', 'cores': 2}},
    105: {'data': {'name': 'dev-box', 'net0': 'virtio=BC:24:11:00:00:02,bridge=vmbr1,firewall=1',
                   'memory': '4096', 'cores': 1}},
}
LXC_LIST = {'data': []}


def fake_proxmox_response(url, **kwargs):
    if url.endswith('/nodes'):
        return NODES
    if url.endswith('/nodes/pve1/qemu'):
        return QEMU_LIST
    if url.endswith('/nodes/pve1/lxc'):
        return LXC_LIST
    for vmid, payload in QEMU_CONFIG.items():
        if url.endswith(f'/nodes/pve1/qemu/{vmid}/config'):
            return payload
    raise AssertionError(f'Unexpected Proxmox API path requested in test: {url}')


class ProxmoxSync(TestCase):
    def setUp(self):
        self.env = patch.dict('os.environ', {
            'YOURINFRA_PROXMOX_URL': 'https://192.0.2.200:8006',
            'YOURINFRA_PROXMOX_TOKEN': 'yourinfra@pve!sync=test-token-not-a-real-secret',
            'YOURINFRA_PROXMOX_FINGERPRINT': ':'.join(['00'] * 32),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.request_json = patch('infra.proxmox.request_json', side_effect=fake_proxmox_response)
        self.request_json.start()
        self.addCleanup(self.request_json.stop)

    def run_sync(self, *, apply=False):
        output = StringIO()
        call_command('sync_proxmox', apply=apply, stdout=output)
        return output.getvalue()

    def test_preview_changes_nothing_then_apply_creates_devices_with_their_macs(self):
        self.assertIn('Preview', self.run_sync())
        self.assertEqual(Device.objects.count(), 0)
        summary = self.run_sync(apply=True)
        self.assertIn('New devices: 2', summary)
        device = Device.objects.get(asset_id='PVE-101')
        self.assertEqual(device.name, 'app-server')
        address = device.addresses.get()
        self.assertEqual(address.mac, 'bc:24:11:00:00:01')
        self.assertIsNone(address.ip)
        self.assertEqual(address.role, 'proxmox-qemu')
        self.assertIn('vmid=101', device.notes)
        self.assertEqual(Change.objects.count(), 0)  # new records are in the audit log, not the timeline

    def test_preview_says_what_matched(self):
        Device.objects.create(asset_id='LAB-01', name='app-server')
        output = self.run_sync()
        self.assertIn('Add to app-server [LAB-01]: MAC bc:24:11:00:00:01 (qemu 101 on pve1, matched by name)', output)
        self.assertIn('New device PVE-105 dev-box (qemu 105 on pve1)', output)

    def test_reapplying_is_idempotent(self):
        self.run_sync(apply=True)
        summary = self.run_sync(apply=True)
        self.assertIn('Unchanged: 2', summary)
        self.assertEqual(Device.objects.count(), 2)
        self.assertEqual(Address.objects.count(), 2)

    def test_matches_by_mac_even_if_device_was_renamed_since_creation(self):
        self.run_sync(apply=True)
        device = Device.objects.get(asset_id='PVE-101')
        device.name = 'renamed-in-proxmox-ui'
        device.save()
        summary = self.run_sync(apply=True)
        self.assertIn('Unchanged: 2', summary)
        self.assertEqual(Device.objects.count(), 2)  # no duplicate created despite the rename

    def test_new_mac_on_a_preexisting_manually_matched_device_logs_a_change(self):
        existing = Device.objects.create(asset_id='LAB-01', name='app-server')
        summary = self.run_sync(apply=True)
        self.assertIn('Updated: 1', summary)
        existing.refresh_from_db()
        self.assertEqual(existing.addresses.get().mac, 'bc:24:11:00:00:01')
        change = Change.objects.get(device=existing)
        self.assertIn('bc:24:11:00:00:01', change.after)
        self.assertIsNone(change.actor)

    def test_misconfigured_env_raises_before_any_write(self):
        with patch.dict('os.environ', {'YOURINFRA_PROXMOX_URL': '', 'YOURINFRA_PROXMOX_TOKEN': ''}):
            with self.assertRaisesMessage(CommandError, 'YOURINFRA_PROXMOX_URL'):
                self.run_sync(apply=True)
        self.assertEqual(Device.objects.count(), 0)
