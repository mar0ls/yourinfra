import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.getenv('YOURINFRA_DEBUG') == '1'
SECRET_KEY = os.getenv('YOURINFRA_SECRET_KEY', '')
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured('Set YOURINFRA_SECRET_KEY or opt into local YOURINFRA_DEBUG=1.')
    SECRET_KEY = 'django-insecure-yourinfra-local-development-only'
ALLOWED_HOSTS = os.getenv('YOURINFRA_HOSTS', 'localhost,127.0.0.1,[::1]').split(',')
ROOT_URLCONF = 'infra.urls'
INSTALLED_APPS = [
    'infra', 'django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes',
    'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles',
]
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware', 'django.contrib.sessions.middleware.SessionMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware', 'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'APP_DIRS': True,
              'OPTIONS': {'context_processors': ['django.template.context_processors.request',
                                                  'django.contrib.auth.context_processors.auth',
                                                  'django.contrib.messages.context_processors.messages']}}]
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3',
                         'NAME': os.getenv('YOURINFRA_DB', str(BASE_DIR / 'yourinfra.sqlite3'))}}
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
# Shared across gunicorn's multiple worker processes (unlike the default
# per-process LocMemCache) so the login throttle below actually applies no
# matter which worker handles a given request; no extra service required.
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
                      'LOCATION': os.getenv('YOURINFRA_CACHE_DIR', str(BASE_DIR / 'var' / 'cache'))}}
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
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'login'
# Secure cookies require HTTPS to round-trip at all; tying them to "not DEBUG"
# silently locks everyone out who runs this behind plain HTTP (the common
# case for a self-hosted Docker Hub pull on a home network). Opt in once a
# TLS-terminating reverse proxy (or direct HTTPS) is actually in front.
HTTPS = os.getenv('YOURINFRA_HTTPS') == '1'
SESSION_COOKIE_SECURE = HTTPS
CSRF_COOKIE_SECURE = HTTPS
if HTTPS:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    # Opt-in only with HTTPS actually in front, to avoid locking out anyone
    # testing over plain HTTP; one year, as browsers expect for HSTS to count.
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
