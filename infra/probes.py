"""Our own probes for the open ports Nerva leaves without a name: a web or RTSP request and the TLS certificate.

Only for hosts a scan was asked to look at. Nothing is logged in to, redirects are not followed, and
what comes back is cut to plain words by the caller.
"""
import re
import socket
import ssl
import time

from cryptography import x509
from cryptography.x509.oid import NameOID

TIMEOUT = 3
LIMIT = 65536
# What usually listens on a port. Shown with a question mark: it says nothing about what really does.
USUAL = {21: 'ftp', 23: 'telnet', 25: 'smtp', 53: 'dns', 110: 'pop3', 139: 'netbios-ssn', 143: 'imap', 389: 'ldap',
         445: 'smb', 515: 'lpd printer', 548: 'afp', 554: 'rtsp', 631: 'ipp printer', 1433: 'mssql', 1883: 'mqtt',
         2049: 'nfs', 3306: 'mysql', 3389: 'rdp', 5432: 'postgresql', 5900: 'vnc', 5985: 'winrm', 6379: 'redis',
         27017: 'mongodb'}
SILENT = (139, 515)  # a web request there is noise


def exchange(address, port, request, secure):
    """(first bytes of the answer, certificate name), or (b'', '') when there is none."""
    deadline = time.monotonic() + TIMEOUT
    answer, certificate = b'', ''
    try:
        with socket.create_connection((address, port), timeout=TIMEOUT) as plain_socket:
            connection = plain_socket
            if secure:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # to identify, not to trust
                connection = context.wrap_socket(plain_socket)
                certificate = common_name(connection.getpeercert(binary_form=True))
            connection.sendall(request)
            while len(answer) < LIMIT and time.monotonic() < deadline:
                part = connection.recv(8192)
                if not part:
                    break
                answer += part
    except (OSError, ValueError):
        pass  # keep what arrived before the port gave up
    return answer, certificate


def common_name(der):
    try:
        names = x509.load_der_x509_certificate(der).subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return str(names[0].value) if names else ''
    except (ValueError, TypeError):
        return ''


def header(text, name):
    found = re.search(rf'^{name}:[ \t]*(.+?)\r?$', text, re.IGNORECASE | re.MULTILINE)
    return found[1] if found else ''


def web(address, port, secure):
    request = f'GET / HTTP/1.1\r\nHost: {address}\r\nUser-Agent: YourInfra\r\nConnection: close\r\n\r\n'.encode()
    answer, certificate = exchange(address, port, request, secure)
    text = answer.decode('utf-8', 'replace')
    scheme = 'https' if secure else 'http'
    if not text.startswith('HTTP/'):
        return f'tls {certificate}' if certificate else ''
    if not secure and 'sent to HTTPS' in text:  # a TLS port that refused us for lack of a server name
        return ' '.join(filter(None, ('https', header(text, 'Server'))))
    title = re.search(r'<title[^>]*>([^<]{1,200})', text, re.IGNORECASE)
    product = 'Plex Media Server' if header(text, 'X-Plex-Protocol') else ''
    return ' '.join(filter(None, (scheme, product or header(text, 'Server'), title[1].strip() if title else '',
                                  certificate if not title and not product else '')))


def rtsp(address, port):
    answer, _ = exchange(address, port, f'OPTIONS rtsp://{address}:{port}/ RTSP/1.0\r\nCSeq: 1\r\n\r\n'.encode(), False)
    text = answer.decode('utf-8', 'replace')
    return ' '.join(filter(None, ('rtsp', header(text, 'Server')))) if text.startswith('RTSP/') else ''


def identify(address, port):
    """'https nginx Admin' from what the port answers, else 'lpd printer?' from its number, else ''."""
    if port not in SILENT:
        if port == 554:
            found = rtsp(address, port)
        else:
            found = web(address, port, True) or web(address, port, False)
        if found:
            return found
    return f'{USUAL[port]}?' if port in USUAL else ''
