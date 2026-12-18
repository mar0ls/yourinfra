import json
import socket
from ipaddress import ip_network
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import TestCase

from infra import agent, netscan
from infra.models import Address, Device, Subnet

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
                patch('infra.agent.netscan.scan', return_value=HOSTS) as scan:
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

    def test_the_tick_is_offered_only_when_enabled(self):
        env = {'YOURINFRA_AI': 'ollama', 'YOURINFRA_MODEL': 'm', 'YOURINFRA_AGENT': '1', 'YOURINFRA_SCAN': ''}
        with patch.dict('os.environ', env):
            self.assertNotContains(self.client.get('/assistant/'), 'name="network_scan"')
        with patch.dict('os.environ', {**env, 'YOURINFRA_SCAN': '1'}):
            self.assertContains(self.client.get('/assistant/'), 'name="network_scan"')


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
