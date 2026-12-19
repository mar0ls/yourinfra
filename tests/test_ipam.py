from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Address, Device, Subnet, Vlan


class Ipam(TestCase):
    def setUp(self):
        self.operator = get_user_model().objects.create_superuser('operator')
        self.client.force_login(self.operator)

    def add_subnet(self, cidr, name='', vlan=''):
        return self.client.post('/admin/infra/subnet/add/', {'cidr': cidr, 'scan_policy': 'services', 'name': name, 'vlan': vlan, '_save': '1'})

    def add_vlan(self, number, name='Server room'):
        return self.client.post('/admin/infra/vlan/add/', {'id': number, 'name': name, '_save': '1'})

    def test_subnet_rejects_a_cidr_with_host_bits_set(self):
        self.assertContains(self.add_subnet('192.0.2.5/24'), 'Invalid CIDR network', status_code=200)
        self.assertEqual(Subnet.objects.count(), 0)

    def test_subnet_normalizes_and_stores_an_accepted_cidr(self):
        self.assertEqual(self.add_subnet('192.0.2.0/24').status_code, 302)
        self.assertEqual(Subnet.objects.get().cidr, '192.0.2.0/24')

    def test_vlan_rejects_a_number_outside_1_4094(self):
        self.assertContains(self.add_vlan(5000), 'between 1 and 4094', status_code=200)
        self.assertEqual(Vlan.objects.count(), 0)
        self.assertEqual(self.add_vlan(10).status_code, 302)

    def test_port_vlan_assignment_shows_on_connections_page(self):
        self.add_vlan(10, 'Server room')
        switch = Device.objects.create(asset_id='LAB-SW', name='Test switch')
        self.client.post('/admin/infra/networkport/add/',
                         {'device': switch.pk, 'name': 'Gi1/0/1', 'vlan': 10, '_save': '1'})
        response = self.client.get(f'/devices/{switch.pk}/connections/')
        self.assertContains(response, 'VLAN 10')
        self.assertContains(response, 'Server room')

    def test_ipam_page_shows_utilization_and_links_to_the_owning_device(self):
        self.add_vlan(20, 'Office')
        self.add_subnet('192.0.2.0/29', name='Office', vlan=20)
        device = Device.objects.create(asset_id='LAB-01', name='Office host')
        Address.objects.create(device=device, ip='192.0.2.3')
        response = self.client.get('/ipam/')
        self.assertContains(response, '192.0.2.0/29')
        self.assertContains(response, 'VLAN 20')
        self.assertContains(response, 'Available: 5')
        self.assertContains(response, 'Recorded: 1')
        self.assertContains(response, 'Reserved: 0')
        self.assertContains(response, '192.0.2.3')
        self.assertContains(response, f'/devices/{device.pk}/')

    def test_capacity_counts_unique_ips_without_counting_reserved_records_twice(self):
        subnet = Subnet.objects.create(cidr='192.0.2.0/29',
                                       reservations='192.0.2.2 - 192.0.2.4\n192.0.2.3 - 192.0.2.5')
        for asset_id in ('LAB-01', 'LAB-02'):
            Device.objects.create(asset_id=asset_id, name=asset_id).addresses.create(ip='192.0.2.2')
        response = self.client.get('/ipam/', {'subnet': subnet.pk})
        self.assertContains(response, 'Recorded: 1')
        self.assertContains(response, 'Reserved: 3')
        self.assertContains(response, 'Available: 2')
        row, = response.context['rows']
        self.assertEqual((row['records'], row['first_free']), (2, '192.0.2.1'))
        self.assertContains(response, 'class="tag tag-warning">Duplicate', count=2)
        self.assertEqual(row['percent'], 66.7)  # 4 of the 6 host addresses

    def test_ipam_requires_subnet_permission(self):
        viewer = get_user_model().objects.create_user('viewer')
        viewer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='infra', codename__in=('view_device',)))
        self.client.force_login(viewer)
        self.assertEqual(self.client.get('/ipam/').status_code, 403)
