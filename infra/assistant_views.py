"""Model settings of the assistant, edited by administrators."""
import logging
import os
import re
import socket
from ipaddress import ip_address
from urllib.parse import urlsplit

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from . import audit
from .arpssh import forget_host_key, key_file, parse_sources
from .assistant import (CLOUD, ModelError, ReplyError, cloud_allowed, cloud_forbidden, current_values, environment_values,
                        list_models, model_config, model_reply, parse_reply, scan_forbidden)
from .auth_views import _confirmed_password, password_recent
from .crypto import UnreadableSecret, seal, unseal
from .models import AssistantSettings


log = logging.getLogger('infra.auth')


class AssistantSettingsForm(forms.ModelForm):
    new_token = forms.CharField(label='API key or token', required=False, max_length=500,
                                # Kept in the page after "Load models", so that it is not typed twice.
                                widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}, render_value=True),
                                help_text='Needed by OpenAI, DeepSeek and most external services. '
                                          'Leave blank to keep the stored one.')
    remove_token = forms.BooleanField(label='Remove the stored token', required=False)

    class Meta:
        model = AssistantSettings
        fields = ('provider', 'model', 'url', 'agent', 'time_limit', 'vision_model', 'cloud', 'scan', 'arp_hosts')
        widgets = {'arp_hosts': forms.Textarea(attrs={'rows': 3, 'spellcheck': 'false'})}
        labels = {'agent': 'Agent: works through tools and proposes changes as cards',
                  'cloud': 'Allow an external service: questions and inventory records are sent to it',
                  'scan': 'Let the agent scan recorded private networks when a person asks for it'}
        help_texts = {'time_limit': 'From 30 to 1800. Blank for the default, 90 unless the environment sets another. '
                                    'A reasoning model on a slow computer can need 600.',
                      'arp_hosts': 'One user@host or user@host:port per line. A scan reads their ARP tables over SSH.',
                      'model': 'Load the list from the server, or type the name, e.g. qwen3.5:4b.',
                      'url': 'Blank for the default on this host (from a container use host.docker.internal). '
                             'Not used by OpenAI and DeepSeek.',
                      'vision_model': 'Optional. A model that reads photos of labels, on the same server.'}

    def __init__(self, *args, need_model=True, **kwargs):
        super().__init__(*args, label_suffix='', **kwargs)
        self.need_model = need_model
        self.connection = None  # what may be asked for its model list, once it has passed the checks
        # The instance changes during validation; the token belongs to what is stored now.
        self.stored = (self.instance.provider, self.instance.url, self.instance.token) if self.instance.pk else None

    def clean_url(self):
        return self.cleaned_data['url'].strip().rstrip('/')

    def clean_arp_hosts(self):
        text = self.cleaned_data['arp_hosts'].strip()
        try:
            parse_sources(text)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from None
        return text

    def clean(self):
        data = super().clean()
        provider = data.get('provider')
        if self.errors or provider == 'off':
            return data
        if provider in CLOUD:
            data['url'] = ''
        data['token'] = self.token_for(data)
        key = data['token'] or os.getenv(CLOUD.get(provider, ('', ''))[1], '')
        connection = {**data, 'token': key, 'vision_model': ''}
        try:
            config = model_config(connection, need_model=False)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from None
        if provider not in CLOUD and not cloud_allowed(data):
            check_local(urlsplit(config[2]).hostname)
        self.connection = connection
        if self.need_model and not data.get('model'):
            self.add_error('model', 'Choose a model, or load the list first.')
        return data

    def token_for(self, data):
        """The token to store with these values. A stored one is never sent to another server."""
        if data['provider'] == 'ollama' or data['remove_token']:
            return ''
        if data['new_token']:
            return data['new_token']
        if self.stored and self.stored[:2] == (data['provider'], data['url']) and self.stored[2]:
            try:
                return unseal(self.stored[2])
            except UnreadableSecret:
                raise forms.ValidationError('The stored token cannot be read with this secret key. Enter it again.') from None
        return ''

    def offer(self, names, *, keep_current):
        """Turn the two model fields into drop-down lists."""
        self['model'].help_text = f'{len(names)} on the server.'  # the bound field has its own copy
        for field, empty in (('model', 'Choose a model'), ('vision_model', 'None')):
            current = self[field].value() or ''
            listed = [*names, current] if keep_current and current and current not in names else names
            self.fields[field].widget = forms.Select(choices=[('', empty), *((name, name) for name in listed)])

    def save(self, commit=True):
        self.instance.pk = 1
        token = self.cleaned_data.get('token', '')
        self.instance.url = self.cleaned_data['url']
        self.instance.token = seal(token) if token else ''
        return super().save(commit)


def check_local(host):
    """Refuse an address on the internet: records sent there leave the network."""
    try:
        found = {item[4][0].split('%')[0] for item in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        raise forms.ValidationError(f'The server name {host} cannot be resolved.') from None
    if any(ip_address(address).is_global for address in found):
        raise forms.ValidationError('This address is on the internet, so inventory records would leave your network. '
                                    'Tick "Allow an external service" to permit it.'
                                    if not cloud_forbidden() else
                                    'This address is on the internet, and YOURINFRA_ALLOW_CLOUD=0 forbids that.')


def models_of(connection, timeout=8):
    """(names, '') or ([], the reason the list could not be read)."""
    try:
        names = list_models(connection, timeout=timeout)
    except (ModelError, ReplyError) as exc:
        return [], str(exc)
    except OSError:
        return [], 'The server could not be reached.'
    except ValueError as exc:
        return [], str(exc)
    return names, '' if names else 'The server lists no models.'


def test_connection(data):
    """(succeeded, message) for one short request with the form's values."""
    try:
        config = model_config({**data, 'vision_model': ''})
        parse_reply(model_reply(config, 'Reply with JSON only.', [{'role': 'user', 'content': 'Return {"ok": true}'}],
                                max_tokens=64, timeout=30))
    except OSError as exc:
        return False, str(exc) if isinstance(exc, ModelError) else 'The server could not be reached.'
    except ValueError as exc:
        return False, f'The server answered, but not with usable JSON. {exc}'
    return True, f'The model {config[1]} answered.'


def saved_sources(saved):
    try:
        text = saved.arp_hosts if saved else environment_values()['arp_hosts']
        return [entry for entry in re.split(r'[\s,]+', text.strip()) if entry and parse_sources(entry)]
    except ValueError:
        return []


@sensitive_post_parameters('password', 'new_token')
@never_cache
@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
def assistant_settings(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    saved = AssistantSettings.objects.filter(pk=1).first()
    context, status, names = {}, 200, []
    initial = {} if saved else {key: value for key, value in environment_values().items() if key != 'token'}
    form = AssistantSettingsForm(instance=saved, initial=initial)
    if request.method == 'POST':
        action = request.POST.get('action')
        form = AssistantSettingsForm(request.POST, instance=saved, need_model=action != 'models')
        error = _confirmed_password(request)
        if error:
            context['error'], status = error, 400
        elif request.POST.get('forget'):
            entry = request.POST['forget']
            if entry in saved_sources(saved):
                forgotten = forget_host_key(parse_sources(entry)[0])
                log.info('ssh host key forgotten source=%s user=%r', entry, request.user.get_username())
                if forgotten:
                    audit.write('changed', 'assistant settings', '1', f'SSH host key of {entry} forgotten')
                messages.success(request, f'Host key of {entry} forgotten. The next scan trusts what it shows.'
                                 if forgotten else f'No host key of {entry} was stored.')
            return redirect('assistant_settings')
        elif action == 'reset':
            if saved:
                saved.delete()
            messages.success(request, 'Saved settings removed. The environment variables apply again.')
            return redirect('assistant_settings')
        else:
            valid = form.is_valid()
            if valid and action == 'save':
                form.save()
                messages.success(request, 'Assistant settings saved.')
                return redirect('assistant_settings')
            status = 200 if valid else 400
            if form.connection:
                names, problem = models_of(form.connection)
                if action == 'models':
                    context['tested'] = not problem
                    context['test_message'] = problem or f'{len(names)} models found. Choose one and save.'
            if valid and action in ('test', 'models') and form.cleaned_data['provider'] == 'off':
                context['error'], status = 'Choose a provider first.', 400
            elif valid and action == 'test':
                context['tested'], context['test_message'] = test_connection(form.connection)
    else:
        try:
            values = current_values()
            if values['provider'] != 'off':
                names = models_of(values, timeout=4)[0]
        except ValueError:
            pass
    if names:
        form.offer(names, keep_current=request.method != 'POST')
    context.update(saved=saved, form=form, has_token=bool(saved and saved.token), cloud_forbidden=cloud_forbidden(), scan_forbidden=scan_forbidden(),
                   ssh_key=bool(key_file()), sources=saved_sources(saved),
                   password_recent=password_recent(request))
    return render(request, 'infra/assistant_settings.html', context, status=status)
