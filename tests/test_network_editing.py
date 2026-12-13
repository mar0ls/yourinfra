from ipaddress import ip_network
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import SimpleTestCase, TestCase

from infra.agent import free_ips
from infra.ipam import address_capacity, free_addresses, reservation_ranges
from infra.models import Address, Device, NetworkPort, Subnet, Vlan
from infra.templatetags.infra_extras import compact_count


class FirstFreeAddress(SimpleTestCase):
    def free(self, cidr, used=(), count=1):
        return free_addresses(ip_network(cidr), [SimpleNamespace(ip=ip) for ip in used], count)

    def test_skips_the_network_address_and_fills_the_first_gap(self):
        self.assertEqual(self.free('192.0.2.0/24'), ['192.0.2.1'])
        self.assertEqual(self.free('192.0.2.0/24', ['192.0.2.1', '192.0.2.2', '192.0.2.4'], 3),
                         ['192.0.2.3', '192.0.2.5', '192.0.2.6'])

    def test_never_offers_the_ipv4_broadcast(self):
        self.assertEqual(self.free('192.0.2.0/30', ['192.0.2.1'], 5), ['192.0.2.2'])
        self.assertEqual(self.free('192.0.2.0/30', ['192.0.2.1', '192.0.2.2']), [])

    def test_point_to_point_and_single_host_networks_use_every_address(self):
        self.assertEqual(self.free('192.0.2.0/31', count=5), ['192.0.2.0', '192.0.2.1'])
        self.assertEqual(self.free('192.0.2.7/32', count=5), ['192.0.2.7'])

    def test_ipv6_stays_ipv6_and_huge_networks_are_cheap(self):
        self.assertEqual(self.free('::/120'), ['::1'])
        self.assertEqual(self.free('2001:db8::/32', ['2001:db8::1']), ['2001:db8::2'])


    def test_overlapping_intervals_skip_even_a_large_ipv6_reservation(self):
        network = ip_network('2001:db8::/32')
        ranges = reservation_ranges(network, '2001:db8::1 - 2001:db8:ffff::1\n2001:db8:ffff::1 - 2001:db8:ffff::3')
        self.assertEqual(free_addresses(network, [], 2, reservations=ranges),
                         ['2001:db8:ffff::4', '2001:db8:ffff::5'])

    def test_capacity_matches_suggestions_at_network_boundaries(self):
        for cidr, expected in (('192.0.2.0/31', 2), ('192.0.2.7/32', 1),
                               ('2001:db8::/127', 2), ('2001:db8::1/128', 1),
                               ('192.0.2.0/30', 2), ('2001:db8::/126', 3)):
            with self.subTest(cidr=cidr):
                network = ip_network(cidr)
                capacity = address_capacity(network, [], [])
                suggestions = free_addresses(network, [], count=10)
                self.assertEqual(capacity['available'], expected)
                self.assertEqual(capacity['available'], len(suggestions))
                self.assertEqual(capacity['first_free'], suggestions[0])

    def test_capacity_counts_a_large_ipv6_reservation_without_expanding_the_range(self):
        network = ip_network('2001:db8::/64')
        ranges = reservation_ranges(network, '2001:db8::1 - 2001:db8::ffff:ffff:ffff:ffff')
        self.assertEqual(address_capacity(network, [], ranges),
                         {'used': 0, 'reserved': 2**64 - 1, 'available': 0, 'pool': 2**64 - 1,
                          'first_free': None})


class CompactCount(SimpleTestCase):
    def test_only_very_large_counts_are_shortened(self):
        self.assertEqual(compact_count(999_999), '999999')
        self.assertEqual(compact_count(1_000_000), '≈ 1.0 × 10⁶')
        self.assertEqual(compact_count(9_960_000), '≈ 1.0 × 10⁷')
        self.assertEqual(compact_count(2**64 - 1), '≈ 1.8 × 10¹⁹')


ALL = ('view_device', 'add_device', 'add_address', 'view_subnet', 'add_subnet', 'change_subnet', 'delete_subnet',
       'view_vlan', 'add_vlan', 'change_vlan', 'delete_vlan')


class Base(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.grant(*ALL)
        self.client.force_login(self.user)

    def grant(self, *codenames):
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra',
                                                                 codename__in=codenames))

    def state(self, url):
        return self.client.get(url).context['state']


class Networks(Base):
    def add(self, cidr, **fields):
        return self.client.post('/ipam/networks/add/', {'cidr': cidr, 'name': '', 'vlan': '', **fields})

    def test_adds_a_network_in_canonical_form_and_opens_it(self):
        response = self.add('2001:0DB8:0::/64')
        subnet = Subnet.objects.get()
        self.assertEqual(subnet.cidr, '2001:db8::/64')
        self.assertRedirects(response, f'/ipam/?subnet={subnet.pk}#subnet-{subnet.pk}')

    def test_explains_what_is_wrong_with_the_input(self):
        for cidr, message in (('192.0.2.5/24', 'Did you mean 192.0.2.0/24?'), ('192.0.2.0', 'prefix length'),
                              ('garbage/24', 'not a valid network'), ('192.0.2.0/99', 'not a valid network')):
            with self.subTest(cidr=cidr):
                self.assertContains(self.add(cidr), message, status_code=400)
        self.assertFalse(Subnet.objects.exists())

    def test_the_same_network_written_differently_is_a_duplicate(self):
        self.add('2001:db8::/64')
        self.assertContains(self.add('2001:0db8:0:0::/64'), 'already exists', status_code=400)

    def test_an_overlap_is_saved_with_a_warning(self):
        self.add('192.0.2.0/24')
        page = self.client.post('/ipam/networks/add/', {'cidr': '192.0.2.128/25'}, follow=True)
        self.assertContains(page, 'overlaps 192.0.2.0/24')
        self.assertEqual(Subnet.objects.count(), 2)

    def test_a_network_changed_in_the_meantime_is_not_overwritten(self):
        self.add('192.0.2.0/24')
        subnet = Subnet.objects.get()
        url = f'/ipam/networks/{subnet.pk}/edit/'
        state = self.state(url)
        Subnet.objects.update(name='Changed elsewhere')
        response = self.client.post(url, {'cidr': subnet.cidr, 'name': 'Mine', 'state': state})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(Subnet.objects.get().name, 'Changed elsewhere')

    def test_removal_needs_a_current_confirmation_and_keeps_addresses(self):
        self.add('192.0.2.0/24')
        subnet = Subnet.objects.get()
        Device.objects.create(asset_id='A', name='A').addresses.create(ip='192.0.2.1')
        url = f'/ipam/networks/{subnet.pk}/delete/'
        state = self.state(url)
        self.assertEqual(self.client.post(url).status_code, 409)
        self.assertEqual(self.client.post(url, {'state': state}).status_code, 302)
        self.assertEqual((Subnet.objects.count(), Address.objects.count()), (0, 1))

    def test_the_vlan_is_kept_when_the_user_cannot_see_vlans(self):
        subnet = Subnet.objects.create(cidr='192.0.2.0/24', vlan=Vlan.objects.create(id=10))
        self.grant('view_device', 'view_subnet', 'change_subnet')
        url = f'/ipam/networks/{subnet.pk}/edit/'
        page = self.client.get(url)
        self.assertNotContains(page, 'name="vlan"')
        self.client.post(url, {'cidr': subnet.cidr, 'name': 'Renamed', 'vlan': '', 'state': page.context['state']})
        subnet.refresh_from_db()
        self.assertEqual((subnet.name, subnet.vlan_id), ('Renamed', 10))


    def test_reservations_control_suggestions_in_network_device_form_and_agent(self):
        response = self.add('192.0.2.0/28', reservations='192.0.2.1\n192.0.2.2 - 192.0.2.5\n192.0.2.4 - 192.0.2.7')
        self.assertEqual(response.status_code, 302)
        Device.objects.create(asset_id='TEST', name='Recorded').addresses.create(ip='192.0.2.8')
        self.assertEqual(self.client.get('/ipam/').context['rows'][0]['first_free'], '192.0.2.9')
        self.assertContains(self.client.get('/devices/add/'), '192.0.2.9')
        self.assertNotContains(self.client.get('/devices/add/'), '192.0.2.7')
        self.assertEqual(free_ips(self.user, {'network': '192.0.2.0/28', 'count': 2})['unrecorded'],
                         ['192.0.2.9', '192.0.2.10'])

    def test_reservation_ranges_must_belong_to_the_network_and_be_ordered(self):
        for value, error in (('192.0.2.9 - 192.0.2.2', 'put the lower address first'),
                             ('192.0.3.1', 'both endpoints must be in'),
                             ('2001:db8::1', 'both endpoints must be in'),
                             ('typo', 'enter an IP address')):
            with self.subTest(value=value):
                self.assertContains(self.add('192.0.2.0/24', reservations=value), error, status_code=400)
        self.assertFalse(Subnet.objects.exists())

    def test_a_concurrent_reservation_edit_invalidates_the_form(self):
        subnet = Subnet.objects.create(cidr='192.0.2.0/24')
        url = f'/ipam/networks/{subnet.pk}/edit/'
        state = self.state(url)
        subnet.reservations = '192.0.2.1'
        subnet.save()
        self.assertEqual(self.client.post(url, {'state': state, 'cidr': subnet.cidr,
                                                'reservations': '192.0.2.5'}).status_code, 409)
        subnet.refresh_from_db()
        self.assertEqual(subnet.reservations, '192.0.2.1')


class Vlans(Base):
    def test_adding_a_taken_number_does_not_overwrite_it(self):
        Vlan.objects.create(id=10, name='Original')
        response = self.client.post('/ipam/vlans/add/', {'id': '10', 'name': 'Intruder'})
        self.assertContains(response, 'already exists', status_code=400)
        self.assertEqual(Vlan.objects.get().name, 'Original')

    def test_numbers_outside_the_range_are_rejected(self):
        for number in ('0', '4095', 'x', ''):
            with self.subTest(number=number):
                self.assertEqual(self.client.post('/ipam/vlans/add/', {'id': number}).status_code, 400)
        self.assertFalse(Vlan.objects.exists())

    def test_editing_renames_but_never_renumbers(self):
        Vlan.objects.create(id=10, name='Old')
        url = '/ipam/vlans/10/edit/'
        response = self.client.post(url, {'id': '99', 'name': 'New', 'state': self.state(url)})
        self.assertRedirects(response, '/ipam/')
        self.assertEqual(list(Vlan.objects.values_list('id', 'name')), [(10, 'New')])

    def test_a_vlan_in_use_cannot_be_removed(self):
        vlan = Vlan.objects.create(id=10)
        NetworkPort.objects.create(device=Device.objects.create(asset_id='A', name='A'), name='e1', vlan=vlan)
        url = '/ipam/vlans/10/delete/'
        page = self.client.get(url)
        self.assertContains(page, '1 port')
        self.assertNotContains(page, 'button danger')
        self.assertEqual(self.client.post(url).status_code, 409)
        self.assertTrue(Vlan.objects.exists())

    def test_an_unused_vlan_is_removed_after_confirmation(self):
        Vlan.objects.create(id=10)
        self.assertContains(self.client.get('/ipam/vlans/10/delete/'), 'button danger')
        self.assertTrue(Vlan.objects.exists())
        self.assertEqual(self.client.post('/ipam/vlans/10/delete/').status_code, 302)
        self.assertFalse(Vlan.objects.exists())


class Permissions(Base):
    def test_a_viewer_gets_no_editing_controls_or_pages(self):
        subnet = Subnet.objects.create(cidr='192.0.2.0/24', vlan=Vlan.objects.create(id=10))
        self.grant('view_device', 'view_subnet', 'view_vlan')
        page = self.client.get('/ipam/')
        for fragment in ('/ipam/networks/', '/ipam/vlans/', '/devices/add/'):
            self.assertNotContains(page, fragment)
        for url in ('/ipam/networks/add/', f'/ipam/networks/{subnet.pk}/edit/', f'/ipam/networks/{subnet.pk}/delete/',
                    '/ipam/vlans/add/', '/ipam/vlans/10/edit/', '/ipam/vlans/10/delete/'):
            self.assertEqual(self.client.post(url).status_code, 403, url)

    def test_vlans_are_hidden_without_permission_to_view_them(self):
        Vlan.objects.create(id=10, name='Secret')
        self.grant('view_device', 'view_subnet')
        self.assertNotContains(self.client.get('/ipam/'), 'Secret')


class FreeAddressInTheInterface(Base):
    def setUp(self):
        super().setUp()
        Subnet.objects.create(cidr='192.0.2.0/24', name='Core')
        Device.objects.create(asset_id='A', name='A').addresses.create(ip='192.0.2.1')

    def test_the_network_page_offers_a_device_with_the_first_free_address(self):
        self.assertContains(self.client.get('/ipam/'), '/devices/add/?ip=192.0.2.2')

    def test_the_prefilled_address_is_saved_even_when_left_untouched(self):
        page = self.client.get('/devices/add/', {'ip': '192.0.2.2'})
        row = page.context['formset'].forms[0]
        self.assertEqual(row['ip'].value(), '192.0.2.2')
        response = self.client.post('/devices/add/', {
            'asset_id': 'B', 'name': 'B', 'height_u': '1', 'face': 'both',
            'addresses-TOTAL_FORMS': '1', 'addresses-INITIAL_FORMS': '0',
            'addresses-0-ip': row['ip'].value(), 'addresses-0-mac': '', 'addresses-0-role': row['role'].value()})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Device.objects.get(asset_id='B').addresses.get().ip, '192.0.2.2')

    def test_a_nonsense_prefill_is_ignored(self):
        page = self.client.get('/devices/add/', {'ip': '"><script>'})
        self.assertIsNone(page.context['formset'].forms[0]['ip'].value())

    def test_the_form_lists_free_addresses_only_with_network_permission(self):
        offers = self.client.get('/devices/add/').context['free_networks']
        self.assertEqual(offers[0]['free'][:2], ['192.0.2.2', '192.0.2.3'])
        self.grant('view_device', 'add_device', 'add_address')
        self.assertNotContains(self.client.get('/devices/add/'), 'free-network')
