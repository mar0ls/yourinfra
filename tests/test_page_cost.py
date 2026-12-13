"""Pages must not get slower per row: query counts stay flat and large lists are bounded."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from infra.models import Address, Device, NetworkLink, NetworkPort, Rack, Service, Subnet, Vlan


class FlatQueryCounts(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser('operator'))
        self.rack = Rack.objects.create(name='A', location='Lab', units=42)
        self.hub = Device.objects.create(asset_id='HUB', name='Hub', rack=self.rack, start_u=42)
        Subnet.objects.create(cidr='192.0.2.0/24')
        self.add(1)

    def add(self, index):
        device = Device.objects.create(asset_id=f'LAB-{index}', name=f'Host {index}', rack=self.rack, start_u=index)
        Address.objects.create(device=device, ip=f'192.0.2.{index}')
        Service.objects.create(device=device, name=f'svc {index}', uptime_id=index, phase='down',
                               last_seen=timezone.now())
        near = NetworkPort.objects.create(device=self.hub, name=f'Et{index}',
                                          vlan=Vlan.objects.get_or_create(id=index)[0])
        NetworkLink.objects.create(port_a=near, port_b=NetworkPort.objects.create(device=device, name='eno1'))

    def queries(self, url):
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(self.client.get(url).status_code, 200)
        return len(captured)

    def test_more_rows_do_not_mean_more_queries(self):
        urls = ('/', '/devices/', '/racks/', f'/racks/{self.rack.pk}/', '/ipam/', '/availability/',
                f'/devices/{self.hub.pk}/connections/', '/search/?q=Host&panel=1', '/devices/add/')
        before = {url: self.queries(url) for url in urls}
        for index in range(2, 7):
            self.add(index)
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.queries(url), before[url])


class BoundedNetworkPage(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser('operator'))
        device = Device.objects.create(asset_id='LAB-1', name='Many')
        Address.objects.bulk_create([Address(device=device, ip=f'10.0.{i // 250}.{i % 250 + 1}') for i in range(520)])
        self.big = Subnet.objects.create(cidr='10.0.0.0/16')
        self.empty = Subnet.objects.create(cidr='2001:db8::/64')

    def test_a_large_inventory_lists_only_the_chosen_network_and_caps_it(self):
        page = self.client.get('/ipam/')
        self.assertContains(page, 'Recorded: 520')
        self.assertContains(page, 'Show 520 address records')
        self.assertNotContains(page, '10.0.0.7<')
        chosen = self.client.get('/ipam/', {'subnet': self.big.pk})
        self.assertContains(chosen, '10.0.0.7<')
        self.assertContains(chosen, '20 more not shown')
        self.assertNotContains(chosen, '10.0.2.20<')

    def test_membership_is_per_address_family_and_includes_both_ends(self):
        device = Device.objects.get()
        for ip in ('2001:db8::', '2001:db8::ffff:ffff:ffff:ffff', '2001:db8:0:1::'):
            Address.objects.create(device=device, ip=ip)
        rows = {row['subnet'].pk: row['used'] for row in self.client.get('/ipam/').context['rows']}
        self.assertEqual(rows, {self.big.pk: 520, self.empty.pk: 2})
