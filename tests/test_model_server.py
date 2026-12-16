import io
import json
from http.client import BadStatusLine
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from infra import agent
from infra.assistant import ModelError, ReplyError, config_problem, model_config, model_reply, parse_reply
from infra.models import Address, Device, Rack
from infra.transport import request_json

VLLM = {'YOURINFRA_AI': 'vllm', 'YOURINFRA_MODEL': 'm', 'YOURINFRA_AGENT': '1',
        'YOURINFRA_AI_URL': 'http://127.0.0.1:8000/v1'}
CONFIG = ('vllm', 'm', 'http://127.0.0.1:8000/v1/chat/completions', '')


def chat(content, finish='stop'):
    return {'choices': [{'finish_reason': finish, 'message': {'content': content}}]}


def refused(code):
    return HTTPError(CONFIG[2], code, 'error', {}, io.BytesIO(b'{"message": "no"}'))


@patch.dict('os.environ', VLLM)
class ConfigTests(SimpleTestCase):
    def test_base_url_may_end_with_v1(self):
        self.assertEqual(model_config()[2], CONFIG[2])

    def test_problems_are_named(self):
        for env in ({'YOURINFRA_AI_URL': 'http://127.0.0.1:abc'}, {'YOURINFRA_AI_URL': '127.0.0.1:8000'},
                    {'YOURINFRA_MODEL': ''}, {'YOURINFRA_AI': 'lmstudio'}):
            with self.subTest(env), patch.dict('os.environ', env):
                self.assertTrue(config_problem())

    def test_openai_refuses_a_custom_url(self):
        env = {'YOURINFRA_AI': 'openai', 'YOURINFRA_ALLOW_CLOUD': '1', 'OPENAI_API_KEY': 'k'}
        with patch.dict('os.environ', env):
            self.assertIn('YOURINFRA_AI=vllm', config_problem())


class ReplyTests(SimpleTestCase):
    def test_reasoning_before_the_object_is_dropped(self):
        for text in ('<think>a {b}</think>\n{"tool": "x"}', 'a {b}</think>```json\n{"tool": "x"}\n```'):
            self.assertEqual(parse_reply(text), {'tool': 'x'})

    def test_think_tags_inside_the_object_are_kept(self):
        text = json.dumps({'summary': 'a </think> b'})
        self.assertEqual(parse_reply(text)['summary'], 'a </think> b')

    def test_empty_content_is_an_error(self):
        for content in (None, '', [{'type': 'text', 'text': '{}'}]):
            with self.subTest(content), patch('infra.assistant.request_json', return_value=chat(content)):
                with self.assertRaises(ReplyError):
                    model_reply(CONFIG, 's', [{'role': 'user', 'content': 'q'}])

    def test_rejected_optional_fields_are_retried_without(self):
        with patch('infra.assistant.request_json', side_effect=[refused(400), chat('{}')]) as wire:
            self.assertEqual(model_reply(CONFIG, 's', [{'role': 'user', 'content': 'q'}]), '{}')
        self.assertEqual(set(wire.call_args.kwargs['data']), {'model', 'stream', 'messages', 'max_tokens'})

    def test_http_status_is_reported(self):
        with patch('infra.assistant.request_json', side_effect=refused(404)), self.assertLogs('infra.assistant'):
            with self.assertRaisesMessage(ModelError, 'HTTP 404'):
                model_reply(CONFIG, 's', [{'role': 'user', 'content': 'q'}])

    def test_broken_http_is_an_os_error(self):
        with patch('urllib.request.OpenerDirector.open', side_effect=BadStatusLine('x')):
            with self.assertRaises(URLError):
                request_json('http://127.0.0.1:1')


@patch.dict('os.environ', VLLM)
class AssistantPageTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', 'a@example.org', 'long-enough-password'))

    def test_reasoning_only_answer_does_not_crash(self):
        with patch('infra.assistant.request_json', return_value=chat(None)):
            response = self.client.post('/assistant/', {'question': 'what is here?'})
        self.assertContains(response, 'The model returned no text.')

    def test_configuration_problem_is_shown(self):
        with patch.dict('os.environ', {'YOURINFRA_AI_URL': 'nonsense'}):
            self.assertContains(self.client.get('/assistant/'), 'YOURINFRA_AI_URL must be')

    def test_check_model(self):
        out = io.StringIO()
        with patch('infra.assistant.request_json', return_value=chat('{"ok": true}')):
            call_command('check_model', stdout=out)
        self.assertIn('OK', out.getvalue())
        with patch.dict('os.environ', {'YOURINFRA_AI': 'off'}), self.assertRaises(CommandError):
            call_command('check_model', stdout=io.StringIO())


class SearchQueryTests(TestCase):
    def test_a_field_prefix_in_the_query_is_ignored(self):
        device = Device.objects.create(asset_id='NAS-01', name='storage')
        Address.objects.create(device=device, ip='192.0.2.30', mac='02:00:5e:00:53:01')
        user = User.objects.create_superuser('admin', 'a@example.org', 'long-enough-password')
        for query in ('ip=192.0.2.30', 'IP: 192.0.2.30', 'ip:192.0.2.30', 'mac=02:00:5e:00:53:01', '02:00:5e:00:53:01', 'asset_id=NAS-01'):
            with self.subTest(query):
                self.assertEqual(len(agent.search_devices(user, {'query': query})['devices']), 1)


class OddInputTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', 'a@example.org', 'long-enough-password'))

    def test_extreme_values_do_not_crash(self):
        rack = Rack.objects.create(name='A', location='L', units=4)
        for url in ('/audit/?from=0001-01-01', '/audit/?to=9999-12-31', f'/racks/{rack.pk}/?place={"1" * 5000}'):
            with self.subTest(url[:40]):
                self.assertEqual(self.client.get(url).status_code, 200)

    @patch.dict('os.environ', VLLM)
    def test_an_infinite_tool_argument_is_refused(self):
        replies = [chat('{"tool": "next_asset_id", "args": {"prefix": "DEV", "count": 1e999}}'),
                   chat('{"tool": "finish", "args": {"summary": "done"}}')]
        with patch('infra.assistant.request_json', side_effect=replies):
            self.assertContains(self.client.post('/assistant/', {'question': 'next id?'}), 'done')
