from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Device, Rack


class RackElevationView(TestCase):
    def setUp(self):
        self.rack = Rack.objects.create(name='A', location='Lab', units=6)
        user = get_user_model().objects.create_user('operator')
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(user)

    def test_multi_u_device_renders_once_with_a_rowspan_not_once_per_unit(self):
        Device.objects.create(asset_id='LAB-01', name='Server 2U', rack=self.rack, start_u=2, height_u=2, face='both')
        response = self.client.get(f'/racks/{self.rack.pk}/')
        self.assertContains(response, 'Server 2U', count=2)  # once for the front column, once for rear
        self.assertContains(response, 'rowspan="2"', count=2)

    def test_single_face_device_leaves_the_other_face_empty_at_that_unit(self):
        Device.objects.create(asset_id='LAB-02', name='Front only', rack=self.rack, start_u=5, height_u=1, face='front')
        response = self.client.get(f'/racks/{self.rack.pk}/')
        self.assertContains(response, 'Front only', count=1)
        self.assertContains(response, 'rack-empty')

    def test_every_unit_in_the_rack_gets_a_row_even_when_fully_empty(self):
        response = self.client.get(f'/racks/{self.rack.pk}/')
        for unit in range(1, self.rack.units + 1):
            self.assertContains(response, f'U{unit}')

    def test_device_block_links_to_its_own_detail_page(self):
        device = Device.objects.create(asset_id='LAB-03', name='Switch', rack=self.rack, start_u=1, height_u=1, face='both')
        response = self.client.get(f'/racks/{self.rack.pk}/')
        self.assertContains(response, f'/devices/{device.pk}/')
