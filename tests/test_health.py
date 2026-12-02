import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings


class HealthEndpoint(TestCase):
    def test_ok_requires_no_authentication(self):
        response = self.client.get('/healthz/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'ok')
        self.assertEqual(response['Content-Type'], 'text/plain; charset=utf-8')

    def test_post_is_rejected(self):
        self.assertEqual(self.client.post('/healthz/').status_code, 405)

    @patch('infra.health.connection')
    def test_reports_503_when_the_database_is_unreachable(self, connection):
        connection.cursor.side_effect = DatabaseError('unreachable')
        response = self.client.get('/healthz/')
        self.assertEqual(response.status_code, 503)


class ContainerDefaults(TestCase):
    def test_wsgi_module_exposes_a_callable_application(self):
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'infra.settings')
        from infra.wsgi import application
        self.assertTrue(callable(application))

    def test_static_root_is_configured_for_collectstatic(self):
        from django.conf import settings
        self.assertTrue(settings.STATIC_ROOT)
        self.assertTrue(Path(settings.STATIC_ROOT).is_absolute())

    def test_manifest_static_storage_resolves_after_a_real_collectstatic_run(self):
        # Reproduces the Docker build/run split: collectstatic must run under
        # the SAME storage class the server uses, or {% static %} raises
        # ValueError('Missing staticfiles manifest entry ...') at request time.
        with TemporaryDirectory() as static_root:
            with override_settings(
                STATIC_ROOT=static_root,
                STORAGES={
                    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
                },
            ):
                call_command('collectstatic', verbosity=0, interactive=False)
                user = get_user_model().objects.create_superuser('operator-static-qa')
                self.client.force_login(user)
                response = self.client.get('/')
                self.assertEqual(response.status_code, 200)
                self.assertIn(b'/static/infra/main.', response.content)

    def read_cookie_settings(self, env):
        script = (
            'import django; django.setup(); from django.conf import settings; '
            "print(settings.SESSION_COOKIE_SECURE, settings.CSRF_COOKIE_SECURE, "
            "settings.SECURE_PROXY_SSL_HEADER)"
        )
        full_env = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'infra.settings',
                    'YOURINFRA_SECRET_KEY': 'subprocess-settings-probe-only-not-a-secret', **env}
        result = subprocess.run([sys.executable, '-c', script], env=full_env,
                                capture_output=True, text=True, check=True, timeout=15)
        return result.stdout.strip()

    def test_plain_http_by_default_so_login_round_trips_without_tls(self):
        self.assertEqual(self.read_cookie_settings({}), 'False False None')

    def test_a_short_secret_key_is_refused_outside_debug_mode(self):
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.read_cookie_settings({'YOURINFRA_SECRET_KEY': 'x' * 31, 'YOURINFRA_DEBUG': ''})
        self.assertIn('at least 32 characters', failure.exception.stderr)

    def test_hsts_for_subdomains_and_preload_is_opt_in(self):
        script = ("import django; django.setup(); from django.conf import settings; "
                  "print(settings.SECURE_HSTS_INCLUDE_SUBDOMAINS, settings.SECURE_HSTS_PRELOAD)")
        base = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'infra.settings', 'YOURINFRA_HTTPS': '1',
                'YOURINFRA_SECRET_KEY': 'subprocess-settings-probe-only-not-a-secret'}

        def read(extra):
            return subprocess.run([sys.executable, '-c', script], env={**base, **extra}, capture_output=True,
                                  text=True, check=True, timeout=15).stdout.strip()
        self.assertEqual(read({}), 'False False')
        self.assertEqual(read({'YOURINFRA_HSTS_SUBDOMAINS': '1', 'YOURINFRA_HSTS_PRELOAD': '1'}), 'True True')

    def test_opting_into_https_marks_cookies_secure_and_trusts_the_proxy_header(self):
        self.assertEqual(self.read_cookie_settings({'YOURINFRA_HTTPS': '1'}),
                         "True True ('HTTP_X_FORWARDED_PROTO', 'https')")
