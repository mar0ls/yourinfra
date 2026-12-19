import os
from ipaddress import ip_network
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.getenv('YOURINFRA_DEBUG') == '1'
SECRET_KEY = os.getenv('YOURINFRA_SECRET_KEY', '')
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured('Set YOURINFRA_SECRET_KEY or opt into local YOURINFRA_DEBUG=1.')
    SECRET_KEY = 'django-insecure-yourinfra-local-development-only'
elif not DEBUG and len(SECRET_KEY) < 32:
    raise ImproperlyConfigured('YOURINFRA_SECRET_KEY must be at least 32 characters long.')
ALLOWED_HOSTS = os.getenv('YOURINFRA_HOSTS', 'localhost,127.0.0.1,[::1]').split(',')
# Reverse proxies whose X-Forwarded-For is believed, as addresses or networks.
TRUSTED_PROXIES = [ip_network(item.strip())
                   for item in os.getenv('YOURINFRA_TRUSTED_PROXIES', '').split(',') if item.strip()]
ROOT_URLCONF = 'infra.urls'
INSTALLED_APPS = [
    'infra', 'django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes',
    'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles',
]
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware', 'infra.security.ApiErrors', 'infra.security.RequestSizeLimit',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware', 'infra.audit.AuditMiddleware',
    'infra.security.SecurityHeaders', 'infra.security.WriteConflicts', 'infra.ratelimit.RateLimit',
    'infra.two_factor.TwoFactorGate',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'APP_DIRS': True,
              'OPTIONS': {'context_processors': ['django.template.context_processors.request',
                                                  'django.contrib.auth.context_processors.auth',
                                                  'django.contrib.messages.context_processors.messages',
                                                  'infra.security.connection']}}]
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3',
                         'NAME': os.getenv('YOURINFRA_DB', str(BASE_DIR / 'yourinfra.sqlite3')),
                         # A transaction takes the write lock when it starts and others wait for it. Taking it
                         # later fails at once with "database is locked" when two requests write together.
                         'OPTIONS': {'transaction_mode': 'IMMEDIATE', 'timeout': 20}}}
if os.getenv('POSTGRES_HOST'):
    DATABASES['default'] = {'ENGINE': 'django.db.backends.postgresql', 'HOST': os.environ['POSTGRES_HOST'],
                            'NAME': os.getenv('POSTGRES_DB', 'yourinfra'), 'USER': os.getenv('POSTGRES_USER', 'yourinfra'),
                            'PASSWORD': os.environ['POSTGRES_PASSWORD'], 'PORT': os.getenv('POSTGRES_PORT', '5432')}
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
# File-based so that all gunicorn workers share the sign-in throttle.
CACHE_DIR = os.getenv('YOURINFRA_CACHE_DIR', str(BASE_DIR / 'var' / 'cache'))
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache', 'LOCATION': CACHE_DIR,
                      'OPTIONS': {'MAX_ENTRIES': 10_000}},
          # Separate, so that culling request counters never drops a sign-in lockout.
          'limits': {'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
                     'LOCATION': os.path.join(CACHE_DIR, 'limits'), 'OPTIONS': {'MAX_ENTRIES': 5_000}}}


def _count(name, default):
    try:
        value = int(os.getenv(name, '') or default)
    except ValueError as exc:
        raise ImproperlyConfigured(f'{name} must be a number.') from exc
    if value < 0:
        raise ImproperlyConfigured(f'{name} cannot be negative.')
    return value


# Requests per minute; 0 turns a limit off.
RATE_LIMIT = _count('YOURINFRA_RATE_LIMIT', 600)                # per client address
API_RATE_LIMIT = _count('YOURINFRA_API_RATE_LIMIT', 120)        # per API account
ASSISTANT_RATE_LIMIT = _count('YOURINFRA_ASSISTANT_RATE_LIMIT', 20)  # questions per account
AGENT_TIME_LIMIT = _count('YOURINFRA_AGENT_TIME_LIMIT', 90)         # seconds for one agent question
API_FAILURE_LIMIT = 20                                          # refused tokens per address in five minutes
REQUIRE_TWO_FACTOR = os.getenv('YOURINFRA_REQUIRE_2FA') == '1'
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {'line': {'format': '%(asctime)s %(levelname)s %(name)s %(message)s'}},
    'handlers': {'console': {'class': 'logging.StreamHandler', 'formatter': 'line'}},
    'loggers': {'infra': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
                # Without this, an unhandled error leaves no trace when DEBUG is off.
                'django.request': {'handlers': ['console'], 'level': 'ERROR', 'propagate': False}},
}
USE_TZ = True
LANGUAGE_CODE = 'en'
TIME_ZONE = 'Europe/Warsaw'
STATIC_URL = '/static/'
STATIC_ROOT = os.getenv('YOURINFRA_STATIC_ROOT', str(BASE_DIR / 'staticfiles'))
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage' if not DEBUG
                               else 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
# Optional outbound channels for the attention digest (notify_attention).
YOURINFRA_NTFY_URL = os.getenv('YOURINFRA_NTFY_URL', '')
YOURINFRA_NTFY_TOKEN = os.getenv('YOURINFRA_NTFY_TOKEN', '')
YOURINFRA_NOTIFY_EMAIL_TO = os.getenv('YOURINFRA_NOTIFY_EMAIL_TO', '')
YOURINFRA_PUBLIC_URL = os.getenv('YOURINFRA_PUBLIC_URL', '')
EMAIL_HOST = os.getenv('YOURINFRA_SMTP_HOST', '')
try:
    EMAIL_PORT = int(os.getenv('YOURINFRA_SMTP_PORT', '587') or '587')
except ValueError as exc:
    raise ImproperlyConfigured('YOURINFRA_SMTP_PORT must be a number.') from exc
EMAIL_HOST_USER = os.getenv('YOURINFRA_SMTP_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('YOURINFRA_SMTP_PASSWORD', '')
EMAIL_USE_TLS = os.getenv('YOURINFRA_SMTP_TLS') == '1'
EMAIL_USE_SSL = os.getenv('YOURINFRA_SMTP_SSL') == '1'
if EMAIL_USE_TLS and EMAIL_USE_SSL:
    raise ImproperlyConfigured('Set only one of YOURINFRA_SMTP_TLS and YOURINFRA_SMTP_SSL.')
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = os.getenv('YOURINFRA_NOTIFY_FROM', 'yourinfra@localhost')
LOGIN_URL = 'login'
CSRF_FAILURE_VIEW = 'infra.auth_views.csrf_failure'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'login'
# Opt-in, not tied to DEBUG: secure cookies would lock out plain-HTTP installs.
HTTPS = os.getenv('YOURINFRA_HTTPS') == '1'
SESSION_COOKIE_SECURE = HTTPS
CSRF_COOKIE_SECURE = HTTPS
if HTTPS:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_HSTS_SECONDS = 31536000
    # Both affect every name under the domain, so they are opt-in.
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.getenv('YOURINFRA_HSTS_SUBDOMAINS') == '1'
    SECURE_HSTS_PRELOAD = os.getenv('YOURINFRA_HSTS_PRELOAD') == '1'
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
