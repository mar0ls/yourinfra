from django import forms
from django.contrib import admin

from .models import (Address, ApiToken, AuditEntry, Device, NetworkLink, NetworkPort, Rack, Service, Subnet,
                     Vlan)

admin.site.site_header = 'YourInfra — administration'
admin.site.site_title = 'YourInfra'
admin.site.index_title = 'Administration'
# base_site.html provides one sidebar for every administration page.
admin.site.enable_nav_sidebar = False


class DeviceAdminForm(forms.ModelForm):
    class Meta:
        labels = {'model': 'Model', 'serial': 'Serial number', 'service_tag': 'Service Tag', 'start_u': 'Lowest U',
                  'height_u': 'Height (U)', 'face': 'Rack face', 'notes': 'Notes', 'rack': 'Rack'}


class AddressInlineForm(forms.ModelForm):
    class Meta:
        labels = {'ip': 'IP address', 'role': 'Role'}


class AddressInline(admin.TabularInline):
    model = Address
    form = AddressInlineForm
    extra = 0


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    form = DeviceAdminForm
    list_display = ('name', 'asset_id', 'serial', 'service_tag', 'rack', 'start_u')
    search_fields = ('asset_id', 'name', 'serial', 'service_tag', 'addresses__ip')
    inlines = [AddressInline]


@admin.register(Rack)
class RackAdmin(admin.ModelAdmin):
    list_display = ('name', 'location', 'units')

    def get_readonly_fields(self, request, obj=None):
        return ('units',) if obj and obj.device_set.exists() else ()


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ('name', 'device', 'uptime_id', 'state', 'last_seen')
    readonly_fields = ('phase', 'last_seen', 'latency_ms')
    autocomplete_fields = ('device',)

    def get_readonly_fields(self, request, obj=None):
        return (*self.readonly_fields, 'uptime_id') if obj else self.readonly_fields


@admin.register(NetworkPort)
class NetworkPortAdmin(admin.ModelAdmin):
    list_display = ('name', 'device', 'vlan')
    list_select_related = ('device', 'vlan')
    search_fields = ('name', 'device__asset_id', 'device__name')
    autocomplete_fields = ('device', 'vlan')

    def get_readonly_fields(self, request, obj=None):
        return ('device',) if obj else ()


@admin.register(NetworkLink)
class NetworkLinkAdmin(admin.ModelAdmin):
    list_display = ('port_a', 'port_b')
    list_select_related = ('port_a__device', 'port_b__device')
    autocomplete_fields = ('port_a', 'port_b')

    def get_readonly_fields(self, request, obj=None):
        return ('port_a', 'port_b') if obj else ()


@admin.register(Vlan)
class VlanAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')
    search_fields = ('name',)

    def get_readonly_fields(self, request, obj=None):
        return ('id',) if obj else ()


@admin.register(Subnet)
class SubnetAdmin(admin.ModelAdmin):
    list_display = ('cidr', 'name', 'vlan')
    list_select_related = ('vlan',)
    search_fields = ('cidr', 'name')
    autocomplete_fields = ('vlan',)


@admin.register(ApiToken)
class ApiTokenAdmin(admin.ModelAdmin):
    # The raw token value is never stored, so there is nothing to show or
    # edit here beyond metadata; issue new tokens with `create_api_token`.
    list_display = ('name', 'user', 'created', 'last_used', 'expires')
    list_select_related = ('user',)
    readonly_fields = ('user', 'name', 'key_hash', 'created', 'last_used')
    search_fields = ('name', 'user__username')

    def has_add_permission(self, request):
        return False


@admin.register(AuditEntry)
class AuditEntryAdmin(admin.ModelAdmin):
    list_display = ('timestamp', 'actor_name', 'source', 'action', 'kind', 'label')
    list_filter = ('source', 'action', 'kind')
    search_fields = ('label', 'actor_name')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
