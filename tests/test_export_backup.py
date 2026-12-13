import csv
import io
import json
import sqlite3
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from infra import backup_crypto
from infra.importer import apply_csv, parse_csv, plan_csv
from infra.models import (Address, Device, NetworkLink, NetworkPort, Rack, Service, Subnet, Vlan)

PASSPHRASE = 'a-long-test-passphrase'


def run(command, *args, **options):
    stdout, stderr = io.StringIO(), io.StringIO()
    call_command(command, *args, stdout=stdout, stderr=stderr, **options)
    return stdout.getvalue(), stderr.getvalue()


class ExportInventory(TestCase):
    def setUp(self):
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.vlan = Vlan.objects.create(id=10, name='Lab')
        self.subnet = Subnet.objects.create(cidr='192.0.2.0/24', vlan=self.vlan, reservations='192.0.2.1')
        self.first = Device.objects.create(asset_id='LAB-01', name='Server', rack=self.rack,
                                           start_u=1, height_u=2, notes='Runs the lab')
        self.first.addresses.create(ip='192.0.2.10', role='management')
        self.second = Device.objects.create(asset_id='LAB-02', name='Switch')
        self.second.addresses.create(ip='192.0.2.20')
        a = NetworkPort.objects.create(device=self.first, name='eno1', vlan=self.vlan)
        b = NetworkPort.objects.create(device=self.second, name='Gi0/1')
        NetworkLink.objects.create(port_a=a, port_b=b)
        Service.objects.create(device=self.first, name='Web', uptime_id=7, interval=30)

    def test_json_export_contains_the_inventory_and_no_accounts(self):
        payload, errors = run('export_inventory')
        document = json.loads(payload)
        self.assertEqual(document['format'], 'yourinfra-inventory')
        self.assertEqual(document['version'], 1)
        self.assertEqual([rack['name'] for rack in document['racks']], ['A'])
        self.assertEqual([vlan['id'] for vlan in document['vlans']], [10])
        self.assertEqual([(subnet['cidr'], subnet['reservations']) for subnet in document['subnets']],
                         [('192.0.2.0/24', '192.0.2.1')])
        self.assertEqual([device['asset_id'] for device in document['devices']], ['LAB-01', 'LAB-02'])
        server = document['devices'][0]
        self.assertEqual(server['rack'], {'name': 'A', 'location': 'Lab'})
        self.assertEqual(server['addresses'][0]['ip'], '192.0.2.10')
        self.assertEqual(server['ports'][0]['name'], 'eno1')
        self.assertEqual(server['services'][0]['name'], 'Web')
        self.assertEqual(document['links'], [{'a': {'asset_id': 'LAB-01', 'port': 'eno1'},
                                              'b': {'asset_id': 'LAB-02', 'port': 'Gi0/1'}}])
        self.assertNotIn('users', document)
        self.assertNotIn('tokens', document)
        self.assertIn('Wrote 2 device(s)', errors)

    def test_csv_export_round_trips_through_the_importer(self):
        payload, errors = run('export_inventory', format='csv')
        rows = list(csv.reader(io.StringIO(payload)))
        self.assertEqual(rows[0], ['asset_id', 'name', 'vendor', 'model', 'serial', 'service_tag', 'location',
                                   'rack', 'start_u', 'height_u', 'face', 'warranty_until', 'management_url',
                                   'notes', 'ip', 'mac', 'role'])
        self.assertEqual(len(rows), 3)
        self.assertIn('Wrote 2 device(s)', errors)

        NetworkLink.objects.all().delete()
        NetworkPort.objects.all().delete()
        Service.objects.all().delete()
        Address.objects.all().delete()
        Device.objects.all().delete()
        Subnet.objects.all().delete()
        Vlan.objects.all().delete()
        imported = parse_csv(io.BytesIO(payload.encode()))
        plan = plan_csv(imported)
        apply_csv(imported, plan)
        self.assertEqual(Device.objects.count(), 2)
        self.assertEqual(sorted(Device.objects.values_list('asset_id', flat=True)), ['LAB-01', 'LAB-02'])
        self.assertEqual(Address.objects.get(device__asset_id='LAB-01').ip, '192.0.2.10')

    def test_csv_export_warns_about_what_it_cannot_carry(self):
        self.first.serial = 'SHARED'
        self.first.save()
        self.second.serial = 'SHARED'
        self.second.save()
        self.first.addresses.create(ip='192.0.2.11')
        Device.objects.create(asset_id='MAC-01', name='MAC only').addresses.create(mac='aa:bb:cc:dd:ee:ff')
        _, errors = run('export_inventory', format='csv')
        self.assertIn('shared by several devices', errors)
        self.assertIn('more than one address', errors)

    def test_csv_export_warns_when_the_importer_limits_are_exceeded(self):
        Device.objects.bulk_create([
            Device(asset_id=f'BULK-{index:03d}', name='X' * 120, vendor='V' * 80, model='M' * 80,
                   serial='S' * 100, service_tag='T' * 80, location='L' * 160)
            for index in range(200)
        ])
        _, errors = run('export_inventory', format='csv')
        self.assertIn('at most 200 rows', errors)
        self.assertIn('64 KiB', errors)

    def test_export_refuses_to_replace_a_file_without_force(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'inventory.json'
            run('export_inventory', output=str(path))
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['version'], 1)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaisesMessage(CommandError, 'already exists'):
                run('export_inventory', output=str(path))
            run('export_inventory', output=str(path), force=True)
            self.assertEqual(list(Path(folder).glob('*.tmp')), [])

    def test_export_replaces_a_symlink_instead_of_writing_through_it(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / 'target.txt'
            target.write_text('keep me', encoding='utf-8')
            link = Path(folder) / 'inventory.json'
            link.symlink_to(target)
            run('export_inventory', output=str(link), force=True)
            self.assertEqual(target.read_text(encoding='utf-8'), 'keep me')
            self.assertFalse(link.is_symlink())
            self.assertEqual(json.loads(link.read_text(encoding='utf-8'))['version'], 1)


@skipUnless(connection.vendor == 'sqlite', 'backup_db copies SQLite; PostgreSQL is covered by the refusal below')
class BackupDatabase(TransactionTestCase):
    # The SQLite backup API waits while the source connection has an open write
    # transaction, which is how a TestCase wraps every test.
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'backup.sqlite3'
        Device.objects.create(asset_id='LAB-01', name='Server')

    def test_backup_writes_a_consistent_sqlite_file(self):
        payload, _ = run('backup_db', destination=str(self.path), plain=True)
        self.assertIn('password hashes', payload)
        self.assertTrue(self.path.exists())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        copy = sqlite3.connect(self.path)
        try:
            self.assertEqual(copy.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            count = copy.execute('SELECT COUNT(*) FROM infra_device').fetchone()[0]
        finally:
            copy.close()
        self.assertEqual(count, 1)

    def test_backup_needs_an_explicit_destination_for_a_memory_database(self):
        with self.assertRaisesMessage(CommandError, 'Give a destination'):
            run('backup_db')

    def test_backup_refuses_to_replace_a_file_without_force(self):
        self.path.write_text('old', encoding='utf-8')
        with self.assertRaisesMessage(CommandError, 'already exists'):
            run('backup_db', destination=str(self.path), plain=True)
        run('backup_db', destination=str(self.path), plain=True, force=True)
        copy = sqlite3.connect(self.path)
        try:
            self.assertEqual(copy.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        finally:
            copy.close()

    def test_backup_is_encrypted_by_default_and_restores(self):
        sealed = Path(self.folder.name) / 'backup.enc'
        with patch.dict('os.environ', {'YOURINFRA_BACKUP_PASSPHRASE': PASSPHRASE}):
            payload, _ = run('backup_db', destination=str(sealed))
            run('decrypt_backup', str(sealed), str(self.path))
        self.assertIn('encrypted', payload)
        self.assertNotIn(b'SQLite format 3', sealed.read_bytes())
        self.assertNotIn(b'LAB-01', sealed.read_bytes())
        self.assertEqual(stat.S_IMODE(sealed.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(sorted(path.name for path in Path(self.folder.name).iterdir()),
                         ['backup.enc', 'backup.sqlite3'])  # no temporary copy is left behind
        copy = sqlite3.connect(self.path)
        try:
            self.assertEqual(copy.execute('SELECT asset_id FROM infra_device').fetchone()[0], 'LAB-01')
        finally:
            copy.close()

    def test_an_encrypted_backup_needs_a_passphrase_of_some_length(self):
        with patch.dict('os.environ', {'YOURINFRA_BACKUP_PASSPHRASE': ''}), patch('sys.stdin.isatty', lambda: False):
            with self.assertRaisesMessage(CommandError, 'A passphrase is needed'):
                run('backup_db', destination=str(self.path))
        with patch.dict('os.environ', {'YOURINFRA_BACKUP_PASSPHRASE': 'short'}):
            with self.assertRaisesMessage(CommandError, 'at least 12'):
                run('backup_db', destination=str(self.path))
        self.assertFalse(self.path.exists())


class BackupEncryption(SimpleTestCase):
    def seal(self, data):
        sealed = io.BytesIO()
        backup_crypto.encrypt(io.BytesIO(data), sealed, PASSPHRASE)
        return sealed.getvalue()

    def open(self, sealed, passphrase=PASSPHRASE):
        plain = io.BytesIO()
        backup_crypto.decrypt(io.BytesIO(sealed), plain, passphrase)
        return plain.getvalue()

    def test_data_of_several_blocks_survives_the_round_trip(self):
        for size in (1, backup_crypto.CHUNK, backup_crypto.CHUNK * 2 + 17):
            data = bytes(range(256)) * (size // 256) + b'x' * (size % 256)
            self.assertEqual(self.open(self.seal(data)), data)

    def test_wrong_passphrase_damage_truncation_and_extension_are_refused(self):
        sealed = self.seal(b'a' * (backup_crypto.CHUNK + 5))
        first_record = len(backup_crypto.MAGIC) + 24 + 5 + backup_crypto.CHUNK + backup_crypto.TAG
        damaged = bytearray(sealed)
        damaged[-1] ^= 1
        relabelled = bytearray(sealed)
        relabelled[len(backup_crypto.MAGIC) + 24] = 1  # claim the first block is the last
        for label, attempt in (('wrong passphrase', lambda: self.open(sealed, 'another passphrase')),
                               ('damaged', lambda: self.open(bytes(damaged))),
                               ('truncated at a block', lambda: self.open(sealed[:first_record])),
                               ('truncated inside', lambda: self.open(sealed[:-3])),
                               ('relabelled', lambda: self.open(bytes(relabelled))),
                               ('extended', lambda: self.open(sealed + b'x')),
                               ('not a backup', lambda: self.open(b'SQLite format 3\0' + b'0' * 64))):
            with self.subTest(label), self.assertRaises(backup_crypto.BackupError):
                attempt()

    def test_a_failed_decryption_leaves_no_file(self):
        with TemporaryDirectory() as folder:
            sealed, target = Path(folder) / 'a.enc', Path(folder) / 'a.out'
            sealed.write_bytes(self.seal(b'data')[:-1])
            with patch.dict('os.environ', {'YOURINFRA_BACKUP_PASSPHRASE': PASSPHRASE}):
                with self.assertRaisesMessage(CommandError, 'incomplete'):
                    run('decrypt_backup', str(sealed), str(target))
            self.assertEqual([path.name for path in Path(folder).iterdir()], ['a.enc'])

    def test_empty_input_is_not_encrypted(self):
        with self.assertRaisesMessage(backup_crypto.BackupError, 'nothing to encrypt'):
            self.seal(b'')


class BackupOtherDatabases(TestCase):
    def test_postgresql_is_refused_with_a_pg_dump_hint(self):
        with patch.dict(connection.settings_dict, {'ENGINE': 'django.db.backends.postgresql'}):
            with self.assertRaisesMessage(CommandError, 'pg_dump'):
                run('backup_db', destination='unused.sqlite3')
