import json
import logging
import sqlite3
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock, skipUnless

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from infra import busy, crypto, metrics, schema, transport
from infra.agent import ToolError, scan_network
from infra.assistant import time_limit
from infra.logs import JsonFormatter
from infra.models import AssistantSettings, AuditEntry, Device, Subnet, TwoFactor

User = get_user_model()


class Concurrency(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser('admin', password='correct-password-123')
        self.client.force_login(self.user)

    def test_a_second_question_of_the_same_account_waits_for_the_first(self):
        with busy.question(self.user):
            response = self.client.post('/assistant/', {'question': 'which servers are in rack 1?'})
        self.assertContains(response, 'previous question is still being answered', status_code=429)

    def test_commands_that_need_no_model_are_not_held_back(self):
        with busy.question(self.user):
            response = self.client.post('/assistant/', {'question': 'status'})
        self.assertNotEqual(response.status_code, 429)

    def test_questions_of_all_accounts_share_a_limit(self):
        other = User.objects.create_user('other')
        with override_settings(AGENT_CONCURRENCY=1), busy.question(other):
            with self.assertRaisesMessage(busy.Busy, 'answering other questions'):
                with busy.question(self.user):
                    pass
        with busy.question(self.user):  # released
            pass

    def test_one_scan_at_a_time(self):
        Subnet.objects.create(cidr='192.0.2.0/24')
        with busy.scan(), self.assertRaisesMessage(ToolError, 'Another network scan is running'):
            scan_network(self.user, {'network': '192.0.2.0/24'})

    def test_the_lock_is_released_when_the_work_fails(self):
        with self.assertRaises(RuntimeError), busy.scan():
            raise RuntimeError
        with busy.scan():
            pass


class TimeLimit(TestCase):
    def test_a_limit_above_600_seconds_is_not_used(self):
        AssistantSettings.objects.create(pk=1, time_limit=600)
        AssistantSettings.objects.filter(pk=1).update(time_limit=1800)
        self.assertEqual(time_limit(), 600)
        with override_settings(AGENT_TIME_LIMIT=5000):
            AssistantSettings.objects.all().delete()
            self.assertEqual(time_limit(), 600)

    def test_the_form_refuses_more_than_600(self):
        from infra.assistant_views import AssistantSettingsForm
        form = AssistantSettingsForm({'provider': 'off', 'time_limit': '700'})
        self.assertFalse(form.is_valid())
        self.assertIn('time_limit', form.errors)


OLD_KEY = 'old-secret-key-that-is-long-enough-for-the-check'
NEW_KEY = 'new-secret-key-that-is-long-enough-for-the-check'


class KeyRotation(TestCase):
    def test_secrets_sealed_with_an_earlier_key_open_with_the_fallback_and_are_resealed(self):
        user = User.objects.create_user('operator')
        with override_settings(SECRET_KEY=OLD_KEY):
            TwoFactor.objects.create(user=user, secret=crypto.seal('JBSWY3DPEHPK3PXP'))
            AssistantSettings.objects.create(pk=1, provider='openai', cloud=True, token=crypto.seal('sk-test'))
        with override_settings(SECRET_KEY=NEW_KEY):
            with self.assertRaises(crypto.UnreadableSecret):
                crypto.unseal(TwoFactor.objects.get().secret)
        with override_settings(SECRET_KEY=NEW_KEY, SECRET_KEY_FALLBACKS=[OLD_KEY]):
            self.assertEqual(crypto.unseal(TwoFactor.objects.get().secret), 'JBSWY3DPEHPK3PXP')
            out = StringIO()
            call_command('rotate_secrets', stdout=out)
            self.assertIn('2 secret(s) sealed', out.getvalue())
        with override_settings(SECRET_KEY=NEW_KEY):
            self.assertEqual(crypto.unseal(TwoFactor.objects.get().secret), 'JBSWY3DPEHPK3PXP')
            self.assertEqual(crypto.unseal(AssistantSettings.objects.get().token), 'sk-test')

    def test_a_secret_no_key_opens_is_reported_and_left_alone(self):
        user = User.objects.create_user('operator')
        with override_settings(SECRET_KEY=OLD_KEY):
            TwoFactor.objects.create(user=user, secret=crypto.seal('JBSWY3DPEHPK3PXP'))
        before = TwoFactor.objects.get().secret
        with override_settings(SECRET_KEY=NEW_KEY):
            err = StringIO()
            call_command('rotate_secrets', stdout=StringIO(), stderr=err)
        self.assertIn('left as they were', err.getvalue())
        self.assertEqual(TwoFactor.objects.get().secret, before)


class OutboundProxy(TestCase):
    @mock.patch.dict('os.environ', {'HTTPS_PROXY': 'http://proxy.example:3128'})
    def test_only_internet_services_use_the_proxy_of_the_environment(self):
        self.assertEqual(transport.proxies(True).proxies.get('https'), 'http://proxy.example:3128')
        self.assertEqual(transport.proxies(False).proxies, {})

    def test_cloud_providers_go_through_it_and_local_servers_do_not(self):
        from infra.assistant import model_reply
        answer = {'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}]}
        with mock.patch('infra.assistant.request_json', return_value=answer) as call:
            model_reply(('openai', 'gpt', 'https://api.openai.com/v1/chat/completions', 'key'), 's', [{'role': 'user', 'content': 'q'}])
            model_reply(('vllm', 'm', 'http://127.0.0.1:8000/v1/chat/completions', ''), 's', [{'role': 'user', 'content': 'q'}])
        self.assertEqual([item.kwargs['internet'] for item in call.call_args_list], [True, False])


class Housekeeping(TestCase):
    def test_expired_sessions_and_old_audit_entries_are_removed(self):
        Session.objects.create(session_key='a' * 32, session_data='', expire_date=timezone.now() - timedelta(days=1))
        Session.objects.create(session_key='b' * 32, session_data='', expire_date=timezone.now() + timedelta(days=1))
        old = AuditEntry.objects.create(source='web', action='changed', kind='device', object_id='1', label='old')
        AuditEntry.objects.filter(pk=old.pk).update(timestamp=timezone.now() - timedelta(days=400))
        AuditEntry.objects.create(source='web', action='changed', kind='device', object_id='1', label='new')
        out = StringIO()
        call_command('housekeeping', stdout=out)
        self.assertEqual(list(Session.objects.values_list('session_key', flat=True)), ['b' * 32])
        self.assertEqual(AuditEntry.objects.count(), 2)  # kept: retention is off by default
        call_command('housekeeping', '--audit-days', '365', stdout=out)
        self.assertEqual(sorted(AuditEntry.objects.values_list('label', flat=True)),
                         ['1 entries older than 365 days', 'new'])


@override_settings(METRICS_TOKEN='scrape-token')
class Metrics(TestCase):
    def setUp(self):
        cache.clear()

    def test_the_token_is_required(self):
        self.assertEqual(self.client.get('/metrics').status_code, 401)
        self.assertEqual(self.client.get('/metrics', HTTP_AUTHORIZATION='Bearer wrong').status_code, 401)
        with override_settings(METRICS_TOKEN=''):
            self.assertEqual(self.client.get('/metrics', HTTP_AUTHORIZATION='Bearer ').status_code, 404)

    def test_inventory_and_assistant_figures(self):
        Device.objects.create(asset_id='A-1', name='a')
        metrics.observe('assistant_questions', 42, 'answered')
        metrics.observe('assistant_questions', None, 'busy')
        with self.assertRaises(ValueError), metrics.Timer('network_scans'):
            raise ValueError
        response = self.client.get('/metrics', HTTP_AUTHORIZATION='Bearer scrape-token')
        text = response.content.decode()
        self.assertEqual(response['Content-Type'], 'text/plain; version=0.0.4; charset=utf-8')
        self.assertIn('\nyourinfra_devices 1\n', text)
        self.assertIn('yourinfra_assistant_questions_total{outcome="answered"} 1', text)
        self.assertIn('yourinfra_assistant_questions_seconds_bucket{le="30"} 0', text)
        self.assertIn('yourinfra_assistant_questions_seconds_bucket{le="60"} 1', text)
        self.assertIn('yourinfra_assistant_questions_total{outcome="busy"} 1', text)
        self.assertIn('yourinfra_assistant_questions_seconds_count 1', text)
        self.assertIn('yourinfra_network_scans_total{outcome="error"} 1', text)


class JsonLogs(TestCase):
    def test_one_parsable_object_per_line(self):
        record = logging.LogRecord('infra.auth', logging.WARNING, __file__, 1, 'sign-in failed user=%r', ('a"b',), None)
        entry = json.loads(JsonFormatter().format(record))
        self.assertEqual((entry['level'], entry['logger'], entry['message']), ('WARNING', 'infra.auth', "sign-in failed user='a\"b'"))


class AssetIdIndex(TestCase):
    def test_the_database_refuses_asset_ids_that_differ_only_in_case(self):
        Device.objects.create(asset_id='NET-09', name='a')
        other = Device.objects.create(asset_id='NET-10', name='b')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Device.objects.filter(pk=other.pk).update(asset_id='net-09')  # skips the check in the model

    def test_the_index_waits_until_older_clashes_are_renamed(self):
        with connection.cursor() as cursor:
            cursor.execute(f'DROP INDEX {schema.ASSET_ID_INDEX}')
        Device.objects.create(asset_id='NET-09', name='a')
        other = Device.objects.create(asset_id='NET-10', name='b')
        Device.objects.filter(pk=other.pk).update(asset_id='net-09')
        connection.check_constraints()  # PostgreSQL builds no index while the test's foreign keys are unchecked
        with self.assertLogs('infra.schema', 'WARNING') as logs:
            schema.asset_id_index()
        self.assertIn('net-09', logs.output[0])
        Device.objects.filter(pk=other.pk).update(asset_id='NET-10')
        schema.asset_id_index()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Device.objects.filter(pk=other.pk).update(asset_id='net-09')


@skipUnless(connection.vendor == 'sqlite', 'backup_db is for SQLite')
class BackupFile(TransactionTestCase):
    def test_the_backup_is_one_file_without_a_write_ahead_log(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'copy.sqlite3'
            call_command('backup_db', str(target), '--plain', stdout=StringIO())
            check = sqlite3.connect(target)
            try:
                self.assertEqual(check.execute('PRAGMA journal_mode').fetchone()[0], 'delete')
            finally:
                check.close()
