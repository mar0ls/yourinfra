from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import (ApiToken, AuditEntry, Change, Device, NetworkLink, NetworkPort, Subnet, Vlan)


class ApiWriteBase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='whatever-123')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='infra'))
        self.token = ApiToken.issue(self.user, name='ci')
        self.viewer = get_user_model().objects.create_user('viewer', password='whatever-123')
        self.viewer.user_permissions.set(Permission.objects.filter(
            content_type__app_label='infra', codename__startswith='view_'))
        self.viewer_token = ApiToken.issue(self.viewer, name='ci')
        self.device = Device.objects.create(asset_id='LAB-01', name='Server')
        self.other = Device.objects.create(asset_id='LAB-02', name='Switch')
        self.vlan = Vlan.objects.create(id=10, name='Lab')

    def get(self, path, token=None):
        return self.client.get(path, HTTP_AUTHORIZATION=f'Token {token or self.token}')

    def post(self, path, body, token=None):
        return self.client.post(path, data=body, content_type='application/json',
                                HTTP_AUTHORIZATION=f'Token {token or self.token}')

    def patch(self, path, body, token=None):
        return self.client.patch(path, data=body, content_type='application/json',
                                 HTTP_AUTHORIZATION=f'Token {token or self.token}')

    def delete(self, path, token=None):
        return self.client.delete(path, HTTP_AUTHORIZATION=f'Token {token or self.token}')

    def port(self, device=None, name='eno1'):
        return NetworkPort.objects.create(device=device or self.device, name=name)

    def link(self, a, b):
        return NetworkLink.objects.create(port_a=a, port_b=b)


class PortApi(ApiWriteBase):
    def test_creating_a_port_returns_201_with_a_revision_and_writes_the_history(self):
        response = self.post('/api/v1/devices/LAB-01/ports/', {'name': 'eno2', 'vlan': 10})
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body['name'], 'eno2')
        self.assertEqual(body['vlan'], 10)
        self.assertEqual(body['revision'], 1)
        port = NetworkPort.objects.get(pk=body['id'])
        self.assertEqual(port.revision, 1)
        change = Change.objects.get(device=self.device)
        self.assertIn('Network port added', change.after)
        self.assertEqual(change.actor, self.user)
        entry = AuditEntry.objects.get(kind='network port', action='created')
        self.assertEqual(entry.source, 'api')
        self.assertEqual(entry.actor_name, 'agent')

    def test_a_port_name_is_unique_ignoring_case(self):
        self.port(name='eno1')
        response = self.post('/api/v1/devices/LAB-01/ports/', {'name': 'ENO1'})
        self.assertEqual(response.status_code, 400)

    def test_a_port_needs_a_name_and_an_existing_vlan(self):
        self.assertEqual(self.post('/api/v1/devices/LAB-01/ports/', {}).status_code, 400)
        response = self.post('/api/v1/devices/LAB-01/ports/', {'name': 'eno2', 'vlan': 999})
        self.assertEqual(response.status_code, 400)

    def test_a_view_only_token_cannot_add_a_port(self):
        response = self.post('/api/v1/devices/LAB-01/ports/', {'name': 'eno2'}, token=self.viewer_token)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(NetworkPort.objects.filter(name='eno2').exists())

    def test_listing_ports_can_be_filtered_by_vlan(self):
        self.port(name='eno1')
        other = self.port(name='eno2')
        other.vlan = self.vlan
        other.save()
        body = self.get('/api/v1/devices/LAB-01/ports/?vlan=10').json()
        self.assertEqual(body['count'], 1)
        self.assertEqual(body['results'][0]['name'], 'eno2')

    def test_patching_a_port_needs_the_revision_and_refuses_a_stale_one(self):
        port = self.port()
        response = self.patch(f'/api/v1/ports/{port.pk}/', {'name': 'eno9'})
        self.assertEqual(response.status_code, 400)
        stale = port.revision
        port.name = 'changed elsewhere'
        port.save()
        response = self.patch(f'/api/v1/ports/{port.pk}/', {'revision': stale, 'name': 'my write'})
        self.assertEqual(response.status_code, 409)
        port.refresh_from_db()
        self.assertEqual(port.name, 'changed elsewhere')

    def test_patching_a_port_writes_the_history_and_bumps_the_revision(self):
        port = self.port()
        response = self.patch(f'/api/v1/ports/{port.pk}/', {'revision': port.revision, 'name': 'eno9'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['revision'], port.revision + 1)
        self.assertTrue(Change.objects.filter(device=self.device, after__icontains='changed').exists())

    def test_removing_a_port_writes_the_history_and_the_audit_log(self):
        port = self.port()
        response = self.delete(f'/api/v1/ports/{port.pk}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(NetworkPort.objects.filter(pk=port.pk).exists())
        self.assertTrue(Change.objects.filter(device=self.device, after__icontains='removed').exists())
        self.assertTrue(AuditEntry.objects.filter(kind='network port', action='removed').exists())

    def test_removing_a_connected_port_needs_permission_to_remove_the_cable(self):
        a, b = self.port(), self.port(self.other, 'Gi0/1')
        self.link(a, b)
        self.user.user_permissions.remove(Permission.objects.get(
            content_type__app_label='infra', codename='delete_networklink'))
        response = self.delete(f'/api/v1/ports/{a.pk}/')
        self.assertEqual(response.status_code, 403)
        self.assertTrue(NetworkPort.objects.filter(pk=a.pk).exists())
        self.assertTrue(NetworkLink.objects.exists())

    def test_removing_a_connected_port_takes_the_cable_with_it(self):
        a, b = self.port(), self.port(self.other, 'Gi0/1')
        self.link(a, b)
        response = self.delete(f'/api/v1/ports/{a.pk}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(NetworkLink.objects.exists())
        self.assertTrue(NetworkPort.objects.filter(pk=b.pk).exists())
        self.assertEqual(Change.objects.filter(device__in=[self.device, self.other]).count(), 2)

    def test_an_unknown_port_is_a_404(self):
        self.assertEqual(self.get('/api/v1/ports/999/').status_code, 404)


class LinkApi(ApiWriteBase):
    def test_creating_a_link_connects_the_ports_and_writes_both_histories(self):
        a, b = self.port(), self.port(self.other, 'Gi0/1')
        response = self.post('/api/v1/links/', {'port_a': a.pk, 'port_b': b.pk})
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body['port_a']['id'], a.pk)
        self.assertEqual(body['port_b']['asset_id'], 'LAB-02')
        self.assertEqual(Change.objects.filter(device__in=[self.device, self.other]).count(), 2)
        self.assertTrue(AuditEntry.objects.filter(kind='network link', action='created').exists())

    def test_a_link_needs_two_different_free_ports(self):
        a, b = self.port(), self.port(self.other, 'Gi0/1')
        self.assertEqual(self.post('/api/v1/links/', {'port_a': a.pk, 'port_b': a.pk}).status_code, 400)
        self.link(a, b)
        other = self.port(self.other, 'Gi0/2')
        self.assertEqual(self.post('/api/v1/links/', {'port_a': a.pk, 'port_b': other.pk}).status_code, 409)

    def test_creating_a_link_needs_the_link_permission(self):
        a, b = self.port(), self.port(self.other, 'Gi0/1')
        response = self.post('/api/v1/links/', {'port_a': a.pk, 'port_b': b.pk}, token=self.viewer_token)
        self.assertEqual(response.status_code, 403)

    def test_listing_and_removing_a_link(self):
        a, b = self.port(), self.port(self.other, 'Gi0/1')
        link = self.link(a, b)
        body = self.get('/api/v1/links/').json()
        self.assertEqual(body['count'], 1)
        response = self.delete(f'/api/v1/links/{link.pk}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(NetworkLink.objects.exists())
        self.assertEqual(Change.objects.filter(device__in=[self.device, self.other]).count(), 2)

    def test_removing_a_link_needs_the_link_permission(self):
        a, b = self.port(), self.port(self.other, 'Gi0/1')
        link = self.link(a, b)
        self.assertEqual(self.delete(f'/api/v1/links/{link.pk}/', token=self.viewer_token).status_code, 403)


class VlanApi(ApiWriteBase):
    def test_creating_a_vlan_returns_201_with_a_revision(self):
        response = self.post('/api/v1/vlans/', {'id': 20, 'name': 'Servers'})
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body['id'], 20)
        self.assertEqual(body['revision'], 1)
        self.assertTrue(Vlan.objects.filter(pk=20, name='Servers').exists())

    def test_a_duplicate_or_out_of_range_vlan_is_rejected(self):
        self.assertEqual(self.post('/api/v1/vlans/', {'id': 10}).status_code, 409)
        self.assertEqual(self.post('/api/v1/vlans/', {'id': 0}).status_code, 400)
        self.assertEqual(self.post('/api/v1/vlans/', {'id': 4095}).status_code, 400)

    def test_patching_a_vlan_needs_the_revision_and_keeps_the_number(self):
        response = self.patch('/api/v1/vlans/10/', {'revision': self.vlan.revision, 'name': 'Renamed'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['name'], 'Renamed')
        self.vlan.refresh_from_db()
        self.assertEqual(self.vlan.revision, 2)
        self.assertEqual(self.vlan.pk, 10)
        self.assertEqual(self.patch('/api/v1/vlans/10/', {'revision': 1, 'name': 'Stale'}).status_code, 409)
        self.assertEqual(self.patch('/api/v1/vlans/10/', {'revision': 2, 'id': 11}).status_code, 400)

    def test_a_vlan_in_use_cannot_be_removed(self):
        Subnet.objects.create(cidr='192.0.2.0/24', vlan=self.vlan)
        response = self.delete('/api/v1/vlans/10/')
        self.assertEqual(response.status_code, 409)
        self.assertTrue(Vlan.objects.filter(pk=10).exists())

    def test_an_unused_vlan_can_be_removed(self):
        self.assertEqual(self.delete('/api/v1/vlans/10/').status_code, 204)
        self.assertFalse(Vlan.objects.filter(pk=10).exists())

    def test_a_view_only_token_cannot_change_vlans(self):
        self.assertEqual(self.post('/api/v1/vlans/', {'id': 20}, token=self.viewer_token).status_code, 403)
        self.assertEqual(self.patch('/api/v1/vlans/10/',
                                    {'revision': self.vlan.revision, 'name': 'X'},
                                    token=self.viewer_token).status_code, 403)


class AssetIdRoutes(ApiWriteBase):
    def test_an_asset_id_ending_in_ports_is_rejected_on_create(self):
        response = self.post('/api/v1/devices/', {'asset_id': 'ODD/ports', 'name': 'Odd'})
        self.assertEqual(response.status_code, 400)

    def test_an_asset_id_with_a_slash_still_reaches_its_ports(self):
        device = Device.objects.create(asset_id='RACK/A/01', name='Nested')
        response = self.get('/api/v1/devices/RACK/A/01/ports/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 0)
        self.assertEqual(device.asset_id, 'RACK/A/01')
