"""Fixes from the review of 0.0.1: import, search, records, accounts, API, labels and restore."""
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase, override_settings

from infra import throttle
from infra.importer import parse_csv
from infra.models import Address, AuditEntry, Change, Device, NetworkPort, Rack, Subnet

User = get_user_model()


def csv_file(text, encoding='utf-8'):
    return io.BytesIO(text.encode(encoding))


class CsvImport(TestCase):
    def test_empty_rows_at_the_end_are_ignored(self):
        rows = parse_csv(csv_file('﻿asset_id;name;location\nA-1;Kamera ogród;szafka\n;;\n;;\n'))
        self.assertEqual([row['asset_id'] for row in rows], ['A-1'])

    def test_header_problems_name_the_columns(self):
        with self.assertRaisesRegex(ValueError, 'unsupported column: colour'):
            parse_csv(csv_file('asset_id,name,colour\nA-1,a,red\n'))
        with self.assertRaisesRegex(ValueError, 'missing column: name'):
            parse_csv(csv_file('asset_id,nazwa\nA-1,a\n'))

    def test_header_case_and_spaces_are_ignored(self):
        self.assertEqual(parse_csv(csv_file('Asset_ID, Name\nA-1,a\n'))[0]['name'], 'a')

    def test_a_file_that_is_not_utf8_says_how_to_save_it(self):
        with self.assertRaisesRegex(ValueError, 'CSV UTF-8'):
            parse_csv(csv_file('asset_id,name\nA-1,Łódź\n', 'cp1250'))

    def test_every_bad_row_is_reported_with_its_column_and_value(self):
        with self.assertRaises(ValueError) as caught:
            parse_csv(csv_file('asset_id,name,ip\nA-1,a,192.0.2.1/24\nA-2,,\nA-3,c,\n'))
        message = str(caught.exception)
        self.assertIn('Row 2: ip "192.0.2.1/24"', message)
        self.assertIn('Row 3: name', message)

    def test_preview_says_which_differing_values_are_kept(self):
        user = User.objects.create_superuser('admin', password='correct-password-123')
        self.client.force_login(user)
        Device.objects.create(asset_id='SRV-01', name='nas', vendor='Synology')
        upload = SimpleUploadedFile('d.csv', b'asset_id,name,vendor\nSRV-01,storage,QNAP\n')
        response = self.client.post('/import/', {'csv': upload})
        self.assertContains(response, 'Kept as recorded, although the file differs: name, vendor')


class Search(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='correct-password-123'))
        Device.objects.create(asset_id='CAM-1', name='Kamera ogród – żółć', vendor='Dell', model='R730',
                              location='Szafka')

    def test_letters_outside_ascii_match_in_any_case(self):
        for query in ('żółć', 'ŻÓŁĆ', 'Ogród'):
            self.assertContains(self.client.get('/search/', {'q': query}), 'CAM-1', msg_prefix=query)

    def test_vendor_model_and_location_are_searched(self):
        for query in ('dell', 'R730', 'szafka'):
            self.assertContains(self.client.get('/devices/', {'q': query}), 'CAM-1', msg_prefix=query)


class Records(TestCase):
    def test_asset_ids_differing_only_in_case_are_refused(self):
        Device.objects.create(asset_id='NET-09', name='a')
        with self.assertRaisesMessage(Exception, 'letter case is ignored'):
            Device.objects.create(asset_id='net-09', name='b')

    def test_blank_or_padded_asset_id_and_name(self):
        with self.assertRaisesMessage(ValidationError, 'This field cannot be blank'):
            Device.objects.create(asset_id='   ', name='x')
        self.assertEqual(Device.objects.create(asset_id=' A-1 ', name=' a ').asset_id, 'A-1')

    def test_mac_formats_from_labels_are_accepted(self):
        device = Device.objects.create(asset_id='A-1', name='a')
        for value in ('AABBCCDDEEFF', 'AABB.CCDD.EEFF', 'aa-bb-cc-dd-ee-ff'):
            address = Address(device=device, mac=value)
            address.full_clean()
            self.assertEqual(address.mac, 'aa:bb:cc:dd:ee:ff')

    def test_one_error_for_an_address_inside_a_network(self):
        self.client.force_login(User.objects.create_superuser('admin', password='correct-password-123'))
        response = self.client.post('/ipam/networks/add/', {'cidr': '192.0.2.1/24', 'name': ''})
        self.assertContains(response, 'Did you mean 192.0.2.0/24', status_code=400)
        self.assertNotContains(response, 'Invalid CIDR', status_code=400)
        self.assertFalse(Subnet.objects.exists())

    def test_choosing_a_rack_clears_the_location_outside_it(self):
        self.client.force_login(User.objects.create_superuser('admin', password='correct-password-123'))
        rack = Rack.objects.create(name='R1', units=10)
        device = Device.objects.create(asset_id='A-1', name='a', location='Shelf D')
        self.client.post(f'/devices/{device.pk}/edit/', {
            'state': self.client.get(f'/devices/{device.pk}/edit/').context['state'],
            'asset_id': 'A-1', 'name': 'a', 'rack': rack.pk, 'start_u': 1, 'height_u': 1, 'face': 'both',
            'location': 'Shelf D', 'addresses-TOTAL_FORMS': 0, 'addresses-INITIAL_FORMS': 0})
        device.refresh_from_db()
        self.assertEqual((device.rack_id, device.location), (rack.pk, ''))

    def test_edits_by_a_removed_account_keep_its_name(self):
        user = User.objects.create_user('locky', password='correct-password-123')
        device = Device.objects.create(asset_id='A-1', name='a')
        Change.objects.create(device=device, actor=user, before='name: a', after='name: b')
        user.delete()
        self.assertEqual(Change.objects.get().who, 'locky (removed account)')

    def test_a_port_created_by_typing_its_name_is_announced(self):
        self.client.force_login(User.objects.create_superuser('admin', password='correct-password-123'))
        switch = Device.objects.create(asset_id='SW-1', name='switch')
        server = Device.objects.create(asset_id='SRV-1', name='server')
        response = self.client.post(f'/devices/{server.pk}/ports/add/', {
            'name': 'eno1', 'peer_device': switch.pk, 'peer_port': 'Ethernet 48x'}, follow=True)
        self.assertContains(response, 'Port Ethernet 48x was created on switch')
        self.assertTrue(NetworkPort.objects.filter(device=switch, name='Ethernet 48x').exists())


class Accounts(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='correct-password-123')
        self.client.force_login(self.admin)

    def test_a_new_password_from_a_manager_lifts_the_sign_in_lockout(self):
        User.objects.create_user('lead', password='correct-password-123')
        attempt = throttle.keys('192.0.2.7', 'lead')
        for _ in range(5):
            throttle.reserve(attempt)
        self.assertTrue(throttle.reserve(throttle.keys('192.0.2.7', 'lead'))[0])
        lead = User.objects.get(username='lead')
        response = self.client.post(f'/accounts/{lead.pk}/edit/', {
            'username': 'lead', 'is_active': 'on', 'password1': 'new-pass-phrase-42', 'password2': 'new-pass-phrase-42'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(throttle.reserve(throttle.keys('192.0.2.7', 'lead'))[0], 0)
        self.assertIn('new password', AuditEntry.objects.filter(kind='user').latest('pk').label)

    def test_account_management_can_be_granted_in_the_application(self):
        response = self.client.get('/accounts/add/')
        offered = {p.codename for p in response.context['form'].fields['permissions'].queryset}
        self.assertTrue({'view_user', 'add_user', 'change_user', 'delete_user'} <= offered)
        codes = Permission.objects.filter(codename__in=['view_user', 'change_user'])
        self.client.post('/accounts/add/', {'username': 'lead', 'is_active': 'on', 'password1': 'new-pass-phrase-42',
                                            'password2': 'new-pass-phrase-42', 'permissions': [p.pk for p in codes]})
        self.assertTrue(User.objects.get(username='lead').has_perm('auth.change_user'))

    def test_a_stale_sign_in_form_after_signing_in_elsewhere_goes_on(self):
        client = self.client_class(enforce_csrf_checks=True)
        client.force_login(self.admin)
        response = client.post('/login/', {'username': 'admin', 'password': 'x', 'next': '/racks/'})
        self.assertRedirects(response, '/racks/', fetch_redirect_response=False)


class Api(TestCase):
    def setUp(self):
        from infra.models import ApiToken
        user = User.objects.create_superuser('admin', password='correct-password-123')
        self.auth = {'HTTP_AUTHORIZATION': f'Token {ApiToken.issue(user, name="t")}'}
        Device.objects.create(asset_id='NET-01', name='router')

    def test_errors_are_json(self):
        cases = [('get', '/api/v1/devices/NET-01/ports/?vlan=99999999999999999999', 400),
                 ('post', '/api/v1/racks/', 405), ('get', '/api/v1/nothing/', 404), ('post', '/api/v1/devices', 404)]
        for method, path, status in cases:
            response = getattr(self.client, method)(path, **self.auth)
            self.assertEqual(response.status_code, status, path)
            self.assertEqual(response['Content-Type'], 'application/json', path)

    def test_a_wrong_token_is_called_that(self):
        response = self.client.get('/api/v1/devices/', HTTP_AUTHORIZATION='Token nope')
        self.assertIn('wrong, expired or revoked', response.json()['detail'])

    def test_blank_values_and_missing_name_are_refused_with_the_field(self):
        response = self.client.post('/api/v1/devices/', {'asset_id': '   ', 'name': ' '},
                                    content_type='application/json', **self.auth)
        self.assertEqual(response.status_code, 400)
        response = self.client.post('/api/v1/devices/', {'asset_id': 'X-1'}, content_type='application/json',
                                    **self.auth)
        self.assertEqual(response.json()['detail'], 'name: This field cannot be blank.')
        response = self.client.post('/api/v1/devices/', {'asset_id': 'net-01', 'name': 'b'},
                                    content_type='application/json', **self.auth)
        self.assertEqual(response.status_code, 409)

    def test_an_address_added_through_the_api_is_on_the_timeline(self):
        url = '/api/v1/devices/NET-01/addresses/'
        self.assertEqual(self.client.post(url, {'ip': '192.0.2.200'}, content_type='application/json',
                                          **self.auth).status_code, 201)
        self.assertTrue(Change.objects.filter(after__contains='192.0.2.200').exists())
        again = self.client.post(url, {'ip': '192.0.2.200'}, content_type='application/json', **self.auth)
        self.assertEqual(again.status_code, 409)


@override_settings(YOURINFRA_PUBLIC_URL='https://inventory.example.test')
class Labels(TestCase):
    def test_codes_point_to_the_public_address(self):
        self.client.force_login(User.objects.create_superuser('admin', password='correct-password-123'))
        rack = Rack.objects.create(name='R1', units=10)
        Device.objects.create(asset_id='A-1', name='a', rack=rack, start_u=1)
        response = self.client.get(f'/racks/{rack.pk}/labels/')
        self.assertContains(response, 'The codes point to https://inventory.example.test')


class Restore(TestCase):
    def test_restores_in_the_same_second_keep_every_previous_database(self):
        from infra.management.commands.restore_db import Command
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / 'yourinfra.sqlite3'
            moment = datetime(2026, 12, 6, 12, 0, 0, tzinfo=dt_timezone.utc)
            with patch('infra.management.commands.restore_db.timezone.now', return_value=moment):
                first = Command.free_name(database)
                first.touch()
                second = Command.free_name(database)
            self.assertEqual(first.name, 'yourinfra.sqlite3.before-restore-20261206-120000')
            self.assertEqual(second.name, 'yourinfra.sqlite3.before-restore-20261206-120000-2')

    def test_a_backup_is_checked_before_anything_is_replaced(self):
        from infra.management.commands.restore_db import Command
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / 'b.enc'
            bad.write_bytes(b'YIBACKUP1\n' + bytes(40))
            with self.assertRaisesMessage(CommandError, 'Nothing was changed'):
                Command.unpack(str(bad), Path(folder) / 'out1', 'long-enough-passphrase')
            plain = Path(folder) / 'other.sqlite3'
            sqlite3.connect(plain).execute('create table t (x)').connection.commit()
            with self.assertRaisesMessage(CommandError, 'not a YourInfra database'):
                Command.verify(plain)
            (Path(folder) / 'junk').write_bytes(b'not sqlite at all' * 100)
            with self.assertRaisesMessage(CommandError, 'Nothing was changed'):
                Command.verify(Path(folder) / 'junk')

    def test_replacing_needs_to_be_confirmed(self):
        if connection.vendor != 'sqlite':
            self.skipTest('SQLite only')
        with override_settings():
            connection.settings_dict['NAME'], name = '/nonexistent/yourinfra.sqlite3', connection.settings_dict['NAME']
            try:
                with self.assertRaisesMessage(CommandError, '--replace'):
                    call_command('restore_db', 'backup.enc')
                with self.assertRaisesMessage(CommandError, '--replace'):
                    # From the command line Django also runs its system checks first.
                    call_command('restore_db', 'backup.enc', skip_checks=False)
            finally:
                connection.settings_dict['NAME'] = name

    def test_restores_a_backup_and_keeps_the_replaced_database(self):
        # The test database is in memory, so the commands run against a file in a separate process.
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            database = folder / 'yourinfra.sqlite3'
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('POSTGRES_', 'YOURINFRA_'))}
            env.update(YOURINFRA_DEBUG='1', YOURINFRA_DB=str(database))
            (folder / 'passphrase').write_text('long-enough-passphrase\n')
            secret = ['--passphrase-file', str(folder / 'passphrase')]

            def manage(*args, stdin=None):
                return subprocess.run([sys.executable, str(settings.BASE_DIR / 'manage.py'), *args], env=env,
                                      stdin=stdin, capture_output=True, timeout=120)

            def add(asset):
                manage('shell', '-c', f"from infra.models import Device; Device.objects.create(asset_id='{asset}', name='x')")

            def assets():
                with sqlite3.connect(database) as check:
                    return sorted(row[0] for row in check.execute('select asset_id from infra_device'))

            self.assertEqual(manage('migrate', '-v', '0').returncode, 0)
            add('KEPT-1')
            self.assertEqual(manage('backup_db', str(folder / 'backup.enc'), *secret).returncode, 0)
            add('LATER-1')

            refused = manage('restore_db', str(folder / 'backup.enc'), '--replace', '--passphrase-file', '/nonexistent')
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(assets(), ['KEPT-1', 'LATER-1'])

            restored = manage('restore_db', str(folder / 'backup.enc'), '--replace', *secret)
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertEqual(assets(), ['KEPT-1'])
            previous, = folder.glob('yourinfra.sqlite3.before-restore-*')
            with sqlite3.connect(previous) as check:
                self.assertEqual(check.execute('select count(*) from infra_device').fetchone()[0], 2)

            plain = folder / 'plain.sqlite3'
            self.assertEqual(manage('backup_db', str(plain), '--plain').returncode, 0)
            add('LATER-2')
            with plain.open('rb') as stream:
                from_stdin = manage('restore_db', '-', '--plain', '--replace', stdin=stream)
            self.assertEqual(from_stdin.returncode, 0, from_stdin.stderr)
            self.assertEqual(assets(), ['KEPT-1'])
            self.assertEqual(len(list(folder.glob('yourinfra.sqlite3.before-restore-*'))), 2)


class ImportNumbers(TestCase):
    def test_a_fractional_height_is_a_row_error_not_a_crash(self):
        with self.assertRaisesMessage(ValueError, 'Row 2: height_u "2.5"'):
            parse_csv(io.BytesIO(b'asset_id,name,height_u\nA-1,Box,2.5\n'))
