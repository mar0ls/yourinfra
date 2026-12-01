from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from infra.models import Device, Service


class Topology(TestCase):
    def setUp(self):
        self.operator = get_user_model().objects.create_superuser('operator')
        self.client.force_login(self.operator)
        self.switch = Device.objects.create(asset_id='LAB-SW', name='Test switch')
        self.host = Device.objects.create(asset_id='LAB-H1', name='Test host')
        self.second = Device.objects.create(asset_id='LAB-H2', name='Second host')

    def add_port(self, device, name):
        response = self.client.post('/admin/infra/networkport/add/', {'device': device.pk, 'name': name, '_save': '1'})
        self.assertEqual(response.status_code, 302)
        return device.network_ports.get(name=name)

    def add_link(self, a, b):
        return self.client.post('/admin/infra/networklink/add/', {'port_a': a.pk, 'port_b': b.pk, '_save': '1'})

    def test_switch_shows_direct_neighbors_and_status_of_their_services(self):
        a = self.add_port(self.switch, 'Gi1/0/1')
        b = self.add_port(self.host, 'eno1')
        c = self.add_port(self.switch, 'Gi1/0/2')
        d = self.add_port(self.second, 'eth0')
        self.add_port(self.switch, 'Gi1/0/3')
        self.assertEqual(self.add_link(b, a).status_code, 302)
        self.assertEqual(self.add_link(c, d).status_code, 302)
        now = timezone.now()
        Service.objects.create(device=self.host, name='Synthetic DNS', uptime_id=1, phase='down', last_seen=now)
        Service.objects.create(device=self.second, name='Synthetic HTTP', uptime_id=2, phase='up', last_seen=now)
        unrelated = Device.objects.create(asset_id='LAB-OTHER', name='Device outside the topology')
        Service.objects.create(device=unrelated, name='Service outside the topology', uptime_id=3)
        card = self.client.get(f'/devices/{self.switch.pk}/')
        self.assertContains(card, f'/devices/{self.switch.pk}/connections/')
        response = self.client.get(f'/devices/{self.switch.pk}/connections/')
        for value in ('Gi1/0/1', 'eno1', 'Gi1/0/2', 'eth0', 'Gi1/0/3', 'No link in the inventory',
                      'Test host', 'Second host', 'Synthetic DNS', 'Synthetic HTTP', 'down', 'up'):
            self.assertContains(response, value)
        self.assertNotContains(response, 'Service outside the topology')

    def test_admin_rejects_port_already_used_on_opposite_endpoint(self):
        a = self.add_port(self.switch, 'Gi1/0/1')
        b = self.add_port(self.host, 'eno1')
        c = self.add_port(self.second, 'eth0')
        self.assertEqual(self.add_link(a, b).status_code, 302)
        self.assertContains(self.add_link(b, c), 'The port already has a recorded link.')

    def test_without_service_permission_topology_does_not_expose_service(self):
        a = self.add_port(self.switch, 'Gi1/0/1')
        b = self.add_port(self.host, 'eno1')
        self.assertEqual(self.add_link(a, b).status_code, 302)
        Service.objects.create(device=self.host, name='Synthetic DNS', uptime_id=1)
        viewer = get_user_model().objects.create_user('viewer')
        viewer.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra',
            codename__in=('view_device', 'view_networkport', 'view_networklink')))
        self.client.force_login(viewer)
        response = self.client.get(f'/devices/{self.switch.pk}/connections/')
        self.assertContains(response, 'Test host')
        self.assertNotContains(response, 'Synthetic DNS')
        viewer.user_permissions.remove(Permission.objects.get(content_type__app_label='infra', codename='view_networklink'))
        self.assertEqual(self.client.get(f'/devices/{self.switch.pk}/connections/').status_code, 403)
