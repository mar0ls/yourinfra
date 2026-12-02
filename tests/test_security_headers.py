from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from infra.security import CONTENT_SECURITY_POLICY, MAX_REQUEST_BYTES


class SecurityHeaders(TestCase):
    def test_every_page_has_a_content_security_policy_without_inline_code(self):
        self.assertNotIn('unsafe', CONTENT_SECURITY_POLICY)
        for path in ('/login/', '/healthz/', '/nowhere/'):
            self.assertEqual(self.client.get(path)['Content-Security-Policy'], CONTENT_SECURITY_POLICY)

    def test_signed_in_html_is_not_stored_by_the_browser(self):
        self.client.force_login(get_user_model().objects.create_superuser('operator'))
        self.assertEqual(self.client.get('/').get('Cache-Control'), 'private, no-store')
        self.assertNotIn('no-store', self.client.get('/healthz/').get('Cache-Control', ''))

    def test_a_large_upload_is_refused_before_it_is_read(self):
        response = self.client.post('/login/', data='x', content_type='text/plain',
                                    CONTENT_LENGTH=str(MAX_REQUEST_BYTES + 1))
        self.assertEqual(response.status_code, 413)

    def test_a_csv_import_below_the_limit_still_reaches_the_view(self):
        self.client.force_login(get_user_model().objects.create_superuser('operator'))
        response = self.client.post('/import/', {'csv': SimpleUploadedFile('a.csv', b'asset_id,name\nA,B\n')})
        self.assertEqual(response.status_code, 200)

    @override_settings(ALLOWED_HOSTS=['localhost', 'inventory.example.lan'])
    def test_an_unencrypted_page_on_a_network_name_carries_a_warning(self):
        text = 'This connection is not encrypted'
        self.assertNotContains(self.client.get('/login/', HTTP_HOST='localhost'), text)
        self.assertContains(self.client.get('/login/', HTTP_HOST='inventory.example.lan'), text)
        self.assertNotContains(self.client.get('/login/', HTTP_HOST='inventory.example.lan', secure=True), text)


class NoInlineCode(TestCase):
    """The content security policy forbids inline scripts, handlers and styles, so the templates must not use them."""

    def test_templates_have_no_inline_scripts_handlers_or_styles(self):
        import re
        from pathlib import Path

        found = []
        for path in Path('infra/templates').rglob('*.html'):
            text = path.read_text(encoding='utf-8')
            for pattern in (r'<script(?![^>]*\bsrc=)', r'\son[a-z]+\s*=', r'\sstyle\s*=', r'javascript:'):
                if re.search(pattern, text):
                    found.append((str(path), pattern))
        self.assertEqual(found, [])
