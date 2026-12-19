import hashlib
import json
import socket
import ssl
from http.client import HTTPException, HTTPSConnection
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _pinned_connection(fingerprint):
    expected = fingerprint.lower().replace(':', '')

    class PinnedHTTPSConnection(HTTPSConnection):
        def connect(self):
            context = ssl._create_unverified_context()
            sock = socket.create_connection((self.host, self.port), self.timeout)
            self.sock = context.wrap_socket(sock, server_hostname=self.host)
            actual = hashlib.sha256(self.sock.getpeercert(binary_form=True) or b'').hexdigest()
            if actual != expected:
                raise URLError(f'TLS certificate fingerprint mismatch (expected {expected}, got {actual}).')

    return PinnedHTTPSConnection


class _PinnedHTTPSHandler(HTTPSHandler):
    def __init__(self, fingerprint):
        super().__init__()
        self._connection_class = _pinned_connection(fingerprint)

    def https_open(self, req):
        return self.do_open(self._connection_class, req)


def proxies(internet):
    """Services on the internet go through HTTPS_PROXY and NO_PROXY of the environment; servers on the LAN never do."""
    return ProxyHandler() if internet else ProxyHandler({})


def request_json(url, *, token='', data=None, timeout=8, max_bytes=4_000_000, headers=None, fingerprint=None,
                 internet=False, form=None):
    """GET, or POST `data` as JSON or `form` as form fields, and return the JSON answer."""
    merged = {'Accept': 'application/json'}
    if token:
        merged['Authorization'] = f'Bearer {token}'
    if headers:
        merged.update(headers)
    body = None
    if data is not None:
        merged['Content-Type'] = 'application/json'
        body = json.dumps(data).encode()
    elif form is not None:
        merged['Content-Type'] = 'application/x-www-form-urlencoded'
        body = urlencode(form).encode()
    request = Request(url, data=body, headers=merged)
    handlers = [proxies(internet), NoRedirect()]
    if fingerprint:
        handlers.append(_PinnedHTTPSHandler(fingerprint))
    try:
        with build_opener(*handlers).open(request, timeout=timeout) as response:
            body = response.read(max_bytes + 1)
    except HTTPException as exc:
        # Not an OSError, so callers would miss it.
        raise URLError(f'Invalid HTTP exchange: {type(exc).__name__}') from None
    if len(body) > max_bytes:
        raise ValueError('Upstream body limit exceeded')
    try:
        return json.loads(body)
    except RecursionError:
        raise ValueError('Upstream body is nested too deeply') from None


def request_text(url, *, timeout=5, max_bytes=1024, internet=False):
    """GET a short plain-text answer, without redirects. Returns (status, text)."""
    request = Request(url, headers={'Accept': 'text/plain', 'User-Agent': 'YourInfra'})
    try:
        with build_opener(proxies(internet), NoRedirect()).open(request, timeout=timeout) as response:
            return response.status, response.read(max_bytes).decode('utf-8', 'replace')
    except HTTPError as exc:
        return exc.code, ''
    except HTTPException as exc:
        raise URLError(f'Invalid HTTP exchange: {type(exc).__name__}') from None
