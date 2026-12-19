import base64
import json
import logging
import os
import re
from pathlib import Path
from typing import Literal, overload
from urllib.error import HTTPError
from urllib.parse import urlsplit

from django.conf import settings

from .arpssh import parse_sources
from .crypto import UnreadableSecret, unseal
from .models import AssistantSettings
from .transport import request_json

PROMPT_VERSION = 'action-v1'
PROMPT = (Path(__file__).parent / 'prompts' / f'{PROMPT_VERSION}.txt').read_text(encoding='utf-8')
DIAGNOSTIC_VERSION = 'diagnostic-v1'
FIELDS = {'lookup': {'action', 'query'}, 'status': {'action'}, 'help': {'action'},
          'move': {'action', 'query', 'rack', 'unit'}}


logger = logging.getLogger(__name__)
# Services on the internet with a fixed address. Anything else that speaks the OpenAI API is `vllm`.
CLOUD = {'openai': ('https://api.openai.com', 'OPENAI_API_KEY'),
         'deepseek': ('https://api.deepseek.com', 'DEEPSEEK_API_KEY')}
THINKING = re.compile(r'\A(?:\s*<think>)?.*?</think>', re.S)


class ModelError(OSError):
    """The model server refused the request; the message is safe to show."""


class ReplyError(ValueError):
    """The server answered, but without usable text; the message is safe to show."""


def parse_reply(content):
    """The JSON object of a reply, also after reasoning text or inside a Markdown code block."""
    text = content.strip()
    if '</think>' in text and not text.startswith('{'):
        text = THINKING.sub('', text, count=1).strip()
    fenced = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', text, re.S)
    return json.loads(fenced[1] if fenced else text)


def direct_action(question):
    move = re.fullmatch(r'move\s+(\S+)\s+(.+?)\s+U(\d{1,3})', question, re.I)
    if move:
        return {'action': 'move', 'query': move[1], 'rack': move[2], 'unit': int(move[3])}
    if question.casefold() in ('status', "what's down", "what's down?"):
        return {'action': 'status'}
    lookup = re.fullmatch(r'(?:search|lookup)\s+(.+)', question, re.I)
    if lookup:
        return {'action': 'lookup', 'query': lookup[1]}
    return None


def validated(action):
    if not isinstance(action, dict) or not isinstance(action.get('action'), str):
        raise ValueError('Invalid action object')
    expected = FIELDS.get(action['action'])
    if expected is None or set(action) != expected:
        raise ValueError('Invalid action fields')
    for key in ('query', 'rack'):
        if key in action:
            value = action[key]
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 120:
                raise ValueError('Invalid action identifier')
            action[key] = value.strip()
    if 'unit' in action and (type(action['unit']) is not int or not 1 <= action['unit'] <= 999):
        raise ValueError('Invalid rack unit')
    return action


def environment_values():
    provider = os.getenv('YOURINFRA_AI', '') or 'off'
    token = 'YOURINFRA_VLLM_TOKEN' if provider == 'vllm' else CLOUD.get(provider, ('', ''))[1]
    return {'provider': provider, 'model': os.getenv('YOURINFRA_MODEL', ''), 'url': os.getenv('YOURINFRA_AI_URL', ''),
            'token': os.getenv(token, '') if token else '', 'agent': os.getenv('YOURINFRA_AGENT') == '1',
            'vision_model': os.getenv('YOURINFRA_VISION_MODEL', ''), 'cloud': False,
            'scan': os.getenv('YOURINFRA_SCAN') != '0', 'arp_hosts': os.getenv('YOURINFRA_ARP_HOSTS', '')}


def current_values():
    """The settings saved in the application, or else the environment."""
    saved = AssistantSettings.objects.filter(pk=1).first()
    if saved is None:
        return environment_values()
    token = ''
    if saved.token:
        try:
            token = unseal(saved.token)
        except UnreadableSecret:
            raise ValueError('The stored API token cannot be read with this secret key. Enter it again.') from None
    elif saved.provider in CLOUD:
        token = os.getenv(CLOUD[saved.provider][1], '')
    return {'provider': saved.provider, 'model': saved.model, 'url': saved.url, 'token': token,
            'agent': saved.agent, 'vision_model': saved.vision_model, 'cloud': saved.cloud, 'scan': saved.scan,
            'arp_hosts': saved.arp_hosts}


def cloud_forbidden():
    return os.getenv('YOURINFRA_ALLOW_CLOUD') == '0'


def cloud_allowed(values=None):
    """Whether records may leave the network: the environment decides, or else the saved consent."""
    if cloud_forbidden():
        return False
    return os.getenv('YOURINFRA_ALLOW_CLOUD') == '1' or bool(values and values.get('cloud'))


def scan_forbidden():
    return os.getenv('YOURINFRA_SCAN') == '0'


def scan_enabled():
    if scan_forbidden():
        return False
    try:
        return bool(current_values()['scan'])
    except ValueError:
        return False


def time_limit():
    """Seconds one question may take: the saved setting, or else YOURINFRA_AGENT_TIME_LIMIT, at most 600."""
    saved = AssistantSettings.objects.filter(pk=1).values_list('time_limit', flat=True).first()
    return min(max(saved or settings.AGENT_TIME_LIMIT, 30), settings.MAX_AGENT_TIME_LIMIT)


def arp_sources():
    try:
        return parse_sources(current_values()['arp_hosts'])
    except ValueError:
        return []


def model_config(values=None, *, need_model=True):
    """(provider, model, endpoint, token), None when off. Raises ValueError with the reason."""
    values = values or current_values()
    provider, model = values['provider'], values['model']
    if provider == 'off':
        return None
    options = {
        'ollama': ('http://127.0.0.1:11434', '/api/chat'),
        'vllm': ('http://127.0.0.1:8000', '/v1/chat/completions'),
        **{name: (address, '/v1/chat/completions') for name, (address, _) in CLOUD.items()},
    }
    if provider not in options:
        raise ValueError(f'YOURINFRA_AI must be off, {", ".join(options)}.')
    if need_model and not model:
        raise ValueError('The model name is not set (YOURINFRA_MODEL).')
    default, path = options[provider]
    token, configured = values['token'], values['url']
    if provider in CLOUD:
        host = urlsplit(default).hostname
        # Refused rather than ignored: records meant for a local server must not go to the cloud.
        if configured:
            raise ValueError(f'YOURINFRA_AI={provider} always means {host}. For vLLM or another '
                             'OpenAI-compatible server set YOURINFRA_AI=vllm.')
        if not cloud_allowed(values):
            raise ValueError(f'{host} is outside your network. Allow an external service in Assistant settings, '
                             'or set YOURINFRA_ALLOW_CLOUD=1.')
        if not token:
            raise ValueError(f'{host} needs an API key: enter it in Assistant settings or set {CLOUD[provider][1]}.')
    base = (configured or default).rstrip('/')
    if provider == 'vllm':
        base = base.removesuffix('/v1')  # OpenAI clients write the base URL with it
    try:
        parsed = urlsplit(base)
        _ = parsed.port  # raises on a port that is not a number
    except ValueError:
        parsed = None
    if not parsed or parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username \
            or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('The server address must be a plain http:// or https:// address (YOURINFRA_AI_URL).')
    return provider, model, base + path, token


def config_problem():
    """Why the configured model cannot be used, or ''."""
    try:
        model_config()
    except ValueError as exc:
        return str(exc)
    return ''


def list_models(values, *, timeout=8):
    """The model names the server offers. Nothing but the API key is sent."""
    provider, _, url, token = model_config(values, need_model=False)
    url = url.replace('/api/chat', '/api/tags') if provider == 'ollama' else url.replace('/chat/completions', '/models')
    try:
        result = request_json(url, token=token, timeout=timeout, internet=provider in CLOUD)
    except HTTPError as exc:
        hint = ' Check the API key.' if exc.code in (401, 403) else ''
        raise ModelError(f'The server answered HTTP {exc.code} to the model list.{hint}') from None
    try:
        names = [item['name' if provider == 'ollama' else 'id']
                 for item in result['models' if provider == 'ollama' else 'data']]
    except (KeyError, TypeError):
        raise ReplyError('The server did not answer with a list of models.') from None
    return sorted({name for name in names if isinstance(name, str) and 0 < len(name) <= 200})


def model_content(config, system, question):
    return model_reply(config, system, [{'role': 'user', 'content': question}], timeout=time_limit())


def model_reply(config, system, messages, *, max_tokens=256, timeout=20, context=None, images=()):
    provider, model, url, token = config
    messages = list(messages)
    if images:
        last = dict(messages[-1])
        encoded = [(mime, base64.b64encode(data).decode()) for mime, data in images]
        if provider == 'ollama':
            last['images'] = [data for _, data in encoded]
        else:
            last['content'] = [{'type': 'text', 'text': last['content']}, *(
                {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}} for mime, data in encoded)]
        messages[-1] = last
    payload = {'model': model, 'stream': False, 'messages': [{'role': 'system', 'content': system}, *messages]}
    if provider == 'ollama':
        options = {'num_predict': max_tokens, 'temperature': 0}
        if context:
            options['num_ctx'] = context
        payload.update(format='json', think=False, options=options)
    else:
        limit = 'max_tokens' if provider == 'deepseek' else 'max_completion_tokens'
        payload.update({'response_format': {'type': 'json_object'}, limit: max_tokens})
    if provider == 'vllm':
        # Thinking would use up max_tokens before the JSON starts.
        payload['chat_template_kwargs'] = {'enable_thinking': False}
    try:
        result = _post(provider, url, token, payload, timeout)
    except HTTPError as exc:
        detail = exc.read(2000).decode('utf-8', 'replace')
        logger.warning('Model server %s answered HTTP %s: %s', url, exc.code, detail)
        hint = {401: 'Check the API token.', 403: 'Check the API token.',
                404: 'Check YOURINFRA_AI_URL and YOURINFRA_MODEL.'}.get(exc.code, 'The server log has its answer.')
        raise ModelError(f'The model server answered HTTP {exc.code}. {hint}') from None
    try:
        if provider == 'ollama':
            content = result['message']['content']
            finished = result.get('done_reason') in (None, 'stop')
        else:
            choice = result['choices'][0]
            content = choice['message']['content']
            finished = choice['finish_reason'] == 'stop' and not choice['message'].get('refusal')
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ReplyError('The answer is not a chat completion.') from None
    if not finished:
        raise ReplyError('The model refused or its answer was cut off.')
    # A reasoning parser can leave content empty and put everything in a separate field.
    if not isinstance(content, str) or not content.strip():
        raise ReplyError('The model returned no text.')
    return content


def _post(provider, url, token, payload, timeout):
    try:
        return request_json(url, token=token, data=payload, timeout=timeout, max_bytes=128_000,
                            internet=provider in CLOUD)
    except HTTPError as exc:
        if provider != 'vllm' or exc.code not in (400, 422):
            raise
    # Some OpenAI-compatible servers reject the optional fields; try once without them.
    plain = {key: value for key, value in payload.items()
             if key not in ('response_format', 'chat_template_kwargs', 'max_completion_tokens')}
    plain['max_tokens'] = payload['max_completion_tokens']
    return request_json(url, token=token, data=plain, timeout=timeout, max_bytes=128_000)


def model_action(question):
    config = model_config()
    if config is None:
        return {'action': 'help'}
    system = PROMPT
    for attempt in range(2):
        content = model_content(config, system, question)
        try:
            return validated(parse_reply(content))
        except (ValueError, TypeError):
            if attempt:
                raise ValueError('Model returned an invalid action') from None
            system = PROMPT + '\nPrevious response did not match the action schema; return exactly one valid object.'
    raise AssertionError('unreachable')


def diagnostic_config():
    try:
        values = current_values()
        if not values['agent'] or values['provider'] != 'ollama':
            return None
        config = model_config(values)
        if config and urlsplit(config[2]).hostname in ('127.0.0.1', '::1'):
            return config
    except ValueError:
        pass
    return None


@overload
def diagnostic_action(config, question: str, stage: Literal['lookup']) -> str | None: ...


@overload
def diagnostic_action(config, question: str, stage: Literal['history']) -> int: ...


def diagnostic_action(config, question, stage):
    prompt = (Path(__file__).parent / 'prompts' / f'{DIAGNOSTIC_VERSION}-{stage}.txt').read_text(encoding='utf-8')
    data = parse_reply(model_content(config, prompt, question))
    if not isinstance(data, dict):
        raise ValueError('Invalid diagnostic action')
    if stage == 'lookup' and data == {'action': 'clarify'}:
        return None
    if stage == 'lookup' and set(data) == {'action', 'query'} and data['action'] == 'find_device':
        query = data['query']
        if isinstance(query, str) and 1 <= len(query.strip()) <= 120 and query.strip().casefold() in question.casefold():
            return query.strip()
    if stage == 'history' and set(data) == {'action', 'hours'} and data['action'] == 'read_history':
        hours = data['hours']
        if type(hours) is int and 1 <= hours <= 168:
            return hours
    raise ValueError('Invalid diagnostic action')


def agent_config():
    """The model for the agent, which reads the inventory. A cloud provider still needs YOURINFRA_ALLOW_CLOUD."""
    try:
        values = current_values()
        return model_config(values) if values['agent'] else None
    except ValueError:
        return None


def vision_config():
    """The agent's provider with the model that reads photos, or None."""
    config = agent_config()
    model = current_values()['vision_model'] if config else ''
    if not model:
        return None
    provider, _, url, token = config
    return provider, model, url, token
