import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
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
        response = self.ask('Add this: Dell R740, Service Tag 7XK2J93, iDRAC 192.0.2.15 aa-bb-cc-00-11-22')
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

    def test_free_ips_only_for_recorded_networks(self):
        Subnet.objects.create(cidr='192.0.2.0/29')
        Address.objects.create(device=Device.objects.create(asset_id='A', name='A'), ip='192.0.2.1')
        self.assertEqual(agent.free_ips(self.user, {'network': '192.0.2.0/29', 'count': 2})['unrecorded'],
                         ['192.0.2.2', '192.0.2.3'])
        with self.assertRaises(agent.ToolError):
            agent.free_ips(self.user, {'network': '198.51.100.0/24'})
