from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from infra.models import Address, Device, Rack, Subnet
from infra.search import mac_fragment


class MacNotation(TestCase):
    def test_common_notations_normalize_to_the_stored_form(self):
        for query in ('AA:BB:CC:00:11:22', 'aa-bb-cc-00-11-22', 'aabb.cc00.1122', 'aabbcc001122'):
            self.assertEqual(mac_fragment(query), 'aa:bb:cc:00:11:22', query)
        self.assertEqual(mac_fragment('bc:24:11'), 'bc:24:11')

    def test_names_and_ip_addresses_are_not_treated_as_macs(self):
        for query in ('router', 'ab', '192.0.2.10', '2001:db8::1'):
            self.assertIsNone(mac_fragment(query), query)


class Base(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.grant('view_device', 'view_rack', 'view_subnet')
        self.client.force_login(self.user)
        today = timezone.now().date()
        self.rack = Rack.objects.create(name='R1', location='Basement', units=12)
        self.router = Device.objects.create(asset_id='NET-01', name='Edge router', vendor='Acme', rack=self.rack,
                                            start_u=1, serial='SN-777', warranty_until=today - timedelta(days=1))
        self.laptop = Device.objects.create(asset_id='PC-02', name='Laptop', location='Office',
                                            warranty_until=today + timedelta(days=10))
        self.spare = Device.objects.create(asset_id='PC-03', name='Spare box')
        Address.objects.create(device=self.router, ip='192.0.2.1', mac='aa:bb:cc:00:11:22')
        Address.objects.create(device=self.router, ip='192.0.2.2')
        Address.objects.create(device=self.laptop, ip='198.51.100.7')
        self.subnet = Subnet.objects.create(cidr='192.0.2.0/24', name='Core')

    def grant(self, *codenames):
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra',
                                                                 codename__in=codenames))


class GlobalSearch(Base):
    def search(self, query):
        return self.client.get('/search/', {'q': query, 'panel': '1'})

    def names(self, response):
        return [device.name for device, _ in response.context.get('devices', [])]

    def test_finds_a_device_by_ip_and_the_network_that_contains_it(self):
        response = self.search('192.0.2.1')
        self.assertEqual(self.names(response), ['Edge router'])
        self.assertContains(response, 'IP: 192.0.2.1')
        self.assertContains(response, f'/ipam/?subnet={self.subnet.pk}#subnet-{self.subnet.pk}')

    def test_finds_a_device_by_partial_ip_without_listing_it_twice(self):
        self.assertEqual(self.names(self.search('192.0.2.')), ['Edge router'])

    def test_an_exact_ip_comes_first_and_longer_addresses_still_show_up(self):
        longer = Device.objects.create(asset_id='AAA-1', name='Aaa host')
        Address.objects.create(device=longer, ip='192.0.2.14')
        response = self.search('192.0.2.1')
        self.assertEqual(self.names(response), ['Edge router', 'Aaa host'])
        self.assertContains(response, 'IP: 192.0.2.14')

    def test_exact_and_longer_addresses_are_separate_groups(self):
        longer = Device.objects.create(asset_id='AAA-1', name='Aaa host')
        Address.objects.create(device=longer, ip='192.0.2.14')
        response = self.search('192.0.2.1')
        groups = [(group['title'], [device.name for device, _ in group['rows']])
                  for group in response.context['device_groups']]
        self.assertEqual(groups, [('Exact match', ['Edge router']),
                                  ('Addresses starting with 192.0.2.1', ['Aaa host'])])

    def test_says_when_only_longer_addresses_exist(self):
        Address.objects.filter(ip='192.0.2.1').update(ip='192.0.2.14')
        response = self.search('192.0.2.1')
        self.assertContains(response, 'No device has exactly')
        self.assertContains(response, 'Addresses starting with 192.0.2.1')
        self.assertNotContains(response, 'Exact match')

    def test_a_partial_ip_is_not_read_as_a_piece_of_a_mac(self):
        self.assertIsNone(mac_fragment('192.0.2.'))

    def test_finds_a_device_by_mac_in_another_notation(self):
        response = self.search('AABB.CC00.1122')
        self.assertEqual(self.names(response), ['Edge router'])
        self.assertContains(response, 'MAC: aa:bb:cc:00:11:22')

    def test_finds_by_serial_and_name_and_finds_racks_and_networks(self):
        self.assertEqual(self.names(self.search('sn-777')), ['Edge router'])
        self.assertEqual(self.names(self.search('lapt')), ['Laptop'])
        self.assertContains(self.search('Basement'), f'/racks/{self.rack.pk}/')
        self.assertContains(self.search('Core'), '192.0.2.0/24')

    def test_an_exact_identifier_comes_before_partial_matches(self):
        Device.objects.create(asset_id='X-1', name='AAA NET-01 backup')
        self.assertEqual(self.names(self.search('NET-01'))[0], 'Edge router')

    def test_long_result_lists_link_to_the_filtered_device_list(self):
        for index in range(12):
            Device.objects.create(asset_id=f'BULK-{index}', name=f'Bulk {index}')
        response = self.search('Bulk')
        self.assertEqual(len(response.context['devices']), 8)
        self.assertContains(response, '/devices/?q=Bulk')

    def test_results_respect_permissions(self):
        self.grant('view_rack')
        response = self.search('192.0.2.1')
        self.assertNotContains(response, 'Edge router')
        self.assertNotContains(response, '192.0.2.0/24')
        self.grant('view_device')
        response = self.search('192.0.2.1')
        self.assertContains(response, 'Edge router')
        self.assertNotContains(response, '192.0.2.0/24')

    def test_odd_input_does_not_fail(self):
        for query in ('', '\x00', '%', "' OR 1=1", '::', '999.999', 'a' * 500):
            with self.subTest(query=query):
                self.assertEqual(self.search(query).status_code, 200)

    def test_full_page_works_without_javascript_and_requires_login(self):
        self.assertContains(self.client.get('/search/', {'q': 'Laptop'}), '<!doctype html>')
        self.client.logout()
        self.assertEqual(self.client.get('/search/').status_code, 302)

    def test_linked_network_is_opened_on_the_ipam_page(self):
        response = self.client.get('/ipam/', {'subnet': self.subnet.pk})
        self.assertContains(response, f'<details id="subnet-{self.subnet.pk}" open>')


class DeviceList(Base):
    def listed(self, **params):
        response = self.client.get('/devices/', params)
        self.assertEqual(response.status_code, 200)
        return [device.asset_id for device in response.context['page'].object_list]

    def test_each_filter_narrows_the_list(self):
        cases = [
            ({}, ['NET-01', 'PC-02', 'PC-03']),
            ({'q': '198.51.100.7'}, ['PC-02']),
            ({'location': 'basement'}, ['NET-01']),
            ({'rack': self.rack.pk}, ['NET-01']),
            ({'placement': 'unracked'}, ['PC-02', 'PC-03']),
            ({'vendor': 'acme'}, ['NET-01']),
            ({'warranty': 'expired'}, ['NET-01']),
            ({'warranty': 'soon'}, ['PC-02']),
            ({'warranty': 'none'}, ['PC-03']),
            ({'addresses': 'without_ip'}, ['PC-03']),
            ({'addresses': 'with_ip', 'placement': 'unracked'}, ['PC-02']),
        ]
        for params, expected in cases:
            with self.subTest(params=params):
                self.assertEqual(sorted(self.listed(**params)), expected)

    def test_a_complete_ip_lists_only_the_exact_holder(self):
        longer = Device.objects.create(asset_id='PC-14', name='Longer')
        Address.objects.create(device=longer, ip='192.0.2.14')
        self.assertEqual(self.listed(q='192.0.2.1'), ['NET-01'])
        response = self.client.get('/devices/', {'q': '192.0.2.1'})
        self.assertEqual(response.context['longer_count'], 1)
        self.assertContains(response, 'ip_match=prefix')

    def test_a_fragment_searches_from_the_start_of_the_address(self):
        longer = Device.objects.create(asset_id='PC-14', name='Longer')
        Address.objects.create(device=longer, ip='192.0.2.14')
        self.assertEqual(sorted(self.listed(q='192.0.2.')), ['NET-01', 'PC-14'])
        self.assertEqual(sorted(self.listed(q='192.0.2.1', ip_match='prefix')), ['NET-01', 'PC-14'])
        self.assertEqual(self.listed(q='0.2.1'), [])

    def test_duplicate_ip_filter(self):
        self.assertEqual(self.listed(addresses='duplicate'), [])
        Address.objects.create(device=self.spare, ip='198.51.100.7')
        self.assertEqual(sorted(self.listed(addresses='duplicate')), ['PC-02', 'PC-03'])
        self.assertContains(self.client.get('/devices/'), 'Duplicate</a>')

    def test_sorting_by_asset_id(self):
        self.assertEqual(self.listed(sort='asset_id'), ['NET-01', 'PC-02', 'PC-03'])

    def test_unknown_filter_values_are_ignored_so_old_bookmarks_still_open(self):
        self.assertEqual(len(self.listed(rack='abc', warranty='bogus', sort='password', page='x')), 3)
        self.assertEqual(len(self.listed(rack='9' * 40, q='\x00')), 3)

    def test_pagination_keeps_the_filters(self):
        for index in range(60):
            Device.objects.create(asset_id=f'BULK-{index:02d}', name=f'Bulk {index:02d}')
        response = self.client.get('/devices/', {'q': 'Bulk'})
        self.assertContains(response, '?q=Bulk&amp;page=2')
        self.assertEqual(len(self.listed(q='Bulk', page=2)), 10)

    def test_empty_inventory_invites_adding_the_first_device_only_with_permission(self):
        Device.objects.all().update(rack=None)
        Address.objects.all().delete()
        Device.objects.all().delete()
        self.assertNotContains(self.client.get('/devices/'), 'Add your first device')
        self.grant('view_device', 'add_device')
        self.assertContains(self.client.get('/devices/'), 'Add your first device')
        self.assertContains(self.client.get('/'), 'Add your first device')

    def test_rack_filter_needs_rack_permission(self):
        self.grant('view_device')
        response = self.client.get('/devices/', {'rack': self.rack.pk})
        self.assertNotContains(response, 'name="rack"')
        self.assertEqual(response.context['page'].paginator.count, 3)

    def test_requires_permission_to_view_devices(self):
        self.grant()
        self.assertEqual(self.client.get('/devices/').status_code, 403)


class LongAddresses(TestCase):
    def test_an_ipv6_address_may_wrap_only_after_its_colons(self):
        from infra.templatetags.infra_extras import wrap_ip
        self.assertEqual(wrap_ip('2001:db8::1'), '2001:<wbr>db8:<wbr>:<wbr>1')
        self.assertEqual(wrap_ip('192.0.2.1'), '192.0.2.1')
        self.assertEqual(wrap_ip('<b>'), '&lt;b&gt;')
