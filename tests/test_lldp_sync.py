from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import CommandError, call_command
from django.test import TestCase

from infra.models import Device, NetworkLink, NetworkPort

# `lldpcli show neighbors -f keyvalue` output from two containers joined by a veth link.
REAL_LLDP_A_CAPTURE = """\
lldp.veth-a.via=LLDP
lldp.veth-a.rid=1
lldp.veth-a.age=0 day, 00:00:09
lldp.veth-a.chassis.mac=d2:27:1e:d6:a0:0d
lldp.veth-a.chassis.name=lldp-b
lldp.veth-a.chassis.descr=Debian GNU/Linux 12 (bookworm) Linux 6.12.76-linuxkit #1 SMP Sun Mar  8 14:41:59 UTC 2026 aarch64
lldp.veth-a.chassis.mgmt-ip=172.18.0.3
lldp.veth-a.chassis.mgmt-iface=11
lldp.veth-a.chassis.mgmt-ip=fe80::58f9:fdff:fe49:1230
lldp.veth-a.chassis.mgmt-iface=136
lldp.veth-a.chassis.Bridge.enabled=off
lldp.veth-a.chassis.Router.enabled=on
lldp.veth-a.chassis.Wlan.enabled=off
lldp.veth-a.chassis.Station.enabled=off
lldp.veth-a.port.mac=5a:f9:fd:49:12:30
lldp.veth-a.port.descr=veth-b
lldp.veth-a.port.ttl=120
"""


class LldpSync(TestCase):
    def setUp(self):
        self.local = Device.objects.create(asset_id='LLDP-A', name='lldp-a')
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'neighbors.keyvalue.txt'

    def run_sync(self, text, *, apply=False, asset_id='LLDP-A', trust=True):
        self.file.write_text(text, encoding='utf-8')
        output = StringIO()
        call_command('sync_lldp_neighbors', asset_id, str(self.file), apply=apply, trust_names=trust, stdout=output)
        return output.getvalue()

    def test_real_capture_previews_then_applies_a_matched_neighbor(self):
        remote = Device.objects.create(asset_id='LLDP-B', name='lldp-b')
        self.assertIn('Preview', self.run_sync(REAL_LLDP_A_CAPTURE))
        self.assertFalse(NetworkPort.objects.exists())
        self.assertIn('New links: 1', self.run_sync(REAL_LLDP_A_CAPTURE, apply=True))
        link = NetworkLink.objects.get()
        ports = {link.port_a.device_id, link.port_b.device_id}
        self.assertEqual(ports, {self.local.pk, remote.pk})
        names = {link.port_a.name, link.port_b.name}
        self.assertEqual(names, {'veth-a', 'veth-b'})

    def test_reapplying_the_same_capture_is_idempotent(self):
        Device.objects.create(asset_id='LLDP-B', name='lldp-b')
        self.run_sync(REAL_LLDP_A_CAPTURE, apply=True)
        self.assertIn('Unchanged: 1', self.run_sync(REAL_LLDP_A_CAPTURE, apply=True))
        self.assertEqual(NetworkLink.objects.count(), 1)

    def test_unknown_neighbor_is_skipped_not_aborted(self):
        summary = self.run_sync(REAL_LLDP_A_CAPTURE, apply=True)  # 'lldp-b' not yet in inventory
        self.assertIn('Unmatched: 1', summary)
        self.assertIn('New links: 0', summary)
        self.assertFalse(NetworkLink.objects.exists())
        self.assertFalse(NetworkPort.objects.exists())

    def test_unknown_local_device_aborts_before_any_write(self):
        with self.assertRaisesMessage(CommandError, 'is not in the inventory'):
            self.run_sync(REAL_LLDP_A_CAPTURE, apply=True, asset_id='NONEXISTENT')
        self.assertFalse(NetworkPort.objects.exists())

    def test_port_already_linked_elsewhere_is_skipped_and_reported(self):
        remote = Device.objects.create(asset_id='LLDP-B', name='lldp-b')
        other = Device.objects.create(asset_id='OTHER', name='Other device')
        occupied = NetworkPort.objects.create(device=self.local, name='veth-a')
        other_port = NetworkPort.objects.create(device=other, name='p1')
        NetworkLink.objects.create(port_a=occupied, port_b=other_port)
        output = self.run_sync(REAL_LLDP_A_CAPTURE, apply=True)
        self.assertIn('Conflicts: 1', output)
        self.assertIn('port is already used', output)
        self.assertEqual(NetworkLink.objects.count(), 1)
        self.assertFalse(NetworkPort.objects.filter(device=remote).exists())

    def test_preview_names_the_link_it_would_add(self):
        Device.objects.create(asset_id='LLDP-B', name='lldp-b')
        self.assertIn('Link lldp-a [LLDP-A] veth-a <-> lldp-b [LLDP-B] veth-b (matched by name)',
                      self.run_sync(REAL_LLDP_A_CAPTURE))

    def test_neighbour_names_are_only_reported_unless_they_are_trusted(self):
        Device.objects.create(asset_id='LLDP-B', name='lldp-b')
        output = self.run_sync(REAL_LLDP_A_CAPTURE, apply=True, trust=False)
        self.assertIn('Not trusted: 1', output)
        self.assertIn('Not linked, names are not trusted: veth-a -> lldp-b [LLDP-B] (veth-b); use --trust-names', output)
        self.assertFalse(NetworkLink.objects.exists())

    def test_an_overlong_port_name_is_skipped(self):
        Device.objects.create(asset_id='LLDP-B', name='lldp-b')
        text = f"lldp.eth0.chassis.name=lldp-b\nlldp.eth0.port.descr={'x' * 81}\n"
        self.assertIn('Conflicts: 1', self.run_sync(text, apply=True))
        self.assertFalse(NetworkPort.objects.exists())

    def test_incomplete_neighbor_entry_is_rejected(self):
        incomplete = 'lldp.veth-a.chassis.name=lldp-b\n'  # missing port.descr
        with self.assertRaisesMessage(CommandError, 'incomplete neighbour entry'):
            self.run_sync(incomplete, apply=True)

    def test_file_with_no_recognizable_lines_is_rejected(self):
        with self.assertRaisesMessage(CommandError, 'has no lines'):
            self.run_sync('this is not lldpcli output\n', apply=True)
