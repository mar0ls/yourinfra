from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Device, Rack


def grant(user, *codenames):
    user.user_permissions.set(Permission.objects.filter(
        content_type__app_label='infra', codename__in=codenames))
    return user


class RackLabels(TestCase):
    def setUp(self):
        self.user = grant(get_user_model().objects.create_user('agent', password='whatever-123'),
                          'view_device', 'view_rack')
        self.client.force_login(self.user)
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        self.first = Device.objects.create(asset_id='LAB-01', name='Server', rack=self.rack,
                                           start_u=1, height_u=2)
        self.second = Device.objects.create(asset_id='LAB-02', name='Switch', rack=self.rack,
                                            start_u=5, height_u=1)

    def test_the_rack_page_links_to_the_labels(self):
        response = self.client.get(f'/racks/{self.rack.pk}/')
        self.assertContains(response, f'/racks/{self.rack.pk}/labels/')
        self.assertContains(response, 'Print labels')

    def test_the_labels_page_has_one_label_per_device_in_rack_order(self):
        with patch('infra.views.qr_svg', side_effect=lambda url: f'<svg data-url="{url}"></svg>'):
            response = self.client.get(f'/racks/{self.rack.pk}/labels/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([label['device'].asset_id for label in response.context['labels']],
                         ['LAB-01', 'LAB-02'])
        self.assertContains(response, 'LAB-01')
        self.assertContains(response, 'LAB-02')
        self.assertContains(response, f'http://testserver/devices/{self.first.pk}/')
        self.assertContains(response, f'http://testserver/devices/{self.second.pk}/')

    def test_an_empty_rack_explains_that_there_is_nothing_to_print(self):
        empty = Rack.objects.create(name='B', location='Lab', units=12)
        response = self.client.get(f'/racks/{empty.pk}/labels/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'This rack has no devices yet.')

    def test_viewing_labels_needs_both_device_and_rack_permission(self):
        viewer = grant(get_user_model().objects.create_user('viewer', password='whatever-123'), 'view_device')
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(f'/racks/{self.rack.pk}/labels/').status_code, 403)

    def test_labels_need_a_signed_in_user(self):
        self.client.logout()
        response = self.client.get(f'/racks/{self.rack.pk}/labels/')
        self.assertEqual(response.status_code, 302)
