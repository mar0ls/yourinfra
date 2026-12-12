from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from infra.dhcp import build_plan
from infra.dhcp_views import MAX_BYTES, MAX_ROWS, PREVIEW_TTL
from infra.models import Address, AuditEntry, Change, Device


class DhcpWeb(TestCase):
    def setUp(self):
        self.operator = get_user_model().objects.create_user('operator')
        self.operator.user_permissions.add(
            *Permission.objects.filter(content_type__app_label='infra',
                                       codename__in=['view_device', 'change_address']))
        self.client.force_login(self.operator)
        self.url = reverse('dhcp_sync')
        self.device = Device.objects.create(asset_id='LAB-01', name='Lab host')
        self.address = Address.objects.create(device=self.device, ip='192.0.2.10', mac='aa:bb:cc:dd:ee:01')
        self.lease = b'0 aa:bb:cc:dd:ee:01 192.0.2.20 lab-01 *\n'

    def preview(self, content=None, *, client=None):
        client = client or self.client
        return client.post(self.url, {'leases': SimpleUploadedFile('dnsmasq.leases', self.lease if content is None else content)})

    def test_preview_and_approval_update_only_confirmed_mac_match(self):
        other = Device.objects.create(asset_id='LAB-02', name='Other host')
        Address.objects.create(device=other, ip='192.0.2.25', mac='aa:bb:cc:dd:ee:02')
        holder = Device.objects.create(asset_id='LAB-03', name='Existing IP holder')
        Address.objects.create(device=holder, ip='192.0.2.26')
        response = self.preview(self.lease + b'0 aa:bb:cc:dd:ee:02 192.0.2.26 LAB-02 *\n'
                                b'0 aa:bb:cc:dd:ee:03 192.0.2.30 LAB-01 *\n')
        self.assertContains(response, '192.0.2.10')
        self.assertContains(response, '192.0.2.20')
        self.assertContains(response, 'matched by MAC')
        self.assertContains(response, 'Conflict · skipped')
        self.assertContains(response, 'Unknown MAC · skipped')
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.10')
        self.assertFalse(Change.objects.exists())

        payload = {'approval': response.context['approval']}
        self.assertRedirects(self.client.post(self.url, payload), self.url)
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.20')
        self.assertEqual(other.addresses.get().ip, '192.0.2.25')
        self.assertEqual(Change.objects.get().actor, self.operator)
        self.assertTrue(AuditEntry.objects.filter(source='web', actor=self.operator, kind='address').exists())
        self.assertEqual(self.client.post(self.url, payload).status_code, 400)
        self.assertEqual(Change.objects.count(), 1)

    def test_approval_is_rejected_if_destination_becomes_occupied(self):
        approval = self.preview().context['approval']
        other = Device.objects.create(asset_id='LAB-02', name='Other host')
        Address.objects.create(device=other, ip='192.0.2.20')
        response = self.client.post(self.url, {'approval': approval})
        self.assertContains(response, 'inventory changed', status_code=409)
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.10')

    def test_approval_requires_session_and_current_permission(self):
        approval = self.preview().context['approval']
        other_session = Client()
        other_session.force_login(self.operator)
        self.assertEqual(other_session.post(self.url, {'approval': approval}).status_code, 400)
        self.operator.user_permissions.remove(Permission.objects.get(content_type__app_label='infra',
                                                                     codename='change_address'))
        self.assertEqual(self.client.post(self.url, {'approval': approval}).status_code, 403)
        self.assertEqual(self.device.addresses.get().ip, '192.0.2.10')

    def test_invalid_upload_and_ambiguous_mac(self):
        self.assertContains(self.preview(b'0 invalid 192.0.2.20'), 'invalid MAC', status_code=400)
        other = Device.objects.create(asset_id='LAB-02', name='Other host')
        Address.objects.create(device=other, ip='192.0.2.25', mac=self.address.mac)
        response = self.preview()
        self.assertContains(response, 'MAC is recorded on multiple address records')
        self.assertNotContains(response, 'name="approval"')

    def test_conflicts_appear_first_with_links_to_every_ip_holder(self):
        for index in (2, 3):
            holder = Device.objects.create(asset_id=f'LAB-0{index}', name=f'Existing holder {index}')
            Address.objects.create(device=holder, ip='192.0.2.30')
        preview = self.preview(self.lease + b'0 aa:bb:cc:dd:ee:09 192.0.2.30 * *\n')
        conflict, update = preview.context['rows']
        self.assertEqual((conflict['status'], update['status']), ('conflict', 'update'))
        for device in Device.objects.exclude(pk=self.device.pk):
            self.assertContains(preview, f'href="{reverse("device", args=[device.pk])}"')
        self.assertEqual(self.client.post(self.url, {'approval': preview.context['approval']}).status_code, 302)

    def test_expired_preview_cannot_write(self):
        with patch('django.core.signing.time.time', return_value=1000):
            approval = self.preview().context['approval']
        with patch('django.core.signing.time.time', return_value=1000 + PREVIEW_TTL + 1):
            response = self.client.post(self.url, {'approval': approval})
        self.assertContains(response, 'expired', status_code=400)
        self.address.refresh_from_db()
        self.assertEqual(self.address.ip, '192.0.2.10')

    def test_csrf_is_required_to_preview_and_approve(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.operator)
        client.get(self.url)
        csrf_token = client.cookies['csrftoken'].value
        file = SimpleUploadedFile('dnsmasq.leases', self.lease)
        self.assertEqual(client.post(self.url, {'leases': file}).status_code, 403)

        file.seek(0)
        response = client.post(self.url, {'leases': file}, HTTP_X_CSRFTOKEN=csrf_token)
        approval = response.context['approval']
        self.assertEqual(client.post(self.url, {'approval': approval}).status_code, 403)
        self.address.refresh_from_db()
        self.assertEqual(self.address.ip, '192.0.2.10')

    def test_rejects_empty_non_utf8_and_large_files(self):
        for content, feedback in (
            (b'', 'contains no leases'),
            (bytes([255]), 'must be UTF-8'),
            (b' ' * (MAX_BYTES + 1), '256 KiB or smaller'),
            (self.lease * (MAX_ROWS + 1), f'more than {MAX_ROWS} leases'),
        ):
            with self.subTest(feedback=feedback):
                self.assertContains(self.preview(content), feedback, status_code=400)
        self.assertFalse(Change.objects.exists())

    def test_failed_second_write_rolls_back_first_address_timeline_and_audit(self):
        second = Address.objects.create(device=self.device, ip='192.0.2.11', mac='aa:bb:cc:dd:ee:02')
        response = self.preview(self.lease + b'0 aa:bb:cc:dd:ee:02 192.0.2.21 LAB-01 *\n')
        approval = response.context['approval']
        save_address = Address.save

        def fail_second(address, *args, **kwargs):
            if address.pk == second.pk:
                raise IntegrityError('Simulated failure on the second address')
            return save_address(address, *args, **kwargs)

        with patch.object(Address, 'save', fail_second):
            response = self.client.post(self.url, {'approval': approval})
        self.assertContains(response, 'No addresses were changed', status_code=409)
        self.address.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((self.address.ip, second.ip), ('192.0.2.10', '192.0.2.11'))
        self.assertFalse(Change.objects.exists())
        self.assertFalse(AuditEntry.objects.filter(source='web', actor=self.operator, kind='address').exists())

    def test_destination_recorded_on_the_same_device_is_a_conflict(self):
        Address.objects.create(device=self.device, ip='192.0.2.20', mac='aa:bb:cc:dd:ee:02')
        response = self.preview()
        self.assertContains(response, 'Conflict · skipped')
        self.assertNotContains(response, 'name="approval"')

    def test_expired_lease_is_skipped(self):
        with patch('infra.dhcp.time', return_value=200):
            response = self.preview(self.lease.replace(b'0 ', b'199 ', 1))
        self.assertContains(response, 'Expired · skipped')
        self.assertNotContains(response, 'name="approval"')

    def test_lease_expiring_after_preview_blocks_apply(self):
        with patch('infra.dhcp.time', return_value=199):
            preview = self.preview(self.lease.replace(b'0 ', b'200 ', 1))
        with patch('infra.dhcp.time', return_value=200):
            response = self.client.post(self.url, {'approval': preview.context['approval']})
        self.assertContains(response, 'No addresses were changed', status_code=409)
        self.address.refresh_from_db()
        self.assertEqual(self.address.ip, '192.0.2.10')


@skipUnless(connection.vendor == 'postgresql', 'Requires independent PostgreSQL transactions')
class ConcurrentDhcpWeb(TransactionTestCase):
    def test_only_one_approval_can_claim_an_unrecorded_ip(self):
        requests = []
        destination = '192.0.2.20'
        url = reverse('dhcp_sync')
        for index in (1, 2):
            device = Device.objects.create(asset_id=f'LAB-0{index}', name=f'Lab host {index}')
            mac = f'aa:bb:cc:dd:ee:0{index}'
            Address.objects.create(device=device, ip=f'192.0.2.{index}', mac=mac)
            user = get_user_model().objects.create_superuser(f'operator-{index}', password=None)
            client = Client()
            client.force_login(user)
            lease_file = SimpleUploadedFile('dnsmasq.leases', f'0 {mac} {destination} * *'.encode())
            preview = client.post(url, {'leases': lease_file})
            requests.append((client, preview.context['approval']))

        ready = Barrier(2, timeout=10)

        def plan_concurrently(leases, *, lock):
            ready.wait()
            return build_plan(leases, lock=lock)

        def approve(request):
            client, approval = request
            try:
                return client.post(url, {'approval': approval}).status_code
            finally:
                connections.close_all()

        with patch('infra.dhcp_views.build_plan', plan_concurrently), ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(approve, requests))
        self.assertCountEqual(outcomes, [302, 409])
        self.assertEqual(Address.objects.filter(ip=destination).count(), 1)
        self.assertEqual(Change.objects.count(), 1)
