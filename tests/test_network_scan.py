import json
import socket
import subprocess
from ipaddress import ip_address, ip_network
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import TestCase

from infra import agent, arpssh, netscan
from infra.assistant import time_limit
from infra.models import Address, AssistantSettings, AuditEntry, Device, Subnet

CIDR = '192.0.2.0/24'
CONFIG = ('ollama', 'm', 'http://127.0.0.1:11434/api/chat', '')
HOSTS = [{'ip': '192.0.2.10', 'mac': '', 'name': 'known.lan', 'ports': [22]},
         {'ip': '192.0.2.20', 'mac': 'aa:bb:cc:00:00:20', 'name': 'printer.lan', 'ports': [9100]},
         {'ip': '192.0.2.30', 'mac': '', 'name': '', 'ports': []}]


def call(tool, **args):
    return json.dumps({'tool': tool, 'args': args})


class ScanToolTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('operator')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        Subnet.objects.create(name='LAN', cidr=CIDR)
        known = Device.objects.create(asset_id='NET-01', name='Known')
        Address.objects.create(device=known, ip='192.0.2.10', role='lan')

    def run_agent(self, *replies, **options):
        with patch('infra.agent.model_reply', side_effect=replies) as model, \
                patch('infra.agent.netscan.scan', return_value=[{'seen_by': '', **host} for host in HOSTS]) as scan:
            result = agent.run(CONFIG, self.user, f'find new devices in {CIDR}', **options)
        return result, model, scan

    def test_unrecorded_hosts_come_back_as_one_card(self):
        result, _, _ = self.run_agent(call('scan_network', network=CIDR), call('finish', summary='Done.'), scan=True)
        [proposal] = result['proposals']
        self.assertEqual([line[0] for line in proposal['lines']], ['NET-02', 'NET-03', 'Open ports'])
        self.assertIn('printer · 192.0.2.20 · aa:bb:cc:00:00:20', proposal['lines'][0][1])
        self.assertIn('192.0.2.30', proposal['lines'][1][1])
        self.assertEqual(result['unused'], [])
        self.assertEqual(Device.objects.count(), 1)

    def test_the_model_cannot_replace_the_card_of_a_scan(self):
        again = call('propose_devices', devices=[{'asset_id': 'NET-02', 'name': 'x', 'ip': '192.0.2.20'}])
        result, model, _ = self.run_agent(call('scan_network', network=CIDR), again,
                                          call('finish', summary='Done.'), scan=True)
        [proposal] = result['proposals']
        self.assertEqual(proposal['lines'][-1][0], 'Open ports')
        self.assertNotIn('printer', str(model.call_args.args[2]))

    def test_without_the_tick_nothing_is_scanned(self):
        result, model, scan = self.run_agent(call('scan_network', network=CIDR), call('finish', summary='No.'))
        scan.assert_not_called()
        self.assertEqual(result['proposals'], [])
        self.assertIn('tick "Scan the network"', model.call_args.args[1])

    def test_one_scan_for_each_question(self):
        _, _, scan = self.run_agent(call('scan_network', network=CIDR), call('scan_network', network=CIDR + ' '),
                                    call('finish', summary='Done.'), scan=True)
        self.assertEqual(scan.call_count, 1)

    def test_only_a_recorded_private_network(self):
        Subnet.objects.create(name='Public', cidr='8.8.8.0/24')
        Subnet.objects.create(name='Wide', cidr='10.0.0.0/16')
        for network in ('198.51.100.0/24', '8.8.8.0/24', '10.0.0.0/16'):
            with patch('infra.agent.netscan.scan') as scan, self.assertRaises(agent.ToolError):
                agent.scan_network(self.user, {'network': network})
            scan.assert_not_called()

    def test_the_account_must_be_able_to_add_devices(self):
        viewer = User.objects.create_user('viewer')
        viewer.user_permissions.add(*Permission.objects.filter(codename__startswith='view_'))
        self.assertNotIn('scan_network', agent.available_tools(viewer))


class ComposerTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='long-enough-password'))

    def test_the_tick_is_offered_unless_the_scan_is_switched_off(self):
        env = {'YOURINFRA_AI': 'ollama', 'YOURINFRA_MODEL': 'm', 'YOURINFRA_AGENT': '1', 'YOURINFRA_SCAN': '0'}
        with patch.dict('os.environ', env):
            self.assertNotContains(self.client.get('/assistant/'), 'name="network_scan"')
        with patch.dict('os.environ', {**env, 'YOURINFRA_SCAN': '1'}):
            self.assertContains(self.client.get('/assistant/'), 'name="network_scan"')

    def test_the_environment_turns_the_scan_off_over_saved_settings(self):
        AssistantSettings.objects.create(provider='ollama', model='m', agent=True, scan=True)
        with patch.dict('os.environ', {'YOURINFRA_SCAN': '0'}):
            self.assertNotContains(self.client.get('/assistant/'), 'name="network_scan"')


class ProbeTests(TestCase):
    def test_open_refused_and_silent_ports(self):
        with socket.create_server(('127.0.0.1', 0)) as server:
            port = server.getsockname()[1]
            self.assertIs(netscan.probe(('127.0.0.1', port)), True)
        self.assertIs(netscan.probe(('127.0.0.1', port)), False)
        with patch('infra.netscan.socket.create_connection', side_effect=TimeoutError):
            self.assertIsNone(netscan.probe(('192.0.2.1', 22)))

    def test_answering_hosts_and_neighbours_are_found(self):
        answers = {('192.0.2.1', 22): True, ('192.0.2.2', 80): False}
        with patch('infra.netscan.probe', side_effect=answers.get), \
                patch('infra.netscan.arp_table', return_value={'192.0.2.3': 'aa:bb:cc:00:00:03'}), \
                patch('infra.netscan.host_names', return_value={}):
            found = netscan.scan(ip_network('192.0.2.0/29'))
        self.assertEqual([(host['ip'], host['ports'], host['mac']) for host in found],
                         [('192.0.2.1', [22], ''), ('192.0.2.2', [], ''), ('192.0.2.3', [], 'aa:bb:cc:00:00:03')])

    def test_macos_arp_output_is_read(self):
        output = ('? (192.0.2.1) at 2:b:c:0:11:f on en0 ifscope [ethernet]\n'
                  '? (192.0.2.7) at (incomplete) on en0 ifscope [ethernet]\n'
                  '? (192.0.2.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]\n')
        with patch('infra.netscan.subprocess.run') as run:
            run.return_value.stdout = output
            self.assertEqual(netscan.arp_command(), {'192.0.2.1': '02:0b:0c:00:11:0f'})

    def test_a_network_where_everything_answers_is_refused(self):
        with patch('infra.netscan.probe', return_value=True), patch('infra.netscan.arp_table', return_value={}), \
                self.assertRaises(ValueError):
            netscan.scan(ip_network(CIDR))


class ArpSourceTests(TestCase):
    def test_sources_cannot_become_ssh_options(self):
        self.assertEqual(arpssh.parse_sources('root@router\n pi@192.0.2.5:2222'),
                         [('root', 'router', 22), ('pi', '192.0.2.5', 2222)])
        for bad in ('-oProxyCommand=x@host', 'root@-oProxyCommand=x', 'root@host;id', 'host', 'a@b:70000'):
            with self.assertRaises(ValueError):
                arpssh.parse_sources(bad)

    def test_the_tables_of_several_systems_are_read(self):
        output = ('10.0.0.1 dev br0 lladdr AA:BB:CC:00:00:01 REACHABLE\n'
                  '10.0.0.2 dev br0  FAILED\n'
                  '? (10.0.0.3) at 2:b:c:0:11:f on en0 ifscope [ethernet]\n'
                  '  10.0.0.4          aa-bb-cc-00-00-04     dynamic\n'
                  '  10.0.0.255        ff-ff-ff-ff-ff-ff     static\n')
        self.assertEqual(arpssh.parse_table(output), {'10.0.0.1': 'aa:bb:cc:00:00:01', '10.0.0.3': '02:0b:0c:00:11:0f',
                                                      '10.0.0.4': 'aa:bb:cc:00:00:04'})

    def test_a_source_that_fails_is_named_and_the_others_are_kept(self):
        def read(source, location):
            return ({}, 'Permission denied') if source[1] == 'bad' else ({'10.0.0.1': 'aa:bb:cc:00:00:01'}, '')
        with patch.dict('os.environ', {'YOURINFRA_SSH_KEY': '/tmp/key'}), patch('infra.arpssh.read_source', read):
            table, errors = arpssh.collect([('a', 'good', 22), ('a', 'bad', 22)])
        self.assertEqual(table, {'10.0.0.1': ('aa:bb:cc:00:00:01', 'good')})
        self.assertEqual(errors, ['bad: Permission denied'])

    def test_a_segment_seen_only_by_a_source_is_part_of_the_scan(self):
        remote = {'10.9.0.7': ('aa:bb:cc:00:00:07', 'router'), '10.8.0.7': ('aa:bb:cc:00:00:08', 'router')}
        with patch('infra.netscan.probe', return_value=None), patch('infra.netscan.arp_table', return_value={}), \
                patch('infra.netscan.host_names', return_value={}):
            found = netscan.scan(ip_network('10.9.0.0/24'), lambda: remote)
        self.assertEqual([(host['ip'], host['mac'], host['seen_by']) for host in found],
                         [('10.9.0.7', 'aa:bb:cc:00:00:07', 'router')])

    def test_the_sources_are_read_after_the_probes(self):
        probed = []

        def probe(target):
            probed.append(target)

        def remote():
            self.assertEqual(len(probed), 254 * len(netscan.PORTS))
            return {}
        with patch('infra.netscan.probe', probe), patch('infra.netscan.arp_table', return_value={}), \
                patch('infra.netscan.host_names', return_value={}):
            netscan.scan(ip_network('10.9.0.0/24'), remote)

    def test_short_mac_addresses_in_pasted_text_are_padded(self):
        self.assertEqual(agent.pad_macs('at 2:b:c:0:11:f on en0'), 'at 02:0b:0c:00:11:0f on en0')


class ChangedAddressTests(TestCase):
    def setUp(self):
        for asset_id, ip, mac in (('PC-01', '10.9.0.10', 'aa:bb:cc:00:00:01'), ('PC-02', '10.9.0.20', 'aa:bb:cc:00:00:02'),
                                  ('PC-03', '10.9.0.30', '')):
            Address.objects.create(device=Device.objects.create(asset_id=asset_id, name=asset_id), ip=ip, mac=mac, role='lan')

    def compare(self, *found):
        new, notices = agent.compare_with_records([{'ip': ip, 'mac': mac} for ip, mac in found])
        return [host['ip'] for host in new], notices

    def test_a_moved_device_and_a_stranger_at_its_neighbours_address_are_reported(self):
        new, notices = self.compare(('10.9.0.11', 'aa:bb:cc:00:00:01'), ('10.9.0.20', 'aa:bb:cc:00:00:99'))
        self.assertEqual(new, ['10.9.0.20'])
        self.assertIn('PC-01', notices[0])
        self.assertIn('now answers at 10.9.0.11', notices[0])
        self.assertIn('recorded for PC-02', notices[1])

    def test_unchanged_or_indistinguishable_hosts_are_silent(self):
        found = (('10.9.0.10', 'aa:bb:cc:00:00:01'), ('10.9.0.20', ''), ('10.9.0.30', 'aa:bb:cc:00:00:33'))
        self.assertEqual(self.compare(*found), ([], []))


class HostKeyTests(TestCase):
    def test_a_source_named_by_asset_id_follows_the_device(self):
        device = Device.objects.create(asset_id='LAB_1', name='Router')
        address = Address.objects.create(device=device, ip='10.9.0.1', role='management')
        source = arpssh.parse_sources('arp@LAB_1')[0]
        self.assertEqual(arpssh.locate(source), ('10.9.0.1', f'yourinfra-device-{device.pk}'))
        address.ip = '10.9.0.2'
        address.save()
        self.assertEqual(arpssh.locate(source), ('10.9.0.2', f'yourinfra-device-{device.pk}'))
        self.assertEqual(arpssh.locate(('arp', 'router', 2222)), ('router', '[router]:2222'))

    def test_a_changed_key_is_explained(self):
        stderr = ('@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nThe fingerprint for the ED25519 key sent by the '
                  'remote host is\nSHA256:abc123.\nHost key verification failed.\n')
        message = arpssh.explain(stderr, 255)
        self.assertIn('SHA256:abc123', message)
        self.assertIn('Forget host key', message)

    def test_only_a_configured_source_can_be_forgotten(self):
        self.client.force_login(User.objects.create_superuser('admin', password='long-enough-password'))
        with patch.dict('os.environ', {'YOURINFRA_ARP_HOSTS': 'arp@router'}), \
                patch('infra.assistant_views.forget_host_key', return_value=True) as forget:
            self.client.post('/assistant/settings/', {'forget': 'arp@other', 'password': 'long-enough-password'})
            forget.assert_not_called()
            self.client.post('/assistant/settings/', {'forget': 'arp@router'})
        forget.assert_called_once_with(('arp', 'router', 22))


class SlowModelTests(TestCase):
    def test_a_slow_model_is_not_reported_as_unreachable(self):
        user = User.objects.create_superuser('slow', password='long-enough-password')
        with patch('infra.agent.model_reply', side_effect=TimeoutError), self.settings(AGENT_TIME_LIMIT=600):
            self.assertIn('did not answer in time', agent.run(CONFIG, user, 'hello')['stopped'])


class SmallModelGuardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('guard', password='long-enough-password')
        Device.objects.create(asset_id='SRV-01', name='Server')

    def seen(self, text):
        return agent.Seen(text, text)

    def test_an_empty_search_points_to_the_device_the_person_named(self):
        result = agent.search_devices(self.user, {'query': 'ABC1'}, self.seen('The serial of srv-01 is ABC1'))
        self.assertEqual(result['named_by_the_person'][0]['asset_id'], 'SRV-01')

    def test_a_list_without_asset_ids_is_numbered(self):
        text = 'a 192.0.2.1 aa:bb:cc:00:00:01\nb 192.0.2.2 aa:bb:cc:00:00:02'
        rows = [{'name': 'a', 'ip': '192.0.2.1', 'mac': 'aa:bb:cc:00:00:01'},
                {'name': 'b', 'ip': '192.0.2.2', 'mac': 'aa:bb:cc:00:00:02'}]
        result = agent.propose_devices(self.user, {'devices': rows}, self.seen(text))
        self.assertEqual([line[0] for line in result['proposal']['lines']], ['DEV-01', 'DEV-02'])
        one = [agent.propose_device(self.user, row, self.seen(text))['proposal']['title'] for row in (rows[1], rows[0], rows[1])]
        self.assertEqual(one, ['New device DEV-02 (b)', 'New device DEV-01 (a)', 'New device DEV-02 (b)'])


class TimeLimitTests(TestCase):
    def test_saved_limit_wins_over_the_environment(self):
        with self.settings(AGENT_TIME_LIMIT=90):
            self.assertEqual(time_limit(), 90)
            AssistantSettings.objects.create(pk=1, time_limit=600)
            self.assertEqual(time_limit(), 600)


class ScanPolicyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('scanner', password='long-enough-password')
        self.subnet = Subnet.objects.create(cidr='10.9.0.0/24')

    def scan(self):
        return agent.scan_network(self.user, {'network': '10.9.0.0/24'})

    def test_a_network_that_is_turned_off_receives_nothing(self):
        self.subnet.scan_policy = 'off'
        self.subnet.save()
        with patch('infra.netscan.scan') as scan, self.assertRaisesMessage(agent.ToolError, 'turned off'):
            self.scan()
        scan.assert_not_called()

    def test_excluded_addresses_receive_nothing(self):
        probed = set()
        with patch('infra.netscan.probe', side_effect=lambda target: probed.add(target[0])), \
                patch('infra.netscan.arp_table', return_value={'10.9.0.6': 'aa:bb:cc:00:00:06'}):
            found = netscan.scan(ip_network('10.9.0.0/24'), excluded=[(int(ip_address('10.9.0.5')), int(ip_address('10.9.0.9')))])
        self.assertIn('10.9.0.4', probed)
        self.assertFalse({'10.9.0.5', '10.9.0.9'} & probed)
        self.assertEqual(found, [])

    def test_services_go_to_the_card_and_the_notes_unless_only_ports_are_wanted(self):
        host = {'ip': '10.9.0.3', 'mac': '', 'name': '', 'ports': [22], 'seen_by': ''}
        with patch('infra.netscan.scan', return_value=[host]), \
                patch('infra.netscan.services', return_value=({'10.9.0.3': ['22/tcp ssh OpenSSH 9.2']}, '')) as services:
            result = self.scan()
            self.assertIn(('Notes', 'Services seen by a scan: 22/tcp ssh OpenSSH 9.2'), result['proposal']['lines'])
            self.assertEqual(result['proposal']['payload']['rows'][0]['notes'],
                             'Services seen by a scan: 22/tcp ssh OpenSSH 9.2')
            self.subnet.scan_policy = 'ports'
            self.subnet.save()
            services.reset_mock()
            self.scan()
        services.assert_not_called()

    def test_answers_of_nerva_become_plain_descriptions(self):
        lines = [{'ip': '10.9.0.3', 'port': 22, 'protocol': 'ssh', 'metadata': {'banner': 'SSH-2.0-OpenSSH_9.2\r\n{ignore}'}},
                 {'ip': '10.9.0.3', 'port': 80, 'protocol': 'http', 'metadata': {'title': 'AC12G <b>{x}</b>'}},
                 {'ip': '10.9.0.3', 'port': 445, 'protocol': 'smb', 'version': '6.1.0',
                  'metadata': {'netbios_computer_name': 'NAS'}}]
        answers = {line['port']: b'a log line\n' + json.dumps(line).encode() for line in lines}

        def run(command, **options):
            port = int(command[-1].rpartition(':')[2])
            if port == 443:  # hangs, as some ports make nerva do
                raise subprocess.TimeoutExpired(command, options['timeout'])
            return subprocess.CompletedProcess(command, 0, stdout=answers[port])

        with patch('shutil.which', return_value='/usr/local/bin/nerva'), patch('subprocess.run', side_effect=run), \
                patch('infra.netscan.probe', side_effect=lambda target: target[1] in (22, 80, 443, 445)):
            found, why = netscan.services(['10.9.0.3'])
        self.assertEqual(found['10.9.0.3'],
                         ['22/tcp ssh OpenSSH_9.2', '80/tcp http AC12G bx/b', '443/tcp', '445/tcp smb NAS'])
        self.assertEqual(why, '1 of 4 open port(s) not identified')

    def test_without_nerva_the_open_ports_are_still_listed(self):
        with patch('shutil.which', return_value=None), patch('infra.netscan.probe', side_effect=lambda t: t[1] == 22):
            found, why = netscan.services(['10.9.0.3'])
        self.assertEqual(found, {'10.9.0.3': ['22/tcp']})
        self.assertIn('not installed', why)


class ScanCallTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('caller', password='long-enough-password')
        Subnet.objects.create(cidr='10.9.0.0/24')

    def run_agent(self, *networks):
        replies = [call('scan_network', network=network) for network in networks]
        replies.append(call('finish', summary='No devices were found.'))
        with patch('infra.agent.model_reply', side_effect=replies), patch('infra.netscan.scan', return_value=[]) as scan:
            return agent.run(CONFIG, self.user, 'scan', scan=True), scan

    def test_a_refused_call_can_be_corrected(self):
        result, scan = self.run_agent('', '10.9.0.0/24')
        scan.assert_called_once()
        self.assertEqual(result['unscanned'], '')

    def test_a_scan_is_in_the_audit_log(self):
        self.run_agent('10.9.0.0/24')
        entry = AuditEntry.objects.get(action='scanned')
        self.assertEqual((entry.action, entry.kind, entry.label), ('scanned', 'IP network', '10.9.0.0/24: 0 host(s) found'))

    def test_an_answer_without_a_scan_says_so(self):
        Subnet.objects.update(scan_policy='off')
        result, scan = self.run_agent('10.9.0.0/24')
        scan.assert_not_called()
        self.assertIn('turned off', result['unscanned'])

    def test_a_card_is_not_reported_as_a_timeout(self):
        host = {'ip': '10.9.0.3', 'mac': '', 'name': '', 'ports': [], 'seen_by': ''}
        replies = [call('scan_network', network='10.9.0.0/24'), TimeoutError]
        with patch('infra.agent.model_reply', side_effect=replies), patch('infra.netscan.scan', return_value=[host]), \
                patch('infra.netscan.services', return_value=({}, '')):
            result = agent.run(CONFIG, self.user, 'scan', scan=True)
        self.assertEqual(result['stopped'], '')
        self.assertIn('1 host(s) found', result['summary'])
        self.assertEqual(len(result['proposals']), 1)
