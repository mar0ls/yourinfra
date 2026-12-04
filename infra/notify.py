"""Outbound delivery for the attention digest: ntfy and SMTP e-mail."""
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_ntfy_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('The ntfy URL must be an http or https address.')
    if parsed.username or parsed.password:
        raise ValueError('The ntfy URL must not contain a username or password.')
    return url


def parse_recipients(value):
    recipients = [item.strip() for item in (value or '').split(',') if item.strip()]
    for address in recipients:
        try:
            validate_email(address)
        except ValidationError as exc:
            raise ValueError(f'Not an e-mail address: {address}') from exc
    return recipients


def send_ntfy(url, token, message, *, title='YourInfra attention'):
    url = check_ntfy_url(url)
    headers = {'Title': title, 'Tags': 'warning', 'Priority': 'default', 'Content-Type': 'text/plain; charset=utf-8'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = Request(url, data=message.encode('utf-8'), headers=headers, method='POST')
    # Ignore proxies and redirects, as the other outbound requests do.
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=10) as response:
        response.read(1024)


def send_email(recipients, message, *, title='YourInfra attention'):
    send_mail(title, message, settings.DEFAULT_FROM_EMAIL, recipients, fail_silently=False)
