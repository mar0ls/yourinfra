import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from infra import agent
from infra.models import Address, Change, Device, NetworkPort, Rack, Subnet

AGENT_ENV = {'YOURINFRA_AI': 'ollama', 'YOURINFRA_MODEL': 'fixture:test', 'YOURINFRA_AGENT': '1',
             'YOURINFRA_AI_URL': 'http://127.0.0.1:11434'}


def step(tool, **args):
    return {'message': {'content': json.dumps({'tool': tool, 'args': args})}, 'done_reason': 'stop'}


def finish(summary='Done.'):
    return step('finish', summary=summary)


def sent(wire):
    return ' '.join(str(call) for call in wire.call_args_list)


@patch.dict('os.environ', AGENT_ENV)
@patch('infra.assistant.request_json')
class AssistantAgent(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)
        self.rack = Rack.objects.create(name='A', location='Lab', units=12)
        Device.objects.create(asset_id='SRV-01', name='Old server', rack=self.rack, start_u=1, height_u=2,
                              notes='root password is in the safe')

    def ask(self, question, **extra):
        return self.client.post('/assistant/', {'question': question, **extra})

    def save(self, response, index=0, **extra):
        proposal = response.context['agent_result']['proposals'][index]
        return self.client.post('/assistant/proposal/', {'token': proposal['token'], **extra})

    def test_pasted_details_become_a_card_and_are_saved_only_on_approval(self, wire):
        wire.side_effect = [
            step('search_devices', query='7XK2J93'),
            step('next_asset_id', prefix='SRV'),
            step('free_units', rack='#%d' % self.rack.pk, height=2),
            step('propose_device', asset_id='SRV-02', name='Backup server', vendor='Dell', model='PowerEdge R740',
                 service_tag='7XK2J93', rack='#%d' % self.rack.pk, start_u=3, height_u=2,
                 management_url='https://192.0.2.15', ip='192.0.2.15', mac='AA-BB-CC-00-11-22', role='idrac'),
            finish('I prepared SRV-02 in rack A at U3.'),
        ]
        response = self.ask('Add this 2U box to rack A: Dell PowerEdge R740, Service Tag 7XK2J93, iDRAC 192.0.2.15 aa-bb-cc-00-11-22')
        self.assertContains(response, 'New device SRV-02 (Backup server)')
        self.assertContains(response, 'PowerEdge R740')
        self.assertContains(response, 'I prepared SRV-02')
        self.assertContains(response, 'free units: 3, 4')
        self.assertFalse(Device.objects.filter(asset_id='SRV-02').exists())
        self.assertIn('"asset_id": "SRV-02"', sent(wire))  # next_asset_id told the model the free ID

        saved = self.save(response)
        device = Device.objects.get(asset_id='SRV-02')
        self.assertRedirects(saved, f'/devices/{device.pk}/', fetch_redirect_response=False)
        self.assertEqual((device.rack, device.start_u, device.service_tag), (self.rack, 3, '7XK2J93'))
        self.assertEqual(device.addresses.get().mac, 'aa:bb:cc:00:11:22')
        self.assertTrue(Change.objects.filter(device=device, after='Added from the assistant').exists())
        self.assertEqual(self.save(response).status_code, 409)  # the same card cannot add it twice
        self.assertEqual(Device.objects.filter(asset_id='SRV-02').count(), 1)

    def test_a_card_opens_the_device_form_filled_in(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-07', name='Backup server', vendor='Dell',
                                 rack='#%d' % self.rack.pk, start_u=5, ip='192.0.2.15', mac='aa:bb:cc:00:11:22'),
                            finish()]
        response = self.ask('add SRV-07 Backup server, Dell, rack A U5, 192.0.2.15 aa:bb:cc:00:11:22')
        edit_id = response.context['agent_result']['proposals'][0]['edit_id']
        self.assertContains(response, f'/devices/add/?proposal={edit_id}')
        form = self.client.get('/devices/add/', {'proposal': edit_id})
        self.assertContains(form, 'Filled in from the assistant')
        self.assertContains(form, 'value="SRV-07"')
        self.assertContains(form, 'value="Backup server"')
        self.assertContains(form, 'value="192.0.2.15"')
        self.assertContains(form, 'value="aa:bb:cc:00:11:22"')
        self.assertFalse(Device.objects.filter(asset_id='SRV-07').exists())
        self.assertNotContains(self.client.get('/devices/add/', {'proposal': 'unknown'}), 'Filled in from the assistant')

    def test_an_edit_link_only_fills_empty_fields_of_its_own_device(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-01', serial='CZ123'), finish()]
        response = self.ask('SRV-01 has serial CZ123')
        edit_id = response.context['agent_result']['proposals'][0]['edit_id']
        device = Device.objects.get(asset_id='SRV-01')
        self.assertContains(response, f'/devices/{device.pk}/edit/?proposal={edit_id}')
        form = self.client.get(f'/devices/{device.pk}/edit/', {'proposal': edit_id})
        self.assertContains(form, 'value="CZ123"')
        self.assertContains(form, 'value="Old server"')
        other = Device.objects.create(asset_id='SRV-08', name='Other')
        self.assertNotContains(self.client.get(f'/devices/{other.pk}/edit/', {'proposal': edit_id}), 'CZ123')

    def test_another_session_cannot_open_the_edit_link(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-07', name='Backup server'), finish()]
        edit_id = self.ask('add SRV-07 Backup server').context['agent_result']['proposals'][0]['edit_id']
        self.client.logout()
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get('/devices/add/', {'proposal': edit_id}), 'Backup server')

    ARP = '''? (192.0.2.10) at aa:bb:cc:00:00:10 on en0 ifscope [ethernet]
nas.lan (192.0.2.21) at aa:bb:cc:00:00:21 on en0 ifscope [ethernet]
printer.lan (192.0.2.22) at aa:bb:cc:00:00:22 on en0 ifscope [ethernet]'''

    def test_a_list_becomes_one_card_without_devices_already_recorded(self, wire):
        Address.objects.create(device=Device.objects.get(asset_id='SRV-01'), ip='192.0.2.10', mac='aa:bb:cc:00:00:10')
        wire.side_effect = [
            step('next_asset_id', prefix='DEV', count=3),
            step('propose_devices', devices=[
                {'asset_id': 'DEV-01', 'name': 'DEV-01', 'ip': '192.0.2.10', 'mac': 'aa:bb:cc:00:00:10'},
                {'asset_id': 'DEV-02', 'name': 'nas.lan', 'ip': '192.0.2.21', 'mac': 'aa:bb:cc:00:00:21'},
                {'asset_id': 'DEV-03', 'name': 'printer.lan', 'ip': '192.0.2.22', 'mac': 'aa:bb:cc:00:00:22'}]),
            finish('Two new devices.')]
        response = self.ask('add these:\n' + self.ARP)
        self.assertIn('"asset_ids": ["DEV-01", "DEV-02", "DEV-03"]', sent(wire))
        proposal, = response.context['agent_result']['proposals']
        self.assertEqual(proposal['title'], '2 devices: 2 new, 0 filled in')
        self.assertIn(('Already recorded', '192.0.2.10 aa:bb:cc:00:00:10 is on SRV-01'), proposal['lines'])
        self.assertNotContains(response, 'Edit before saving')
        self.assertNotContains(response, 'Not used from your text')
        saved = self.save(response)
        self.assertRedirects(saved, '/devices/', fetch_redirect_response=False)
        self.assertEqual(set(Device.objects.filter(asset_id__startswith='DEV-').values_list('name', flat=True)),
                         {'nas.lan', 'printer.lan'})
        self.assertEqual(Change.objects.filter(after='Added from the assistant').count(), 2)
        self.assertEqual(self.save(response).status_code, 409)

    def test_a_series_from_next_asset_id_may_be_continued(self, wire):
        wire.side_effect = [step('next_asset_id', prefix='NAS'),
                            step('propose_devices', devices=[
                                {'asset_id': 'NAS-01', 'name': 'nas.lan', 'ip': '192.0.2.21'},
                                {'asset_id': 'NAS-02', 'name': 'backup.lan', 'ip': '192.0.2.23'},
                                {'asset_id': 'XYZ-07', 'name': 'other', 'ip': '192.0.2.24'}]),
                            finish(), finish()]
        self.ask('nas.lan 192.0.2.21, backup.lan 192.0.2.23, other 192.0.2.24')
        self.assertIn('device 3: Not found in the person', sent(wire))
        self.assertNotIn('device 2:', sent(wire))

    def test_a_rack_must_come_from_the_person(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SW-05', name='Switch', rack='#%d' % self.rack.pk, start_u=5),
                            finish(), finish()]
        self.ask('add switch SW-05')
        self.assertIn('The person did not name rack Lab / A', sent(wire))

    def test_a_height_must_be_in_the_text(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SW-05', name='Switch', height_u=4), finish(), finish()]
        self.ask('add switch SW-05, 1RU')
        self.assertIn('height_u (the text does not say 4U)', sent(wire))
        wire.side_effect = [step('propose_device', asset_id='SW-06', name='Switch', height_u=2), finish()]
        self.assertEqual(len(self.ask('add switch SW-06, it is 2 U').context['agent_result']['proposals']), 1)

    def test_a_position_without_a_rack_is_left_out(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SW-05', name='Switch', start_u=2, face='front'), finish()]
        response = self.ask('add switch SW-05')
        self.assertIn('start_u, face (no rack was given)', sent(wire))
        self.assertEqual(response.context['agent_result']['proposals'][0]['title'], 'New device SW-05 (Switch)')

    def test_a_management_url_needs_an_address_from_the_text(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SW-05', name='Switch',
                                 management_url='https://198.51.100.1'), finish(), finish()]
        self.ask('add switch SW-05')
        self.assertIn('management_url (its address)', sent(wire))

    def test_a_value_must_appear_as_a_whole_word(self, wire):
        seen = 'printer.lan (192.0.2.5) at 4c:5e:0c:aa:bb:01, S/N CZ123, asset LAB-7.'
        self.assertFalse(agent.grounded('asset_id', '5', seen))
        self.assertFalse(agent.grounded('serial', 'CZ12', seen))
        self.assertTrue(agent.grounded('serial', 'cz123', seen))
        self.assertTrue(agent.grounded('asset_id', 'LAB-7', seen))
        self.assertFalse(agent.grounded('asset_id', 'printer', seen))
        wire.side_effect = [step('propose_device', asset_id='LAB-7', name='?'), finish(), finish()]
        response = self.ask(seen)
        self.assertIn('the asset ID is used instead', sent(wire))
        self.assertEqual(response.context['agent_result']['proposals'][0]['title'], 'New device LAB-7 (LAB-7)')

    def test_a_search_takes_one_string(self, wire):
        wire.side_effect = [step('search_devices', query=['192.0.2.1']), finish()]
        self.ask('find 192.0.2.1')
        self.assertIn('query is one string', sent(wire))

    def test_a_bad_row_rejects_the_whole_list_with_its_number(self, wire):
        wire.side_effect = [
            step('propose_devices', devices=[{'asset_id': 'SRV-01', 'name': 'x'},
                                             {'asset_id': 'SRV-01', 'serial': 'MADEUP'}]),
            finish(), finish()]
        response = self.ask('add SRV-01 twice')
        self.assertIn('device 2: Not found in the person', sent(wire))
        self.assertEqual(response.context['agent_result']['proposals'], [])

    def test_filling_an_existing_device_keeps_stored_values(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-01', name='Renamed', serial='CZ123', vendor='HPE'),
                            finish()]
        response = self.ask('SRV-01 is an HPE box, serial CZ123')
        self.assertContains(response, 'Fill in SRV-01 (Old server)')
        self.assertContains(response, 'left as it is: name')
        self.save(response)
        device = Device.objects.get(asset_id='SRV-01')
        self.assertEqual((device.name, device.serial, device.vendor), ('Old server', 'CZ123', 'HPE'))
        self.assertTrue(Change.objects.filter(device=device, before__startswith='Assistant — ').exists())

    def test_a_card_is_refused_once_the_device_has_changed(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-01', vendor='HPE'), finish()]
        response = self.ask('SRV-01 is from HPE')
        device = Device.objects.get(asset_id='SRV-01')
        device.vendor = 'Dell'
        device.save()
        self.assertContains(self.save(response), 'Nothing was saved', status_code=409)
        self.assertEqual(Device.objects.get(asset_id='SRV-01').vendor, 'Dell')

    def test_a_card_belongs_to_the_account_that_asked(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-09', name='Spare'), finish()]
        response = self.ask('add SRV-09 Spare')
        other = get_user_model().objects.create_user('other')
        other.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(other)
        self.assertContains(self.save(response), 'expired or is invalid', status_code=400)
        self.assertFalse(Device.objects.filter(asset_id='SRV-09').exists())

    def test_a_shared_ip_needs_confirmation_on_the_card(self, wire):
        Address.objects.create(device=Device.objects.get(asset_id='SRV-01'), ip='192.0.2.20')
        wire.side_effect = [step('propose_device', asset_id='SW-01', name='Switch', ip='192.0.2.20'), finish()]
        response = self.ask('add switch SW-01 at 192.0.2.20')
        self.assertContains(response, 'Record the IP anyway')
        self.assertContains(self.save(response), 'already recorded elsewhere', status_code=409)
        self.assertFalse(Device.objects.filter(asset_id='SW-01').exists())
        self.save(response, allow_duplicate='1')
        self.assertTrue(Device.objects.filter(asset_id='SW-01').exists())

    def test_ports_from_a_range(self, wire):
        wire.side_effect = [step('propose_ports', asset_id='SRV-01', names='eno[1-4]'), finish()]
        response = self.ask('SRV-01 has four ports eno1 to eno4')
        self.assertContains(response, 'Add 4 ports to SRV-01')
        self.save(response)
        self.assertEqual(list(NetworkPort.objects.values_list('name', flat=True)), ['eno1', 'eno2', 'eno3', 'eno4'])
        self.assertEqual(self.save(response).status_code, 409)
        self.assertEqual(NetworkPort.objects.count(), 4)

    def test_a_list_inside_brackets_is_not_a_port_name(self, wire):
        wire.side_effect = [step('propose_ports', asset_id='SRV-01', names=['sfp[1, 2]']), finish(), finish()]
        self.ask('SRV-01 has sfp1 and sfp2')
        self.assertIn('Not a port name: sfp[1, 2]', sent(wire))

    def test_a_move_card_uses_the_move_approval(self, wire):
        wire.side_effect = [step('propose_move', asset_id='SRV-01', rack='#%d' % self.rack.pk, unit=5), finish()]
        response = self.ask('move SRV-01 to U5 of rack A')
        approval = response.context['agent_result']['proposals'][0]['approval']
        self.client.post('/assistant/apply/', {'approval': approval})
        self.assertEqual(Device.objects.get(asset_id='SRV-01').start_u, 5)

    def test_tool_errors_go_back_to_the_model(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SW-02', name='Switch', ip='999.1.1.1', colour='red'),
                            step('propose_device', asset_id='SW-02', name='Switch', ip='999.1.1.1'),
                            finish('The IP address looks wrong.'), finish('The IP address looks wrong.')]
        response = self.ask('add SW-02 at 999.1.1.1')
        self.assertIn('Unknown fields: colour', sent(wire))
        self.assertIn('Enter a valid IPv4 or IPv6 address', sent(wire))
        self.assertContains(response, 'The IP address looks wrong.')
        self.assertEqual(response.context['agent_result']['proposals'], [])

    def test_values_missing_from_the_conversation_are_refused(self, wire):
        wire.side_effect = [step('propose_device', asset_id='104', name='Server', serial='ABC999', mac='aa:bb:cc:dd:ee:ff'),
                            step('next_asset_id', prefix='SRV'),
                            step('propose_device', asset_id='SRV-02', name='Server', service_tag='7XK2J93',
                                 management_url='https://192.0.2.15'),
                            finish()]
        response = self.ask('Dell with Service Tag 7XK2J93, iDRAC on 192.0.2.15')
        self.assertIn('Not found in the person\\\'s text or a tool result: asset_id', sent(wire))
        self.assertIn('serial, mac', sent(wire))
        proposals = response.context['agent_result']['proposals']
        self.assertEqual(len(proposals), 1)
        self.assertIn(('Address', '192.0.2.15 · management'), proposals[0]['lines'])

    def test_a_corrected_proposal_replaces_the_earlier_card(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-05', name='Server'),
                            step('propose_device', asset_id='SRV-05', name='Server', ip='192.0.2.15'),
                            step('propose_ports', asset_id='SRV-01', names='eno1'), finish()]
        response = self.ask('add SRV-05 Server at 192.0.2.15, and eno1 on SRV-01')
        titles = [proposal['title'] for proposal in response.context['agent_result']['proposals']]
        self.assertEqual(titles, ['New device SRV-05 (Server)', 'Add 1 port to SRV-01 (Old server)'])
        self.assertContains(response, '192.0.2.15 · management')

    def test_claiming_a_proposal_that_was_not_made_is_challenged(self, wire):
        wire.side_effect = [finish('I proposed the ports.'), finish('I could not prepare that.')]
        response = self.ask('add ports to SRV-01')
        self.assertIn('no propose_* tool has succeeded', sent(wire))
        self.assertContains(response, 'I could not prepare that.')
        self.assertContains(response, 'No change was proposed in this answer.')

    def test_addresses_left_out_of_a_proposal_are_raised(self, wire):
        wire.side_effect = [step('propose_device', asset_id='SRV-05', name='Server'), finish('Proposed.'),
                            finish('The iDRAC address belongs to another box.')]
        response = self.ask('add SRV-05 Server, iDRAC 192.0.2.15 aa:bb:cc:00:11:22')
        self.assertIn('Before finishing: the text also gives 192.0.2.15, aa:bb:cc:00:11:22', sent(wire))
        self.assertContains(response, 'belongs to another box')
        self.assertContains(response, 'Not used from your text: 192.0.2.15, aa:bb:cc:00:11:22')

    def test_a_refused_proposal_is_not_passed_off_as_made(self, wire):
        wire.side_effect = [step('propose_ports', asset_id='SRV-01', names='sfp[1, 2]'), finish('I proposed the ports.'),
                            finish('I proposed the ports.'), finish('The port names were refused.')]
        response = self.ask('SRV-01 has sfp1 and sfp2')
        self.assertIn('Before finishing: nothing was proposed by propose_ports', sent(wire))
        self.assertContains(response, 'No change was prepared: Not a port name: sfp[1, 2].')

    def test_tools_follow_the_account_permissions(self, wire):
        self.user.user_permissions.remove(*Permission.objects.filter(codename__in=('add_device', 'view_rack')))
        wire.side_effect = [step('propose_device', asset_id='SW-03', name='Switch'), finish(), finish()]
        response = self.ask('add SW-03')
        system = wire.call_args_list[0].kwargs['data']['messages'][0]['content']
        self.assertNotIn('- propose_device:', system)
        self.assertNotIn('- list_racks:', system)
        self.assertIn('- propose_ports:', system)
        self.assertIn('Unknown or unavailable tool', sent(wire))
        self.assertEqual(response.context['agent_result']['proposals'], [])

    def test_notes_are_not_sent_to_the_model(self, wire):
        wire.side_effect = [step('get_device', asset_id='SRV-01'), step('search_devices', query='SRV'), finish()]
        self.ask('what is SRV-01?')
        self.assertIn('Old server', sent(wire))
        self.assertNotIn('root password', sent(wire))

    def test_a_repeated_step_stops_the_turn(self, wire):
        wire.return_value = step('search_devices', query='x')
        response = self.ask('find x')
        self.assertContains(response, 'repeated the same step')
        self.assertEqual(wire.call_count, 3)

    def test_tool_calls_are_limited(self, wire):
        wire.side_effect = [step('search_devices', query=f'q{number}') for number in range(12)]
        response = self.ask('find everything')
        self.assertContains(response, 'step limit')
        self.assertEqual(len(response.context['agent_result']['steps']), agent.MAX_STEPS)

    def test_one_malformed_reply_is_retried(self, wire):
        wire.side_effect = [{'message': {'content': 'not json'}, 'done_reason': 'stop'}, finish('Hello.')]
        self.assertContains(self.ask('hi'), 'Hello.')

    def test_an_unreachable_model_is_reported(self, wire):
        wire.side_effect = OSError('refused')
        self.assertContains(self.ask('hi'), 'could not be reached')

    def test_commands_do_not_call_the_model(self, wire):
        self.assertContains(self.ask('search SRV-01'), 'Old server')
        wire.assert_not_called()

    def test_pasted_output_may_be_longer_than_a_question(self, wire):
        wire.side_effect = [finish('Nothing to add.')]
        self.assertContains(self.ask('x' * 3000), 'Nothing to add.')
        self.assertContains(self.ask('x' * 4001), '1 to 4000 characters', status_code=400)

    def test_earlier_turns_are_sent_as_context(self, wire):
        wire.side_effect = [finish('SRV-01 is in rack A.'), finish('Yes.')]
        self.ask('where is SRV-01?')
        self.ask('and is it a server?')
        messages = wire.call_args_list[1].kwargs['data']['messages']
        self.assertEqual([message['role'] for message in messages], ['system', 'user', 'assistant', 'user'])
        self.assertIn('SRV-01 is in rack A.', messages[2]['content'])


class AgentSettings(TestCase):
    def test_cloud_needs_explicit_opt_in(self):
        from infra.assistant import agent_config
        env = {'YOURINFRA_AGENT': '1', 'YOURINFRA_AI': 'openai', 'YOURINFRA_MODEL': 'm', 'OPENAI_API_KEY': 'k'}
        with patch.dict('os.environ', env):
            self.assertIsNone(agent_config())
        with patch.dict('os.environ', {**env, 'YOURINFRA_ALLOW_CLOUD': '1'}):
            self.assertIsNotNone(agent_config())
        with patch.dict('os.environ', {**env, 'YOURINFRA_AGENT': ''}):
            self.assertIsNone(agent_config())


class AgentTools(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')

    def test_next_asset_id_continues_the_numbering(self):
        for asset_id in ('SW-01', 'SW-07', 'sw-003', 'SWX-99', 'SW-old'):
            Device.objects.create(asset_id=asset_id, name=asset_id)
        self.assertEqual(agent.next_asset_id(self.user, {'prefix': 'sw-'}), {'asset_id': 'SW-008'})
        self.assertEqual(agent.next_asset_id(self.user, {'prefix': 'AP'}),
                         {'asset_id': 'AP-01', 'prefixes_in_use': ['SW', 'SWX'],
                          'note': 'No device uses this prefix yet. Prefer a prefix in use for the same kind of device.'})
        with self.assertRaises(agent.ToolError):
            agent.next_asset_id(self.user, {'prefix': '../x'})

    def test_free_units_respect_faces_and_height(self):
        rack = Rack.objects.create(name='B', location='Lab', units=6)
        Device.objects.create(asset_id='A', name='A', rack=rack, start_u=2, height_u=2, face='front')
        free = agent.free_units(self.user, {'rack': f'#{rack.pk}', 'height': 2})['free_start_units']
        self.assertEqual(free, [4, 5])
        rear = agent.free_units(self.user, {'rack': 'Lab / B', 'height': 2, 'face': 'rear'})['free_start_units']
        self.assertEqual(rear, [1, 2, 3, 4, 5])

    def test_list_networks_counts_like_the_network_page(self):
        Subnet.objects.create(cidr='192.0.2.0/29', reservations='192.0.2.1')
        for asset_id in ('LAB-01', 'LAB-02'):
            Device.objects.create(asset_id=asset_id, name=asset_id).addresses.create(ip='192.0.2.2')
        network, = agent.list_networks(self.user, {})['networks']
        self.assertEqual((network['recorded_addresses'], network['reserved_addresses'],
                          network['available_addresses']), (1, 1, 4))

    def test_list_networks_shortens_huge_ipv6_counts(self):
        Subnet.objects.create(cidr='2001:db8::/64')
        network, = agent.list_networks(self.user, {})['networks']
        self.assertEqual(network['available_addresses'], 'about 1.8 x 10^19')

    def test_free_ips_only_for_recorded_networks(self):
        Subnet.objects.create(cidr='192.0.2.0/29')
        Address.objects.create(device=Device.objects.create(asset_id='A', name='A'), ip='192.0.2.1')
        self.assertEqual(agent.free_ips(self.user, {'network': '192.0.2.0/29', 'count': 2})['unrecorded'],
                         ['192.0.2.2', '192.0.2.3'])
        with self.assertRaises(agent.ToolError):
            agent.free_ips(self.user, {'network': '198.51.100.0/24'})

    def test_an_ip_is_found_only_when_the_text_has_that_address(self):
        text = 'Add LAB-01 at 192.0.2.50'
        card = agent.propose_device(self.user, {'asset_id': 'LAB-01', 'name': 'LAB-01', 'ip': '192.0.2.50'}, text)
        self.assertIn('proposal', card)
        for made_up in ('192.0.2.5', '192.0.2.6', '92.0.2.50'):
            with self.subTest(made_up), self.assertRaisesRegex(agent.ToolError, 'Not found .*: ip'):
                agent.propose_device(self.user, {'asset_id': 'LAB-01', 'name': 'LAB-01', 'ip': made_up}, text)

    def test_addresses_are_compared_as_addresses(self):
        self.assertTrue(agent.grounded('ip', '2001:db8::1', 'at [2001:0DB8:0:0::1]:22'))
        self.assertTrue(agent.grounded('ip', '192.0.2.5', 'ip:192.0.2.5, port 8080'))
        self.assertTrue(agent.grounded('ip', 'nas.example.lan', 'open https://nas.example.lan/'))
        self.assertFalse(agent.grounded('ip', '2001:db8::1', 'at 2001:db8::10'))
        self.assertFalse(agent.grounded('ip', 'nas.example', 'open https://nas.example.lan/'))


JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 64


@patch.dict('os.environ', {**AGENT_ENV, 'YOURINFRA_VISION_MODEL': 'fixture:vision'})
@patch('infra.assistant.request_json')
class AgentPhotos(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)

    def send(self, data=JPEG, name='label.jpg', **extra):
        return self.client.post('/assistant/', {'photo': SimpleUploadedFile(name, data), **extra})

    def test_the_text_of_a_photo_goes_to_the_agent_and_is_shown(self, wire):
        wire.side_effect = [{'message': {'content': json.dumps({'text': 'DELL\nS/N 7XK2J93'})}, 'done_reason': 'stop'},
                            step('propose_device', asset_id='SRV-02', name='Server', serial='7XK2J93'), finish('Ready.')]
        response = self.send(question='add this as SRV-02')
        first = wire.call_args_list[0].kwargs['data']
        self.assertEqual(first['model'], 'fixture:vision')
        self.assertEqual(len(first['messages'][-1]['images']), 1)
        self.assertIn('S/N 7XK2J93', str(wire.call_args_list[1]))
        self.assertContains(response, 'Read from the photo')
        self.assertContains(response, 'New device SRV-02 (Server)')

    def test_label_fixtures_show_evidence_and_skip_ambiguous_values(self, wire):
        for transcription, proposed, rejected in (
            ('Model: PowerEdge R740\nS/N: 7XK2J93\nMAC: 4c:d9:8f:00:11:22',
             {'model': 'PowerEdge R740', 'serial': '7XK2J93', 'mac': '4c:d9:8f:00:11:22'}, ''),
            ('Model: PowerEdge R740\nS/N: 7XK2J9?', {'serial': '7XK2J9'}, 'serial'),
            ('S/N: 7XK2J93\nS/N: 7XK2J98', {'serial': '7XK2J93'}, 'serial'),
            ('MAC: 4c:d9:8f:00:11:22\nMAC: 4c:d9:8f:00:11:33', {'mac': '4c:d9:8f:00:11:22'}, 'mac'),
        ):
            with self.subTest(transcription=transcription):
                kwargs = {'asset_id': 'SRV-02', 'name': 'Server'}
                wire.side_effect = [
                    {'message': {'content': json.dumps({'text': transcription})}, 'done_reason': 'stop'},
                    step('propose_device', **kwargs, **proposed),
                    *([step('propose_device', **kwargs)] if rejected else []),
                    finish('Ready.'), finish('Ready.'),
                ]
                response = self.send(question='Add this as SRV-02')
                draft, = response.context['agent_result']['proposals']
                if rejected:
                    self.assertIn(f'unclear or conflicting {rejected}', sent(wire))
                    self.assertContains(response, 'Check the photo for unclear or conflicting values')
                    self.assertEqual(draft['evidence'], [])
                else:
                    self.assertContains(response, 'Sources for hardware identifiers')
                    self.assertEqual([item[3] for item in draft['evidence']],
                                     ['Model: PowerEdge R740', 'S/N: 7XK2J93', 'MAC: 4c:d9:8f:00:11:22'])
                self.assertEqual(Device.objects.count(), 0)
                wire.reset_mock()

    def test_partial_model_uses_the_full_labeled_value_in_pasted_inventory(self, wire):
        wire.side_effect = [
            step('propose_device', asset_id='SRV-02', name='Server', model='R740'),
            finish('Ready.'),
        ]
        response = self.client.post('/assistant/', {'question': 'Add SRV-02.\nProduct Name: PowerEdge R740'})
        draft, = response.context['agent_result']['proposals']
        self.assertIn(('Model', 'PowerEdge R740'), draft['lines'])
        self.assertEqual(draft['evidence'][0][3], 'Product Name: PowerEdge R740')

    def test_model_missing_from_pasted_inventory_is_left_blank(self, wire):
        kwargs = {'asset_id': 'SRV-02', 'name': 'Server'}
        wire.side_effect = [
            step('propose_device', **kwargs, model='PowerEdge R740', serial='7XK2J93'),
            step('propose_device', **kwargs, serial='7XK2J93'),
            finish('Ready.'),
        ]
        response = self.client.post('/assistant/', {'question': 'Add SRV-02.\nSerial Number: 7XK2J93'})
        draft, = response.context['agent_result']['proposals']
        self.assertIn('copy it from the supplied text', sent(wire))
        self.assertEqual([item[3] for item in draft['evidence']], ['Serial Number: 7XK2J93'])
        self.assertNotIn('Model', [label for label, _ in draft['lines']])

    def test_a_reply_in_a_code_block_is_read(self, wire):
        fenced = '```json\n' + json.dumps({'text': 'S/N 7XK2J93'}) + '\n```'
        wire.side_effect = [{'message': {'content': fenced}, 'done_reason': 'stop'},
                            {'message': {'content': '```\n{"tool": "finish", "args": {"summary": "Read."}}\n```'},
                             'done_reason': 'stop'}]
        response = self.send()
        self.assertContains(response, 'S/N 7XK2J93')
        self.assertContains(response, 'Read.')

    def test_a_photo_without_a_question_is_enough(self, wire):
        wire.side_effect = [{'message': {'content': json.dumps({'text': 'S/N 1'})}, 'done_reason': 'stop'}, finish('Hm.')]
        self.assertContains(self.send(), 'Hm.')

    def test_only_images_within_the_limit_are_sent(self, wire):
        self.assertContains(self.send(data=b'%PDF-1.7'), 'must be a JPEG, PNG or WebP', status_code=400)
        self.assertContains(self.send(data=JPEG + b'\x00' * agent.PHOTO_LIMIT), 'larger than', status_code=400)
        wire.assert_not_called()

    def test_photos_need_a_vision_model(self, wire):
        with patch.dict('os.environ', {'YOURINFRA_VISION_MODEL': ''}):
            self.assertNotContains(self.client.get('/assistant/'), 'name="photo"')
            self.assertContains(self.send(question='hello'), 'Reading photos is not set up', status_code=400)
            wire.assert_not_called()
        self.assertContains(self.client.get('/assistant/'), 'name="photo"')

    def test_openai_gets_the_photo_as_a_data_url(self, wire):
        from infra.assistant import model_reply
        wire.return_value = {'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}]}
        model_reply(('openai', 'm', 'https://api.openai.com/v1/chat/completions', 'k'), 's',
                    [{'role': 'user', 'content': 'read'}], images=[('image/jpeg', JPEG)])
        content = wire.call_args.kwargs['data']['messages'][-1]['content']
        self.assertEqual(content[0], {'type': 'text', 'text': 'read'})
        self.assertTrue(content[1]['image_url']['url'].startswith('data:image/jpeg;base64,/9j/'))


@patch.dict('os.environ', {**AGENT_ENV, 'YOURINFRA_MAC_LOOKUP': '1'})
@patch('infra.macvendor.time.sleep')
@patch('infra.macvendor.request_text', return_value=(200, 'Dell Inc.'))
@patch('infra.assistant.request_json')
class MacVendorLookup(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)

    def ask(self, question, **extra):
        return self.client.post('/assistant/', {'question': question, **extra})

    def test_only_prefixes_are_sent_and_only_with_consent(self, wire, online, sleep):
        wire.side_effect = [finish('Dell.')]
        response = self.ask('who made 4c-d9-8f-00-11-22 and da:a1:19:00:11:22?', mac_lookup='1')
        online.assert_called_once_with('https://api.macvendors.com/4C:D9:8F', internet=True)
        self.assertIn('MAC vendors looked up online', sent(wire))
        self.assertIn('Dell Inc.', sent(wire))
        self.assertContains(response, 'MAC vendors looked up online (2)')
        self.assertContains(response, 'locally administered')

        wire.side_effect = [finish('No.')]
        self.ask('who made 4c-d9-8f-00-11-22?')
        online.assert_called_once()

    def test_answers_are_cached(self, wire, online, sleep):
        from infra import macvendor
        self.assertEqual(macvendor.vendor('4cd98f001122')[1], 'Dell Inc.')
        self.assertEqual(macvendor.vendor('4c:d9:8f:aa:bb:cc')[1:], ('Dell Inc.', 'from the cache'))
        online.assert_called_once()

    def test_the_option_needs_the_setting(self, wire, online, sleep):
        self.assertContains(self.client.get('/assistant/'), 'name="mac_lookup"')
        with patch.dict('os.environ', {'YOURINFRA_MAC_LOOKUP': ''}):
            self.assertNotContains(self.client.get('/assistant/'), 'name="mac_lookup"')
            wire.side_effect = [finish('No.')]
            self.ask('who made 4c-d9-8f-00-11-22?', mac_lookup='1')
        online.assert_not_called()

    def test_a_failing_service_is_reported_to_the_model(self, wire, online, sleep):
        online.return_value = (429, '')
        wire.side_effect = [finish('Unknown.')]
        self.assertContains(self.ask('who made 4c-d9-8f-00-11-22?', mac_lookup='1'), 'the lookup failed')
