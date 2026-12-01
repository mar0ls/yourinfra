from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from infra.models import Device, NetworkLink, NetworkPort, Observation, Service, Vlan

ALL = ('view_device', 'change_device', 'view_networkport', 'add_networkport', 'change_networkport',
       'delete_networkport', 'view_networklink', 'add_networklink', 'delete_networklink', 'view_vlan',
       'view_service', 'add_service', 'change_service', 'delete_service')


class Base(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.grant(*ALL)
        self.client.force_login(self.user)
        self.host = Device.objects.create(asset_id='LAB-01', name='Host')
        self.switch = Device.objects.create(asset_id='LAB-02', name='Switch')

    def grant(self, *codenames):
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra',
                                                                 codename__in=codenames))


class Ports(Base):
    def add(self, **fields):
        data = {'name': 'eno1', 'peer_device': '', 'peer_port': '', 'vlan': '', **fields}
        return self.client.post(f'/devices/{self.host.pk}/ports/add/', data)

    def edit(self, port, state=None, **fields):
        url = f'/devices/{port.device_id}/ports/{port.pk}/'
        page = self.client.get(url)
        form = page.context['form']
        data = {name: form[name].value() or '' for name in form.fields}
        data.update(fields, state=state or page.context['state'])
        return self.client.post(url, data)

    def links(self):
        return [(link.port_a.name, link.port_b.name) for link in NetworkLink.objects.all()]

    def test_adds_a_port_with_a_cable_creating_the_remote_port(self):
        vlan = Vlan.objects.create(id=10)
        response = self.add(vlan=vlan.pk, peer_device=self.switch.pk, peer_port='Gi0/1')
        self.assertRedirects(response, f'/devices/{self.host.pk}/connections/')
        self.assertEqual(self.links(), [('eno1', 'Gi0/1')])
        self.assertEqual(NetworkPort.objects.get(name='eno1').vlan, vlan)
        self.assertEqual((self.host.changes.count(), self.switch.changes.count()), (1, 1))
        self.assertNotIn('Switch', self.host.changes.get().after)

    def test_reuses_an_existing_remote_port_whatever_its_case(self):
        NetworkPort.objects.create(device=self.switch, name='Et1')
        self.assertEqual(self.add(peer_device=self.switch.pk, peer_port='et1').status_code, 302)
        self.assertEqual(NetworkPort.objects.filter(device=self.switch).count(), 1)

    def test_a_busy_remote_port_is_rejected_without_writing(self):
        self.add(peer_device=self.switch.pk, peer_port='Et1')
        response = self.add(name='eno2', peer_device=self.switch.pk, peer_port='Et1')
        self.assertContains(response, 'already connected', status_code=400)
        self.assertFalse(NetworkPort.objects.filter(name='eno2').exists())

    def test_half_a_connection_and_a_loop_to_itself_are_rejected(self):
        for fields in ({'peer_device': self.switch.pk}, {'peer_port': 'Et1'},
                       {'peer_device': self.host.pk, 'peer_port': 'ENO1'}):
            with self.subTest(fields=fields):
                self.assertEqual(self.add(**fields).status_code, 400)
        self.assertFalse(NetworkPort.objects.exists())

    def test_two_ports_of_one_device_can_be_joined_and_edited(self):
        self.add(peer_device=self.host.pk, peer_port='eno2')
        port = NetworkPort.objects.get(name='eno1')
        self.assertEqual(self.edit(port, name='eno0').status_code, 302)
        self.assertEqual(self.links(), [('eno0', 'eno2')])

    def test_a_duplicate_port_name_is_rejected(self):
        self.add()
        self.assertContains(self.add(name='ENO1'), 'already has a port', status_code=400)

    def test_moves_and_removes_a_cable_from_either_end(self):
        self.add(peer_device=self.switch.pk, peer_port='Et1')
        far = NetworkPort.objects.get(name='Et1')
        near = NetworkPort.objects.get(name='eno1')
        self.assertEqual(self.edit(far, peer_port='eno9').status_code, 302)
        self.assertEqual(self.links(), [('Et1', 'eno9')])
        self.assertEqual(self.edit(NetworkPort.objects.get(name='eno9'), peer_device='', peer_port='').status_code, 302)
        self.assertEqual(self.links(), [])
        self.assertTrue(NetworkPort.objects.filter(pk=near.pk).exists())

    def test_a_cable_changed_in_the_meantime_is_not_overwritten(self):
        self.add()
        port = NetworkPort.objects.get()
        state = self.client.get(f'/devices/{self.host.pk}/ports/{port.pk}/').context['state']
        NetworkLink.objects.create(port_a=port, port_b=NetworkPort.objects.create(device=self.switch, name='Et1'))
        response = self.edit(port, state=state, name='mine', peer_device='', peer_port='')
        self.assertContains(response, 'changed after you opened the form', status_code=409)
        self.assertEqual(self.links(), [('eno1', 'Et1')])

    def test_removal_needs_confirmation_and_takes_the_cable_with_it(self):
        self.add(peer_device=self.switch.pk, peer_port='Et1')
        port = NetworkPort.objects.get(name='eno1')
        url = f'/devices/{self.host.pk}/ports/{port.pk}/delete/'
        page = self.client.get(url)
        self.assertContains(page, 'will be removed too')
        self.assertEqual(NetworkPort.objects.count(), 2)
        self.assertEqual(self.client.post(url, {'state': page.context['state']}).status_code, 302)
        self.assertEqual(list(NetworkPort.objects.values_list('name', flat=True)), ['Et1'])
        self.assertEqual(self.links(), [])

    def test_a_stale_confirmation_removes_nothing(self):
        self.add()
        port = NetworkPort.objects.get()
        url = f'/devices/{self.host.pk}/ports/{port.pk}/delete/'
        state = self.client.get(url).context['state']
        NetworkLink.objects.create(port_a=port, port_b=NetworkPort.objects.create(device=self.switch, name='Et1'))
        self.assertEqual(self.client.post(url, {'state': state}).status_code, 409)
        self.assertEqual(NetworkLink.objects.count(), 1)

    def test_permissions_are_enforced(self):
        self.add(peer_device=self.switch.pk, peer_port='Et1')
        port = NetworkPort.objects.get(name='eno1')
        base = f'/devices/{self.host.pk}/ports/'
        self.grant('view_device', 'view_networkport', 'view_networklink')
        for url in (f'{base}add/', f'{base}{port.pk}/', f'{base}{port.pk}/delete/'):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        page = self.client.get(f'/devices/{self.host.pk}/connections/')
        self.assertNotContains(page, base)
        # Renaming alone must not let a posted body move the cable.
        self.grant('view_device', 'view_networkport', 'view_networklink', 'change_networkport')
        self.assertEqual(self.edit(port, name='eno7', peer_device='', peer_port='').status_code, 302)
        self.assertEqual(self.links(), [('eno7', 'Et1')])
        self.grant('view_device', 'view_networkport', 'view_networklink', 'delete_networkport')
        self.assertEqual(self.client.get(f'{base}{port.pk}/delete/').status_code, 403)

    def test_a_port_of_another_device_is_not_reachable_through_this_one(self):
        other = NetworkPort.objects.create(device=self.switch, name='Et5')
        self.assertEqual(self.client.get(f'/devices/{self.host.pk}/ports/{other.pk}/').status_code, 404)
        self.assertEqual(self.client.post(f'/devices/{self.host.pk}/ports/{other.pk}/delete/').status_code, 404)


class Services(Base):
    def setUp(self):
        super().setUp()
        self.base = f'/devices/{self.host.pk}/services/'

    def link(self, **fields):
        return self.client.post(f'{self.base}add/', {'name': 'HTTPS', 'uptime_id': '7', 'interval': '30', **fields})

    def test_links_a_monitor_and_shows_it_on_the_device(self):
        self.assertRedirects(self.link(), f'/devices/{self.host.pk}/')
        self.assertContains(self.client.get(f'/devices/{self.host.pk}/'), 'HTTPS')

    def test_one_monitor_cannot_be_linked_twice(self):
        self.link()
        self.assertContains(self.link(name='Again'), 'already exists', status_code=400)
        self.assertEqual(Service.objects.count(), 1)

    def test_bad_numbers_are_rejected(self):
        for fields in ({'interval': '0'}, {'interval': 'x'}, {'uptime_id': '-1'}, {'uptime_id': str(2 ** 63)}):
            with self.subTest(fields=fields):
                self.assertEqual(self.link(**fields).status_code, 400)
        self.assertFalse(Service.objects.exists())

    def test_editing_keeps_the_monitor_id_and_synced_measurements(self):
        self.link()
        service = Service.objects.get()
        url = f'{self.base}{service.pk}/'
        state = self.client.get(url).context['state']
        now = timezone.now()
        Service.objects.update(phase='up', last_seen=now)  # a sync while the form is open
        response = self.client.post(url, {'name': 'Web', 'uptime_id': '999', 'interval': '60', 'state': state})
        self.assertEqual(response.status_code, 302)
        service.refresh_from_db()
        self.assertEqual((service.name, service.uptime_id, service.interval, service.phase, service.last_seen),
                         ('Web', 7, 60, 'up', now))

    def test_a_stale_edit_is_refused(self):
        self.link()
        service = Service.objects.get()
        url = f'{self.base}{service.pk}/'
        state = self.client.get(url).context['state']
        Service.objects.update(name='Renamed elsewhere')
        response = self.client.post(url, {'name': 'Mine', 'interval': '30', 'state': state})
        self.assertEqual(response.status_code, 409)

    def test_removal_states_what_is_lost_and_needs_a_post(self):
        self.link()
        service = Service.objects.get()
        Observation.objects.create(service=service, timestamp=timezone.now(), up=True, latency_ms=1)
        url = f'{self.base}{service.pk}/delete/'
        self.assertContains(self.client.get(url), '1 stored measurement will be deleted')
        self.assertTrue(Service.objects.exists())
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(Service.objects.exists())
        self.assertFalse(Observation.objects.exists())

    def test_permissions_are_enforced(self):
        self.link()
        service = Service.objects.get()
        self.grant('view_device', 'view_service')
        for url in (f'{self.base}add/', f'{self.base}{service.pk}/', f'{self.base}{service.pk}/delete/'):
            self.assertEqual(self.client.post(url).status_code, 403, url)
        self.assertNotContains(self.client.get(f'/devices/{self.host.pk}/'), self.base)


class QuickEdit(Base):
    def submit(self, next_path, **fields):
        url = f'/devices/{self.host.pk}/edit/'
        state = self.client.get(url).context['state']
        data = {'asset_id': 'LAB-01', 'name': 'Host', 'height_u': '1', 'face': 'both', 'state': state,
                'next': next_path, **fields}
        return self.client.post(url, data)

    def test_saving_returns_to_the_filtered_list(self):
        listing = self.client.get('/devices/', {'q': 'Host', 'sort': 'asset_id'})
        self.assertContains(listing, f'/devices/{self.host.pk}/edit/?next=%2Fdevices%2F%3Fq%3DHost')
        response = self.submit('/devices/?q=Host&sort=asset_id', name='Renamed')
        self.assertRedirects(response, '/devices/?q=Host&sort=asset_id')

    def test_an_outside_address_is_never_followed(self):
        for target in ('https://evil.example/', '//evil.example/', '/\\evil.example', 'javascript:alert(1)', 'devices'):
            with self.subTest(target=target):
                response = self.submit(target, name=f'Name {len(target)}')
                self.assertEqual(response['Location'], f'/devices/{self.host.pk}/')

    def test_search_results_offer_editing_only_with_permission(self):
        url = f'/devices/{self.host.pk}/edit/'
        self.assertContains(self.client.get('/search/', {'q': 'Host', 'panel': '1'}), url)
        self.grant('view_device')
        self.assertNotContains(self.client.get('/search/', {'q': 'Host', 'panel': '1'}), url)
        self.assertNotContains(self.client.get('/devices/'), url)
