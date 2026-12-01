from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import CommandError, call_command
from django.test import TestCase

from infra.models import Device, NetworkLink, NetworkPort


class ImportTopology(TestCase):
    def setUp(self):
        for name in ('SW', 'HOST-A', 'HOST-B'):
            Device.objects.create(asset_id=name, name=name)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'links.csv'

    def run_import(self, rows, *, apply=False):
        self.file.write_text('asset_a,port_a,asset_b,port_b\n' + rows, encoding='utf-8')
        output = StringIO()
        call_command('import_links', str(self.file), apply=apply, stdout=output)
        return output.getvalue()

    def test_default_only_previews_then_apply_is_idempotent_even_in_reverse(self):
        rows = 'SW,Gi1/0/1,HOST-A,eno1\n'
        self.assertIn('Preview', self.run_import(rows))
        self.assertFalse(NetworkPort.objects.exists())
        self.assertIn('New links: 1', self.run_import(rows, apply=True))
        self.assertIn('Unchanged: 1', self.run_import('HOST-A,eno1,SW,Gi1/0/1\n', apply=True))
        self.assertEqual(NetworkLink.objects.count(), 1)
        self.assertEqual(NetworkPort.objects.count(), 2)

    def test_occupied_port_stops_entire_import(self):
        self.run_import('SW,Gi1/0/1,HOST-A,eno1\n', apply=True)
        with self.assertRaisesMessage(CommandError, 'port is already used'):
            self.run_import('SW,Gi1/0/2,HOST-B,eth0\nSW,Gi1/0/1,HOST-A,eno2\n', apply=True)
        self.assertFalse(NetworkPort.objects.filter(name__in=['Gi1/0/2', 'eth0']).exists())

    def test_unknown_device_rejects_batch_and_does_not_create_device(self):
        with self.assertRaisesMessage(CommandError, 'is not in the inventory'):
            self.run_import('SW,Gi1/0/1,MISSING,eno1\n', apply=True)
        self.assertFalse(Device.objects.filter(asset_id='MISSING').exists())
        self.assertFalse(NetworkPort.objects.exists())

    def test_one_port_cannot_be_connected_twice_in_same_file(self):
        with self.assertRaisesMessage(CommandError, 'port is already used'):
            self.run_import('SW,Gi1/0/1,HOST-A,eno1\nHOST-B,eno1,SW,Gi1/0/1\n')
        self.assertFalse(NetworkPort.objects.exists())
