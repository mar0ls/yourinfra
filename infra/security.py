"""Response headers, a request size limit and a connection warning."""
from django.http import HttpResponse
from django.http.request import split_domain_port

MAX_REQUEST_BYTES = 1024 * 1024
LOOPBACK_HOSTS = {'localhost', '127.0.0.1', '[::1]'}
# Everything is served from this origin; scripts and styles are separate files.
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                           "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")


class RequestSizeLimit:
    """Refuse large bodies before Django spools an upload to disk; the largest legitimate one is a 64 KiB CSV."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            length = int(request.META.get('CONTENT_LENGTH') or 0)
        except ValueError:
            length = 0
        if length > MAX_REQUEST_BYTES:
            return HttpResponse('Request too large.', status=413, content_type='text/plain; charset=utf-8')
        return self.get_response(request)


class SecurityHeaders:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault('Content-Security-Policy', CONTENT_SECURITY_POLICY)
        response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
        if request.user.is_authenticated and response.get('Content-Type', '').startswith('text/html'):
            response.headers.setdefault('Cache-Control', 'private, no-store')
        return response


def connection(request):
    """Template variable: true when the page is not encrypted and not opened on this computer."""
    host = split_domain_port(request.get_host())[0]
    return {'insecure_connection': not request.is_secure() and host not in LOOPBACK_HOSTS}
