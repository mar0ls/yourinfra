from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import path


def _boom(request):
    raise RuntimeError('deliberate failure for the 500 page test')


urlpatterns = [path('__boom__/', _boom)]


@override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'])
class ErrorPages(TestCase):
    def setUp(self):
        self.client = Client(raise_request_exception=False)

    def test_a_missing_page_shows_the_branded_404(self):
        response = self.client.get('/no-such-page/')
        self.assertContains(response, '404', status_code=404)
        self.assertContains(response, 'This page does not exist', status_code=404)

    def test_a_denied_permission_shows_the_branded_403(self):
        user = get_user_model().objects.create_user('no-perms', password='whatever-123')
        self.client.force_login(user)
        response = self.client.get('/')  # dashboard requires infra.view_device, which this user lacks
        self.assertContains(response, 'You do not have permission', status_code=403)

    def test_a_missing_csrf_token_shows_the_branded_403(self):
        client = Client(enforce_csrf_checks=True, raise_request_exception=False)
        response = client.post('/login/', {'username': 'x', 'password': 'y'})
        self.assertContains(response, 'CSRF verification failed', status_code=403)

    @override_settings(ROOT_URLCONF=__name__)
    def test_an_unhandled_server_error_shows_the_branded_500(self):
        response = self.client.get('/__boom__/')
        self.assertEqual(response.status_code, 500)
        self.assertIn('something went wrong', response.content.decode())
