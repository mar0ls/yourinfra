from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from infra.models import Device


class FieldCard(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='infra', codename='view_device'))
        self.client.force_login(self.user)

    def test_invalid_management_url_is_rejected(self):
        device = Device(asset_id='LAB-01', name='Dell R440', management_url='not-a-url')
        with self.assertRaises(ValidationError):
            device.full_clean()

    def test_card_shows_identifiers_management_link_and_qr_code(self):
        device = Device.objects.create(
            asset_id='LAB-01', name='Dell R440', serial='SN00042', service_tag='ABC1234',
            management_url='https://idrac.lab.local/', warranty_until=timezone.now().date() + timedelta(days=30),
        )
        response = self.client.get(f'/devices/{device.pk}/card/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'LAB-01')
        self.assertContains(response, 'SN00042')
        self.assertContains(response, 'ABC1234')
        self.assertContains(response, 'https://idrac.lab.local/')
        self.assertContains(response, '<svg')
        self.assertContains(response, f'/devices/{device.pk}/')

    def test_expired_warranty_is_flagged(self):
        expired = Device.objects.create(asset_id='LAB-02', name='Old server',
                                        warranty_until=timezone.now().date() - timedelta(days=1))
        active = Device.objects.create(asset_id='LAB-03', name='New server',
                                       warranty_until=timezone.now().date() + timedelta(days=1))
        self.assertContains(self.client.get(f'/devices/{expired.pk}/card/'), 'Warranty expired')
        response = self.client.get(f'/devices/{active.pk}/card/')
        self.assertContains(response, 'Warranty until')
        self.assertNotContains(response, 'Warranty expired')

    def test_device_detail_links_to_field_card(self):
        device = Device.objects.create(asset_id='LAB-01', name='Dell R440')
        self.assertContains(self.client.get(f'/devices/{device.pk}/'), f'/devices/{device.pk}/card/')

    def test_card_requires_login(self):
        device = Device.objects.create(asset_id='LAB-01', name='Dell R440')
        self.client.logout()
        self.assertEqual(self.client.get(f'/devices/{device.pk}/card/').status_code, 302)
