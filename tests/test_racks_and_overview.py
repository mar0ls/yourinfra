from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from infra.agent import free_units
from infra.models import Address, Device, Rack, Service


class Base(TestCase):
    codenames = ('view_device', 'add_device', 'view_rack', 'add_rack', 'change_rack', 'view_service', 'view_subnet')

    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.grant(*self.codenames)
        self.client.force_login(self.user)

    def grant(self, *codenames):
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra',
                                                                 codename__in=codenames))


class RackForms(Base):
    def test_creates_a_rack_and_opens_it(self):
        response = self.client.post('/racks/add/', {'name': 'R1', 'location': 'Lab', 'units': '12'})
        rack = Rack.objects.get()
        self.assertRedirects(response, f'/racks/{rack.pk}/')

    def test_the_same_name_in_one_location_is_rejected(self):
        Rack.objects.create(name='R1', location='Lab')
        response = self.client.post('/racks/add/', {'name': 'R1', 'location': 'Lab', 'units': '12'})
        self.assertContains(response, 'already exists', status_code=400)
        self.assertEqual(Rack.objects.count(), 1)

    def test_height_must_be_within_range(self):
        for units in ('0', '101', 'tall', ''):
            with self.subTest(units=units):
                response = self.client.post('/racks/add/', {'name': 'R1', 'location': 'Lab', 'units': units})
                self.assertEqual(response.status_code, 400)
        self.assertFalse(Rack.objects.exists())

    def edit(self, rack, **fields):
        url = f'/racks/{rack.pk}/edit/'
        state = fields.pop('state', None) or self.client.get(url).context['state']
        data = {'name': rack.name, 'location': rack.location, 'units': rack.units, 'state': state, **fields}
        return self.client.post(url, data)

    def test_cannot_shrink_below_a_mounted_device(self):
        rack = Rack.objects.create(name='R1', location='Lab', units=12)
        Device.objects.create(asset_id='LAB-01', name='Server', rack=rack, start_u=7, height_u=2)
        self.assertContains(self.edit(rack, units='7'), 'reaches U8', status_code=400)
        self.assertEqual(self.edit(rack, units='8').status_code, 302)
        rack.refresh_from_db()
        self.assertEqual(rack.units, 8)

    def test_a_rack_changed_in_the_meantime_is_not_overwritten(self):
        rack = Rack.objects.create(name='R1', location='Lab', units=12)
        state = self.client.get(f'/racks/{rack.pk}/edit/').context['state']
        Rack.objects.filter(pk=rack.pk).update(name='Renamed elsewhere')
        response = self.edit(rack, state=state, name='Mine')
        self.assertContains(response, 'changed after you opened the form', status_code=409)
        self.assertEqual(Rack.objects.get().name, 'Renamed elsewhere')

    def test_permissions(self):
        rack = Rack.objects.create(name='R1', location='Lab')
        self.grant('view_rack', 'view_device')
        self.assertEqual(self.client.get('/racks/add/').status_code, 403)
        self.assertEqual(self.client.post(f'/racks/{rack.pk}/edit/', {}).status_code, 403)
        self.assertNotContains(self.client.get('/racks/'), '/racks/add/')
        self.grant('view_device')
        self.assertEqual(self.client.get('/racks/').status_code, 403)

    def test_list_shows_free_space_counting_a_unit_once_for_both_faces(self):
        rack = Rack.objects.create(name='R1', location='Lab', units=10)
        for face, asset in (('front', 'A'), ('rear', 'B')):
            Device.objects.create(asset_id=asset, name=asset, rack=rack, start_u=1, face=face)
        self.assertContains(self.client.get('/racks/'), '9U free')

    def test_list_without_device_permission_hides_usage_and_links(self):
        rack = Rack.objects.create(name='R1', location='Lab')
        self.grant('view_rack')
        response = self.client.get('/racks/')
        self.assertContains(response, 'R1')
        self.assertNotContains(response, 'U free')
        self.assertNotContains(response, f'href="/racks/{rack.pk}/"')

    def test_free_units_link_to_a_prefilled_device_form_only_with_permission(self):
        rack = Rack.objects.create(name='R1', location='Lab', units=2)
        Device.objects.create(asset_id='A', name='Front', rack=rack, start_u=1, face='front')
        response = self.client.get(f'/racks/{rack.pk}/')
        self.assertContains(response, f'/devices/add/?rack={rack.pk}&amp;start_u=2&amp;face=front')
        self.assertContains(response, f'/devices/add/?rack={rack.pk}&amp;start_u=1&amp;face=rear')
        self.grant('view_device', 'view_rack')
        self.assertNotContains(self.client.get(f'/racks/{rack.pk}/'), '/devices/add/')


class Overview(Base):
    def test_summarises_what_needs_attention(self):
        device = Device.objects.create(asset_id='LAB-01', name='Old box',
                                       warranty_until=timezone.now().date() - timedelta(days=1))
        other = Device.objects.create(asset_id='LAB-02', name='Twin')
        for item in (device, other):
            Address.objects.create(device=item, ip='192.0.2.5')
        Service.objects.create(device=device, name='Broken API', uptime_id=1, phase='down', last_seen=timezone.now())
        Service.objects.create(device=other, name='Healthy API', uptime_id=2, phase='up', last_seen=timezone.now())
        response = self.client.get('/')
        context = response.context
        self.assertEqual((context['device_count'], context['expired_count'], context['duplicate_count']), (2, 1, 1))
        self.assertEqual((context['up_count'], context['service_count'], context['down_count']), (1, 2, 1))
        self.assertContains(response, 'Broken API')
        self.assertNotContains(response, 'Healthy API')

    def test_hides_sections_without_permission(self):
        Service.objects.create(device=Device.objects.create(asset_id='A', name='A'), name='Secret API', uptime_id=1)
        Rack.objects.create(name='Hidden rack', location='Lab')
        self.grant('view_device')
        response = self.client.get('/')
        self.assertNotContains(response, 'Secret API')
        self.assertNotContains(response, 'Hidden rack')

    def test_old_search_links_open_the_device_list(self):
        self.assertRedirects(self.client.get('/', {'q': 'a b'}), '/devices/?q=a+b')

    def test_device_page_flags_a_shared_ip_and_links_the_network(self):
        device = Device.objects.create(asset_id='LAB-01', name='First')
        twin = Device.objects.create(asset_id='LAB-02', name='Twin')
        for item in (device, twin):
            Address.objects.create(device=item, ip='192.0.2.5')
        response = self.client.get(f'/devices/{device.pk}/')
        self.assertContains(response, 'Also on')
        self.assertContains(response, f'/devices/{twin.pk}/')


class RackFit(Base):
    def test_two_units_respect_faces_top_of_rack_and_location(self):
        rack = Rack.objects.create(name='R1', location='Lab', units=5)
        Rack.objects.create(name='R2', location='Storage', units=5)
        Device.objects.create(asset_id='B-1', name='Both sides', rack=rack, start_u=2)
        Device.objects.create(asset_id='F-1', name='Front only', rack=rack, start_u=4, face='front')
        page = self.client.get('/racks/', {'height': 2, 'face': 'rear', 'location': 'lab'})
        rows = page.context['rows']
        self.assertEqual([row['rack'] for row in rows], [rack])
        self.assertEqual([unit for unit, _ in rows[0]['placements']], [3, 4])
        self.assertEqual(free_units(self.user, {'rack': f'#{rack.pk}', 'height': 2, 'face': 'rear'})['free_start_units'],
                         [3, 4])
        _, query = rows[0]['placements'][-1]
        form = self.client.get(f'/devices/add/?{query}').context['form']
        self.assertEqual((form.initial['start_u'], form.initial['height_u'], form.initial['face']), ('4', '2', 'rear'))
        self.assertEqual(self.client.get('/racks/', {'height': 2, 'face': 'both', 'location': 'Lab'}).context['rows'], [])

    def test_rack_view_only_permission_does_not_disclose_placements(self):
        Rack.objects.create(name='R1', location='Lab', units=5)
        self.grant('view_rack')
        page = self.client.get('/racks/', {'height': 2, 'face': 'both'})
        self.assertNotContains(page, 'Find space for equipment')
        self.assertEqual(page.context['rows'][0]['placements'], [])
