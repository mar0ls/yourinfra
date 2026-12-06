import base64
import json
import os
import re
from pathlib import Path
from typing import Literal, overload
from urllib.parse import urlsplit

from .transport import request_json

PROMPT_VERSION = 'action-v1'
PROMPT = (Path(__file__).parent / 'prompts' / f'{PROMPT_VERSION}.txt').read_text(encoding='utf-8')
DIAGNOSTIC_VERSION = 'diagnostic-v1'
FIELDS = {'lookup': {'action', 'query'}, 'status': {'action'}, 'help': {'action'},
          'move': {'action', 'query', 'rack', 'unit'}}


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


def model_config():
    provider = os.getenv('YOURINFRA_AI', 'off')
    model = os.getenv('YOURINFRA_MODEL', '')
    if provider == 'off' or not model:
        return None
    options = {
        'ollama': ('http://127.0.0.1:11434', '/api/chat', ''),
        'vllm': ('http://127.0.0.1:8000', '/v1/chat/completions', os.getenv('YOURINFRA_VLLM_TOKEN', '')),
        'openai': ('https://api.openai.com', '/v1/chat/completions', os.getenv('OPENAI_API_KEY', '')),
    }
    if provider not in options:
        raise ValueError('Unknown provider')
    default, path, token = options[provider]
    base = default if provider == 'openai' else os.getenv('YOURINFRA_AI_URL', default).rstrip('/')
    parsed = urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Invalid model URL')
    if provider == 'openai' and (os.getenv('YOURINFRA_ALLOW_CLOUD') != '1' or not token):
        raise ValueError('Cloud use is not enabled')
    return provider, model, base + path, token


def model_content(config, system, question):
    return model_reply(config, system, [{'role': 'user', 'content': question}])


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
        payload.update(response_format={'type': 'json_object'}, max_completion_tokens=max_tokens)
    result = request_json(url, token=token, data=payload, timeout=timeout, max_bytes=128_000)
    try:
        if provider == 'ollama':
            content = result['message']['content']
            finished = result.get('done_reason') in (None, 'stop')
        else:
            choice = result['choices'][0]
            content = choice['message']['content']
            finished = choice['finish_reason'] == 'stop' and not choice['message'].get('refusal')
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ValueError('Invalid provider envelope') from None
    if not finished:
        raise ValueError('Model refused or truncated the response')
    return content


def model_action(question):
    config = model_config()
    if config is None:
        return {'action': 'help'}
    system = PROMPT
    for attempt in range(2):
        content = model_content(config, system, question)
        try:
            return validated(json.loads(content))
        except (ValueError, TypeError):
            if attempt:
                raise ValueError('Model returned an invalid action') from None
            system = PROMPT + '\nPrevious response did not match the action schema; return exactly one valid object.'
    raise AssertionError('unreachable')


def diagnostic_config():
    if os.getenv('YOURINFRA_AGENT') != '1' or os.getenv('YOURINFRA_AI') != 'ollama':
        return None
    try:
        config = model_config()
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
    data = json.loads(model_content(config, prompt, question))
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
    if os.getenv('YOURINFRA_AGENT') != '1':
        return None
    try:
        return model_config()
    except ValueError:
        return None


def vision_config():
    """The agent's provider with YOURINFRA_VISION_MODEL, a model that reads photos, or None."""
    config = agent_config()
    model = os.getenv('YOURINFRA_VISION_MODEL', '')
    if not config or not model:
        return None
    provider, _, url, token = config
    return provider, model, url, token
