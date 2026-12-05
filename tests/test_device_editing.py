from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Address, Device, Rack


def form_data(device=None, addresses=(), extra=(), **fields):
    """Build the POST body of the device form, as a browser would send it."""
    data = {'asset_id': 'LAB-01', 'name': 'Server', 'height_u': '1', 'face': 'both'}
    if device is not None:
        data.update(asset_id=device.asset_id, name=device.name, vendor=device.vendor, model=device.model,
                    serial=device.serial, service_tag=device.service_tag, location=device.location,
                    rack=device.rack_id or '', start_u=device.start_u or '', height_u=device.height_u,
                    face=device.face, management_url=device.management_url, notes=device.notes,
                    warranty_until=device.warranty_until or '')
    data.update(fields)
    rows = [{'id': a.pk, 'ip': a.ip or '', 'mac': a.mac, 'role': a.role} for a in addresses]
    initial = len(rows)
    rows.extend(extra)
    data.update({'addresses-TOTAL_FORMS': len(rows), 'addresses-INITIAL_FORMS': initial,
                 'addresses-MIN_NUM_FORMS': 0, 'addresses-MAX_NUM_FORMS': 1000})
    for index, row in enumerate(rows):
        data.update({f'addresses-{index}-{key}': value for key, value in row.items()})
        if device is not None:
            data.setdefault(f'addresses-{index}-device', device.pk)
    return data


class EditingBase(TestCase):
    codenames = ('view_device', 'add_device', 'change_device', 'view_rack',
                 'add_address', 'change_address', 'delete_address')

    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.grant(*self.codenames)
        self.client.force_login(self.user)
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)

    def grant(self, *codenames):
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra',
                                                                 codename__in=codenames))


class CreateDevice(EditingBase):
    def test_creates_a_device_with_addresses_and_normalizes_the_mac(self):
        data = form_data(rack=self.rack.pk, start_u='3', extra=[
            {'ip': '192.0.2.10', 'mac': 'AA-BB-CC-00-11-22', 'role': 'management'},
            {'ip': '192.0.2.11', 'mac': '', 'role': 'data'},
        ])
        response = self.client.post('/devices/add/', data)
        device = Device.objects.get(asset_id='LAB-01')
        self.assertRedirects(response, f'/devices/{device.pk}/')
        self.assertEqual(sorted(device.addresses.values_list('ip', flat=True)), ['192.0.2.10', '192.0.2.11'])
        self.assertEqual(device.addresses.get(ip='192.0.2.10').mac, 'aa:bb:cc:00:11:22')
        self.assertEqual(device.start_u, 3)

    def test_an_untouched_blank_address_row_is_ignored(self):
        data = form_data(extra=[{'ip': '', 'mac': '', 'role': 'management'}])
        self.assertEqual(self.client.post('/devices/add/', data).status_code, 302)
        self.assertFalse(Address.objects.exists())

    def test_a_rack_collision_is_shown_and_nothing_is_saved(self):
        Device.objects.create(asset_id='LAB-09', name='Occupant', rack=self.rack, start_u=3)
        data = form_data(rack=self.rack.pk, start_u='3', extra=[{'ip': '192.0.2.10', 'mac': '', 'role': 'data'}])
        response = self.client.post('/devices/add/', data)
        self.assertContains(response, 'Collides with', status_code=400)
        self.assertFalse(Device.objects.filter(asset_id='LAB-01').exists())
        self.assertFalse(Address.objects.exists())

    def test_an_invalid_address_blocks_the_device_too(self):
        data = form_data(extra=[{'ip': '', 'mac': 'nonsense', 'role': 'data'}])
        response = self.client.post('/devices/add/', data)
        self.assertContains(response, 'A MAC address has 12 hex digits', status_code=400)
        self.assertFalse(Device.objects.exists())

    def test_the_same_ip_twice_is_a_form_error(self):
        row = {'ip': '192.0.2.10', 'mac': '', 'role': 'data'}
        response = self.client.post('/devices/add/', form_data(extra=[row, row]))
        self.assertContains(response, 'duplicate data', status_code=400)
        self.assertFalse(Device.objects.exists())

    def test_an_ip_used_elsewhere_stops_the_first_save_and_names_the_holder(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other')
        Address.objects.create(device=other, ip='192.0.2.10')
        data = form_data(extra=[{'ip': '192.0.2.10', 'mac': '', 'role': 'data'}])
        response = self.client.post('/devices/add/', data)
        self.assertContains(response, 'Other [LAB-02]', status_code=409)
        self.assertContains(response, 'name="allow_duplicate"', status_code=409)
        self.assertFalse(Device.objects.filter(asset_id='LAB-01').exists())
        self.assertEqual(Address.objects.count(), 1)

    def test_a_confirmed_duplicate_ip_is_saved_with_a_warning(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other')
        Address.objects.create(device=other, ip='192.0.2.10')
        data = form_data(extra=[{'ip': '192.0.2.10', 'mac': '', 'role': 'data'}])
        data.update(allow_duplicate='on', duplicate_ip='192.0.2.10')
        response = self.client.post('/devices/add/', data, follow=True)
        self.assertContains(response, 'is also recorded on Other [LAB-02]')
        self.assertEqual(Address.objects.count(), 2)

    def test_a_confirmation_does_not_cover_an_ip_that_was_not_shown(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other')
        Address.objects.create(device=other, ip='192.0.2.10')
        Address.objects.create(device=other, ip='192.0.2.11')
        data = form_data(extra=[{'ip': '192.0.2.11', 'mac': '', 'role': 'data'}])
        data.update(allow_duplicate='on', duplicate_ip='192.0.2.10')
        self.assertEqual(self.client.post('/devices/add/', data).status_code, 409)
        self.assertFalse(Device.objects.filter(asset_id='LAB-01').exists())

    def test_the_same_ipv6_address_in_another_spelling_is_still_a_duplicate(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other')
        Address.objects.create(device=other, ip='2001:db8::10')
        data = form_data(extra=[{'ip': '2001:0DB8:0:0::10', 'mac': '', 'role': 'data'}])
        self.assertEqual(self.client.post('/devices/add/', data).status_code, 409)

    def test_a_duplicate_asset_id_is_rejected(self):
        Device.objects.create(asset_id='LAB-01', name='Existing')
        self.assertEqual(self.client.post('/devices/add/', form_data()).status_code, 400)
        self.assertEqual(Device.objects.count(), 1)

    def test_requires_permission_to_add_devices(self):
        self.grant('view_device', 'change_device')
        self.assertEqual(self.client.get('/devices/add/').status_code, 403)
        self.assertEqual(self.client.post('/devices/add/', form_data()).status_code, 403)

    def test_addresses_cannot_be_smuggled_in_without_permission(self):
        self.grant('view_device', 'add_device')
        data = form_data(extra=[{'ip': '192.0.2.10', 'mac': '', 'role': 'data'}])
        self.client.post('/devices/add/', data)
        self.assertFalse(Address.objects.exists())

    def test_without_rack_permission_the_position_cannot_be_set(self):
        self.grant('view_device', 'add_device')
        response = self.client.get('/devices/add/')
        self.assertNotContains(response, 'name="rack"')
        self.assertEqual(self.client.post('/devices/add/', form_data(rack=self.rack.pk, start_u='1')).status_code, 302)
        self.assertIsNone(Device.objects.get().rack)


class EditDevice(EditingBase):
    def setUp(self):
        super().setUp()
        self.device = Device.objects.create(asset_id='LAB-01', name='Server', rack=self.rack, start_u=1)
        self.address = Address.objects.create(device=self.device, ip='192.0.2.10')
        self.url = f'/devices/{self.device.pk}/edit/'

    def submit(self, *, addresses=None, extra=(), state=None, **fields):
        state = state if state is not None else self.client.get(self.url).context['state']
        data = form_data(self.device, addresses=[self.address] if addresses is None else addresses,
                         extra=extra, **fields)
        return self.client.post(self.url, {**data, 'state': state})

    def test_saves_changes_and_records_them_in_the_timeline(self):
        response = self.submit(name='Renamed', extra=[{'ip': '192.0.2.11', 'mac': '', 'role': 'data'}])
        self.assertRedirects(response, f'/devices/{self.device.pk}/')
        self.device.refresh_from_db()
        self.assertEqual(self.device.name, 'Renamed')
        self.assertEqual(self.device.addresses.count(), 2)
        change = self.device.changes.get()
        self.assertEqual(change.actor, self.user)
        self.assertIn('name: Server', change.before)
        self.assertIn('name: Renamed', change.after)
        self.assertIn('192.0.2.11', change.after)

    def test_an_address_only_change_advances_the_revision(self):
        before = self.device.revision
        self.assertEqual(self.submit(extra=[{'ip': '192.0.2.11', 'mac': '', 'role': 'data'}]).status_code, 302)
        self.device.refresh_from_db()
        self.assertEqual(self.device.revision, before + 1)
        self.assertEqual(self.device.changes.count(), 1)

    def test_submitting_without_changes_writes_nothing(self):
        before = self.device.revision
        self.assertEqual(self.submit().status_code, 302)
        self.device.refresh_from_db()
        self.assertEqual(self.device.revision, before)
        self.assertFalse(self.device.changes.exists())

    def test_removes_an_address(self):
        data = form_data(self.device, addresses=[self.address])
        data.update({'addresses-0-DELETE': 'on', 'state': self.client.get(self.url).context['state']})
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertFalse(Address.objects.exists())
        self.assertIn('192.0.2.10', self.device.changes.get().before)

    def test_a_device_changed_in_the_meantime_is_not_overwritten(self):
        state = self.client.get(self.url).context['state']
        other = Device.objects.get(pk=self.device.pk)
        other.name = 'Changed elsewhere'
        other.save()
        response = self.submit(state=state, name='My version')
        self.assertContains(response, 'changed after you opened the form', status_code=409)
        self.assertEqual(response.context['state'], state)  # a second submit must conflict again
        self.device.refresh_from_db()
        self.assertEqual(self.device.name, 'Changed elsewhere')

    def test_an_address_changed_by_a_sync_is_not_overwritten(self):
        state = self.client.get(self.url).context['state']
        Address.objects.filter(pk=self.address.pk).update(ip='192.0.2.99')  # as DHCP sync would
        response = self.submit(state=state, name='My version')
        self.assertEqual(response.status_code, 409)
        self.address.refresh_from_db()
        self.assertEqual(self.address.ip, '192.0.2.99')

    def test_invalid_input_keeps_the_stored_record(self):
        response = self.submit(start_u='99')
        self.assertContains(response, 'outside the rack', status_code=400)
        self.device.refresh_from_db()
        self.assertEqual(self.device.start_u, 1)

    def test_without_address_permissions_addresses_stay_untouched(self):
        self.grant('view_device', 'change_device', 'view_rack')
        response = self.client.get(self.url)
        self.assertNotContains(response, 'addresses-TOTAL_FORMS')
        data = form_data(self.device, addresses=[self.address], name='Renamed')
        data.update({'addresses-0-ip': '192.0.2.200', 'addresses-0-DELETE': 'on',
                     'state': response.context['state']})
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(Address.objects.get().ip, '192.0.2.10')

    def test_add_only_permission_cannot_change_or_remove_existing_addresses(self):
        self.grant('view_device', 'change_device', 'view_rack', 'add_address')
        data = form_data(self.device, addresses=[self.address],
                         extra=[{'ip': '192.0.2.11', 'mac': '', 'role': 'data'}])
        data.update({'addresses-0-ip': '192.0.2.200', 'addresses-0-DELETE': 'on',
                     'state': self.client.get(self.url).context['state']})
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(sorted(Address.objects.values_list('ip', flat=True)), ['192.0.2.10', '192.0.2.11'])

    def test_change_permission_alone_cannot_add_addresses(self):
        self.grant('view_device', 'change_device', 'view_rack', 'change_address')
        response = self.submit(extra=[{'ip': '192.0.2.11', 'mac': '', 'role': 'data'}])
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Address.objects.count(), 1)

    def test_an_existing_duplicate_is_not_questioned_on_unrelated_edits(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other')
        Address.objects.create(device=other, ip='192.0.2.10')
        self.assertEqual(self.submit(name='Renamed').status_code, 302)

    def test_changing_an_address_to_a_used_ip_needs_confirmation(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other')
        Address.objects.create(device=other, ip='192.0.2.20')
        data = form_data(self.device, addresses=[self.address])
        data.update({'addresses-0-ip': '192.0.2.20', 'state': self.client.get(self.url).context['state']})
        self.assertEqual(self.client.post(self.url, data).status_code, 409)
        self.address.refresh_from_db()
        self.assertEqual(self.address.ip, '192.0.2.10')
        data.update(allow_duplicate='on', duplicate_ip='192.0.2.20')
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.address.refresh_from_db()
        self.assertEqual(self.address.ip, '192.0.2.20')

    def test_requires_permission_to_change_devices(self):
        self.grant('view_device')
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertNotContains(self.client.get(f'/devices/{self.device.pk}/'), self.url)

    def test_unknown_device_is_a_404(self):
        self.assertEqual(self.client.get('/devices/999999/edit/').status_code, 404)


class PrefillFromTheRackView(EditingBase):
    def test_a_free_unit_link_fills_in_the_position(self):
        response = self.client.get('/devices/add/', {'rack': self.rack.pk, 'start_u': '5', 'face': 'front'})
        form = response.context['form']
        self.assertEqual((form['rack'].value(), form['start_u'].value(), form['face'].value()),
                         (str(self.rack.pk), '5', 'front'))

    def test_nonsense_in_the_link_does_not_break_the_form(self):
        response = self.client.get('/devices/add/', {'rack': 'x', 'start_u': '-1', 'face': '<b>'})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '<b>')
