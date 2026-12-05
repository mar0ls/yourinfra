"""Response headers, a request size limit, write conflicts and a connection warning."""
import logging

from django.db import IntegrityError, OperationalError
from django.http import HttpResponse, JsonResponse
from django.http.request import split_domain_port
from django.template.loader import render_to_string

log = logging.getLogger('infra.writes')
# Fragments of the messages SQLite and PostgreSQL give when another writer was in the way.
BUSY = ('database is locked', 'database table is locked', 'deadlock detected', 'could not serialize')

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


class WriteConflicts:
    """A write that lost a race answers 409 or 503, not 500."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, IntegrityError):
            status, message = 409, 'Another change was saved at the same time. Reload and try again.'
        elif isinstance(exception, OperationalError) and any(text in str(exception).lower() for text in BUSY):
            status, message = 503, 'The database is busy. Try again in a moment.'
        else:
            return None
        log.warning('write refused status=%s path=%r error=%r', status, request.path, str(exception)[:300])
        if request.path_info.startswith('/api/'):
            response = JsonResponse({'detail': message}, status=status)
        else:
            response = HttpResponse(render_to_string('conflict.html', {'message': message}), status=status)
        if status == 503:
            response['Retry-After'] = '1'
        return response


def connection(request):
    """Template variable: true when the page is not encrypted and not opened on this computer."""
    host = split_domain_port(request.get_host())[0]
    return {'insecure_connection': not request.is_secure() and host not in LOOPBACK_HOSTS}
