"""Model settings of the assistant, edited by administrators."""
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

from .assistant import ModelError, cloud_allowed, environment_values, model_config, model_reply, parse_reply
from .auth_views import _confirmed_password
from .crypto import UnreadableSecret, seal, unseal
from .models import AssistantSettings


class AssistantSettingsForm(forms.ModelForm):
    new_token = forms.CharField(label='API token', required=False, max_length=500,
                                widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
                                help_text='For vLLM. Leave blank to keep the stored token.')
    remove_token = forms.BooleanField(label='Remove the stored token', required=False)

    class Meta:
        model = AssistantSettings
        fields = ('provider', 'model', 'url', 'agent', 'vision_model')
        labels = {'agent': 'Agent: works through tools and proposes changes as cards'}
        help_texts = {'model': 'The name the server lists, e.g. qwen3.5:4b or Qwen/Qwen3-8B.',
                      'url': 'Blank for the default on this host. From a container use host.docker.internal.',
                      'vision_model': 'Optional. A model that reads photos of labels, on the same server.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, label_suffix='', **kwargs)
        # The instance changes during validation; the token belongs to what is stored now.
        self.stored = (self.instance.provider, self.instance.url, self.instance.token) if self.instance.pk else None

    def clean_url(self):
        return self.cleaned_data['url'].strip().rstrip('/')

    def clean(self):
        data = super().clean()
        provider = data.get('provider')
        if self.errors or provider == 'off':
            return data
        if provider == 'openai':
            data['url'] = ''
        data['token'] = self.token_for(data)
        try:
            config = model_config({**data, 'vision_model': ''})
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from None
        if provider != 'openai' and not cloud_allowed():
            check_local(urlsplit(config[2]).hostname)
        return data

    def token_for(self, data):
        """The token to use with these values. A stored one is never sent to another server."""
        if data['provider'] != 'vllm' or data['remove_token']:
            return ''
        if data['new_token']:
            return data['new_token']
        if self.stored and self.stored[:2] == ('vllm', data['url']) and self.stored[2]:
            try:
                return unseal(self.stored[2])
            except UnreadableSecret:
                raise forms.ValidationError('The stored token cannot be read with this secret key. Enter it again.') from None
        return ''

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
                                    'Set YOURINFRA_ALLOW_CLOUD=1 in the environment to permit it.')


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


@sensitive_post_parameters('password', 'new_token')
@never_cache
@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
def assistant_settings(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    saved = AssistantSettings.objects.filter(pk=1).first()
    context, status = {'saved': saved}, 200
    initial = {} if saved else {key: value for key, value in environment_values().items() if key != 'token'}
    form = AssistantSettingsForm(instance=saved, initial=initial)
    if request.method == 'POST':
        action = request.POST.get('action')
        form = AssistantSettingsForm(request.POST, instance=saved)
        error = _confirmed_password(request)
        if error:
            context['error'], status = error, 400
        elif action == 'reset':
            if saved:
                saved.delete()
            messages.success(request, 'Saved settings removed. The environment variables apply again.')
            return redirect('assistant_settings')
        elif not form.is_valid():
            status = 400
        elif action == 'test':
            if form.cleaned_data['provider'] == 'off':
                context['error'], status = 'Choose a provider to test.', 400
            else:
                context['tested'], context['test_message'] = test_connection(form.cleaned_data)
        else:
            form.save()
            messages.success(request, 'Assistant settings saved.')
            return redirect('assistant_settings')
    context['form'] = form
    context['has_token'] = bool(saved and saved.token)
    return render(request, 'infra/assistant_settings.html', context, status=status)
