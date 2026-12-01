from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from infra.models import Device


class InventoryImport(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('importer')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='infra'))
        self.client.force_login(self.user)
        self.device = Device.objects.create(asset_id='LAB-01', name='Dell R440', service_tag='TAG123', vendor='Dell')

    def preview(self, source):
        return self.client.post('/import/', {'csv': BytesIO(source.encode())})

    def approve(self, preview):
        return self.client.post('/import/', {'approval': preview.context['approval']})

    def test_tag_matches_existing_device_and_fills_only_missing_fields(self):
        preview = self.preview('asset_id,name,service_tag,serial,vendor,ip\nOLD-01,Old label,tag123,SN00042,Other,192.0.2.87\n')
        self.assertContains(preview, 'Update')
        self.assertContains(preview, 'LAB-01')
        self.assertContains(preview, 'SN00042')
        url = f'/devices/{self.device.pk}/'
        self.assertNotContains(self.client.get(url), 'SN00042')
        self.assertEqual(self.approve(preview).status_code, 302)
        self.assertEqual(self.approve(preview).status_code, 302)
        detail = self.client.get(url)
        self.assertContains(detail, 'SN00042')
        self.assertContains(detail, '192.0.2.87')
        self.assertNotContains(detail, 'Other')
        self.assertNotContains(self.client.get('/devices/', {'q': 'OLD-01'}), 'Old label')

    def test_conflicting_identifiers_stop_whole_import(self):
        Device.objects.create(asset_id='LAB-02', name='Other', serial='SN00042')
        response = self.preview('asset_id,name,service_tag,serial\nLAB-03,New device,,\nLAB-01,Dell,tag123,SN00042\n')
        self.assertContains(response, 'The identifiers point to different devices', status_code=400)
        self.assertNotContains(self.client.get('/devices/', {'q': 'LAB-03'}), 'New device')

    def test_duplicate_target_in_batch_is_rejected(self):
        response = self.preview('asset_id,name,service_tag,serial\nLAB-01,Dell,,SN00042\nOLD-01,Dell,tag123,SN00043\n')
        self.assertContains(response, 'more than one row', status_code=400)

    def test_stale_preview_does_not_apply_any_row(self):
        preview = self.preview('asset_id,name,serial\nLAB-03,New device,\nLAB-01,Dell,SN00042\n')
        self.device.notes = 'Change made after the preview'
        self.device.save()
        self.assertContains(self.approve(preview), 'Conflict while saving', status_code=409)
        self.assertNotContains(self.client.get(f'/devices/{self.device.pk}/'), 'SN00042')
        self.assertNotContains(self.client.get('/devices/', {'q': 'LAB-03'}), 'New device')

    def test_change_permission_is_rechecked_on_confirmation(self):
        preview = self.preview('asset_id,name,serial\nLAB-01,Dell,SN00042\n')
        self.user.user_permissions.remove(Permission.objects.get(content_type__app_label='infra', codename='change_device'))
        self.assertEqual(self.approve(preview).status_code, 403)
        self.assertNotContains(self.client.get(f'/devices/{self.device.pk}/'), 'SN00042')

    def test_filling_a_field_from_import_logs_a_change_entry(self):
        preview = self.preview('asset_id,name,service_tag,serial,model\nOLD-01,Old label,tag123,SN00042,PowerEdge R440\n')
        self.assertEqual(self.approve(preview).status_code, 302)
        self.device.refresh_from_db()
        changes = list(self.device.changes.all())
        self.assertEqual(len(changes), 1)
        self.assertIn('serial', changes[0].before)
        self.assertIn('SN00042', changes[0].after)
        self.assertIn('model', changes[0].after)
        self.assertEqual(changes[0].actor, self.user)
        detail = self.client.get(f'/devices/{self.device.pk}/')
        self.assertContains(detail, 'serial')
        self.assertContains(detail, 'SN00042')

    def test_creating_a_new_device_from_import_does_not_log_a_change(self):
        preview = self.preview('asset_id,name,serial\nLAB-09,New host,SN00099\n')
        self.assertEqual(self.approve(preview).status_code, 302)
        new_device = Device.objects.get(asset_id='LAB-09')
        self.assertEqual(new_device.changes.count(), 0)
        self.assertEqual(self.device.changes.count(), 0)

    def test_matching_without_any_fillable_field_does_not_log_a_change(self):
        preview = self.preview('asset_id,name,service_tag\nOLD-01,Old label,tag123\n')
        self.assertEqual(self.approve(preview).status_code, 302)
        self.assertEqual(self.device.changes.count(), 0)
