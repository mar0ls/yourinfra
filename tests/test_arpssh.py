import os
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from infra import arpssh
from infra.models import Device

CHANGED = """@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @
@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
The fingerprint for the ED25519 key sent by the remote host is
SHA256:Ab12Cd34Ef56+/xyz.
Host key verification failed.
"""


class ReadSourceTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.key = self.folder / 'arp'
        self.key.write_text('not a real key')
        environment = patch.dict('os.environ', {'YOURINFRA_SSH_KEY': str(self.key),
                                                'YOURINFRA_SSH_KNOWN_HOSTS': str(self.folder / 'known_hosts')})
        environment.start()
        self.addCleanup(environment.stop)

    def run_ssh(self, returncode=0, stdout='', stderr=''):
        done = subprocess.CompletedProcess([], returncode, stdout, stderr)
        with patch('infra.arpssh.subprocess.run', return_value=done) as run:
            return arpssh.read_source(('inventory', 'router.example', 2222)), run.call_args[0][0]

    def test_the_table_is_read_with_the_key_and_a_pinned_host_key(self):
        (table, problem), command = self.run_ssh(stdout='192.0.2.7 dev eth0 lladdr 00:00:5e:00:53:07 REACHABLE\n')
        self.assertEqual((table, problem), ({'192.0.2.7': '00:00:5e:00:53:07'}, ''))
        self.assertEqual(command[:7], ['ssh', '-F', '/dev/null', '-i', str(self.key), '-p', '2222'])
        self.assertIn('StrictHostKeyChecking=accept-new', command)
        self.assertIn(f'UserKnownHostsFile={self.folder / "known_hosts"}', command)
        self.assertIn('HostKeyAlias=[router.example]:2222', command)
        self.assertEqual(command[-2:], ['inventory@router.example', arpssh.COMMAND])

    def test_a_changed_host_key_is_explained(self):
        (table, problem), _ = self.run_ssh(255, stderr=CHANGED)
        self.assertEqual(table, {})
        self.assertIn('not the stored one (it now shows SHA256:Ab12Cd34Ef56+/xyz)', problem)
        self.assertIn('Forget host key', problem)

    def test_other_failures_give_the_last_line(self):
        (_, problem), _ = self.run_ssh(255, stderr='banner\nPermission denied (publickey).\n')
        self.assertEqual(problem, 'Permission denied (publickey).')
        (_, problem), _ = self.run_ssh(1)
        self.assertEqual(problem, 'ssh ended with status 1')

    def test_missing_key_and_timeout(self):
        with patch('infra.arpssh.subprocess.run', side_effect=subprocess.TimeoutExpired('ssh', 15)):
            self.assertEqual(arpssh.read_source(('a', 'b', 22)), ({}, 'did not answer in time'))
        self.key.unlink()
        self.assertEqual(arpssh.read_source(('a', 'b', 22)), ({}, f'no key file at {self.key}'))

    def test_a_device_source_follows_its_address(self):
        device = Device.objects.create(asset_id='LAB-01', name='Router')
        device.addresses.create(ip='192.0.2.9', role='lan')
        device.addresses.create(ip='192.0.2.1', role='management')
        self.assertEqual(arpssh.locate(('a', 'lab-01', 22)), ('192.0.2.1', f'yourinfra-device-{device.pk}'))
        Device.objects.create(asset_id='LAB-02', name='No address')
        self.assertEqual(arpssh.read_source(('a', 'LAB-02', 22)), ({}, 'LAB-02 has no IP address in the inventory'))

    def test_forgetting_a_host_key(self):
        known_hosts = self.folder / 'known_hosts'
        self.assertFalse(arpssh.forget_host_key(('a', 'router.example', 22)))
        known_hosts.write_text('router.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n')
        self.assertTrue(arpssh.forget_host_key(('a', 'router.example', 22)))
        self.assertNotIn('router.example', known_hosts.read_text())


class KnownHostsFileTests(TestCase):
    def located(self, engine, **values):
        settings = SimpleNamespace(DATABASES={'default': {'ENGINE': engine, 'NAME': '/data/yourinfra.sqlite3'}},
                                   CACHE_DIR='/data/cache')
        with patch.dict('os.environ', values), patch('infra.arpssh.settings', settings):
            if not values:
                os.environ.pop('YOURINFRA_SSH_KNOWN_HOSTS', None)
            return arpssh.known_hosts_file()

    def test_kept_beside_the_database_or_in_the_cache_folder(self):
        self.assertEqual(self.located('django.db.backends.sqlite3'), '/data/known_hosts')
        self.assertEqual(self.located('django.db.backends.postgresql'), '/data/cache/known_hosts')
        self.assertEqual(self.located('django.db.backends.sqlite3', YOURINFRA_SSH_KNOWN_HOSTS='/keys/known_hosts'),
                         '/keys/known_hosts')
