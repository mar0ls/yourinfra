import base64
import csv
import hashlib
import hmac
import io
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.contrib.auth.models import Permission, User
from django.test import TestCase

from infra.models import Address, AuditEntry, Device

KEY = '00112233445566778899aabbccddeeff'
ENV = {'YOURINFRA_GUACAMOLE_URL': 'http://127.0.0.1:8080/guacamole/', 'YOURINFRA_GUACAMOLE_KEY': KEY}


def decrypted(data):
    key = bytes.fromhex(KEY)
    decryptor = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).decryptor()
    padded = decryptor.update(base64.b64decode(data)) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    signed = unpadder.update(padded) + unpadder.finalize()
    signature, document = signed[:32], signed[32:]
    assert hmac.compare_digest(signature, hmac.new(key, document, hashlib.sha256).digest())
    return json.loads(document)


@patch.dict('os.environ', ENV)
class RemoteSessionTests(TestCase):
    def setUp(self):
        self.device = Device.objects.create(asset_id='LAB-01', name='Router; core')
        Address.objects.create(device=self.device, ip='192.0.2.9', role='lan')
        self.address = Address.objects.create(device=self.device, ip='192.0.2.1', role='management')
        self.url = f'/devices/{self.device.pk}/connect/{self.address.pk}/ssh/'
        self.admin = User.objects.create_superuser('admin', password='long-enough-password')
        self.client.force_login(self.admin)

    def test_the_gateway_receives_one_short_lived_connection(self):
        response = self.client.get(self.url)
        target = urlsplit(response['Location'])
        self.assertEqual((target.netloc, target.path), ('127.0.0.1:8080', '/guacamole/'))
        document = decrypted(parse_qs(target.query)['data'][0])
        self.assertEqual(document['username'], 'admin')
        rdp = self.client.get(self.url.replace('/ssh/', '/rdp/'))
        parameters = decrypted(parse_qs(urlsplit(rdp['Location']).query)['data'][0])['connections']['LAB-01 RDP']['parameters']
        self.assertEqual(parameters, {'hostname': '192.0.2.1', 'port': '3389', 'cert-tofu': 'true'})
        self.assertEqual(document['connections'],
                         {'LAB-01 SSH': {'protocol': 'ssh', 'parameters': {'hostname': '192.0.2.1', 'port': '22'}}})

    def test_a_session_and_an_export_are_in_the_audit_log(self):
        events = AuditEntry.objects.filter(action__in=('opened', 'exported')).order_by('pk')
        self.client.head(self.url)
        self.assertFalse(events.exists())
        self.client.get(self.url)
        self.client.get('/export/?format=mremoteng')
        self.assertEqual([(entry.action, entry.actor_name, entry.label) for entry in events],
                         [('opened', 'admin', 'Router; core [LAB-01]: SSH to 192.0.2.1'),
                          ('exported', 'admin', 'mremoteng file')])

    def test_connecting_needs_its_own_permission(self):
        viewer = User.objects.create_user('viewer')
        viewer.user_permissions.add(Permission.objects.get(codename='view_device'))
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        page = self.client.get(f'/devices/{self.device.pk}/')
        self.assertContains(page, 'ssh://192.0.2.1')
        self.assertContains(page, f'/devices/{self.device.pk}/connect/{self.address.pk}/rdp-file/')
        self.assertNotContains(page, 'SSH in the browser')

    def test_another_site_cannot_start_a_session(self):
        self.assertEqual(self.client.get(self.url, headers={'Sec-Fetch-Site': 'cross-site'}).status_code, 403)

    def test_only_an_address_of_the_device(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other')
        self.assertEqual(self.client.get(f'/devices/{other.pk}/connect/{self.address.pk}/ssh/').status_code, 404)

    def test_without_a_gateway_there_are_only_local_links(self):
        with patch.dict('os.environ', {'YOURINFRA_GUACAMOLE_KEY': ''}):
            self.assertEqual(self.client.get(self.url).status_code, 404)
            self.assertNotContains(self.client.get(f'/devices/{self.device.pk}/'), 'SSH in the browser')

    def test_the_mremoteng_list(self):
        response = self.client.get('/export/?format=mremoteng')
        [row] = csv.DictReader(io.StringIO(response.content.decode()), delimiter=';')
        self.assertEqual((row['Name'], row['Parent'], row['Hostname'], row['Protocol']),
                         ('Router  core', '', '192.0.2.1', 'SSH2'))

    def test_rdp_file_names_the_device_and_takes_only_a_plain_login(self):
        url = f'/devices/{self.device.pk}/connect/{self.address.pk}/rdp-file/'
        reply = self.client.get(url, {'user': 'LAB\\admin'})
        self.assertEqual(reply['Content-Disposition'], 'attachment; filename="LAB-01.rdp"')
        self.assertEqual(reply.content.decode().splitlines(),
                         ['full address:s:192.0.2.1', 'prompt for credentials:i:1', 'username:s:LAB\\admin'])
        injected = self.client.get(url, {'user': 'a\r\nalternate shell:s:cmd'})
        self.assertNotIn('shell', injected.content.decode())
        self.client.force_login(User.objects.create_user('nobody', password='long-enough-password'))
        self.assertEqual(self.client.get(url).status_code, 403)
