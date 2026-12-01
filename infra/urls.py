from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import path
from django.views.generic import RedirectView

from . import api_views, device_parts_views as parts, inventory_views, network_views as networks, views
from .auth_views import PasswordChange, ThrottledLoginView
from .health import healthz

urlpatterns = [
    path('healthz/', healthz, name='healthz'),
    # Django admin ships its own sign-in view, which would bypass the throttle on /login/.
    path('admin/login/', RedirectView.as_view(pattern_name='login', query_string=True)),
    path('admin/', admin.site.urls),
    path('login/', ThrottledLoginView.as_view(), name='login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('password/', PasswordChange.as_view(), name='password_change'),
    path('', views.dashboard, name='dashboard'),
    path('availability/', views.availability, name='availability'),
    path('search/', inventory_views.search, name='search'),
    path('devices/', inventory_views.device_list, name='device_list'),
    path('devices/add/', inventory_views.device_create, name='device_add'),
    path('devices/<int:pk>/edit/', inventory_views.device_edit, name='device_edit'),
    path('devices/<int:pk>/', views.device_detail, name='device'),
    path('devices/<int:pk>/card/', views.device_card, name='device_card'),
    path('devices/<int:pk>/timeline/', views.device_timeline, name='device_timeline'),
    path('devices/<int:pk>/connections/', views.device_connections, name='device_connections'),
    path('devices/<int:pk>/ports/add/', parts.port_create, name='port_add'),
    path('devices/<int:pk>/ports/<int:port_pk>/', parts.port_edit, name='port_edit'),
    path('devices/<int:pk>/ports/<int:port_pk>/delete/', parts.port_delete, name='port_delete'),
    path('devices/<int:pk>/services/add/', parts.service_create, name='service_add'),
    path('devices/<int:pk>/services/<int:service_pk>/', parts.service_edit, name='service_edit'),
    path('devices/<int:pk>/services/<int:service_pk>/delete/', parts.service_delete, name='service_delete'),
    path('ipam/', views.subnets, name='subnets'),
    path('ipam/networks/add/', networks.subnet_create, name='subnet_add'),
    path('ipam/networks/<int:pk>/edit/', networks.subnet_edit, name='subnet_edit'),
    path('ipam/networks/<int:pk>/delete/', networks.subnet_delete, name='subnet_delete'),
    path('ipam/vlans/add/', networks.vlan_create, name='vlan_add'),
    path('ipam/vlans/<int:pk>/edit/', networks.vlan_edit, name='vlan_edit'),
    path('ipam/vlans/<int:pk>/delete/', networks.vlan_delete, name='vlan_delete'),
    path('racks/', inventory_views.rack_list, name='rack_list'),
    path('racks/add/', inventory_views.rack_create, name='rack_add'),
    path('racks/<int:pk>/', views.rack_detail, name='rack'),
    path('racks/<int:pk>/edit/', inventory_views.rack_edit, name='rack_edit'),
    path('assistant/', views.assistant, name='assistant'),
    path('assistant/apply/', views.apply_move, name='apply_move'),
    path('import/', views.import_csv, name='import_csv'),
    path('import/template.csv', views.import_template, name='import_template'),
    path('api/v1/', api_views.api_index, name='api_index'),
    path('api/v1/token/', api_views.whoami, name='api_whoami'),
    path('api/v1/devices/', api_views.device_list, name='api_devices'),
    path('api/v1/devices/<path:asset_id>/addresses/', api_views.device_address_create, name='api_device_addresses'),
    path('api/v1/devices/<path:asset_id>/', api_views.device_detail, name='api_device'),
    path('api/v1/racks/', api_views.rack_list, name='api_racks'),
    path('api/v1/racks/<int:pk>/', api_views.rack_detail, name='api_rack'),
    path('api/v1/services/', api_views.service_list, name='api_services'),
    path('api/v1/services/<int:pk>/', api_views.service_detail, name='api_service'),
    path('api/v1/subnets/', api_views.subnet_list, name='api_subnets'),
    path('api/v1/subnets/<int:pk>/', api_views.subnet_detail, name='api_subnet'),
]
