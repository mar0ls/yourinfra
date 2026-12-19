import re
from ipaddress import ip_address, ip_network

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from .ipam import reservation_ranges
from .rules import health_state, intersects


class Rack(models.Model):
    name = models.CharField(max_length=80)
    location = models.CharField(max_length=160)
    units = models.PositiveSmallIntegerField(default=42)

    class Meta:
        ordering = ['location', 'name']
        verbose_name = 'rack'
        verbose_name_plural = 'racks'
        constraints = [models.UniqueConstraint(fields=['name', 'location'], name='unique_rack_location'),
                       models.CheckConstraint(condition=models.Q(units__gte=1), name='rack_positive_units')]

    def __str__(self):
        return f'{self.location} / {self.name}'


class Device(models.Model):
    asset_id = models.CharField('Asset ID', max_length=80, unique=True)
    name = models.CharField('Name', max_length=120)
    vendor = models.CharField('Vendor', max_length=80, blank=True)
    model = models.CharField(max_length=80, blank=True)
    serial = models.CharField(max_length=100, blank=True)
    service_tag = models.CharField(max_length=80, blank=True)
    location = models.CharField('Location outside a rack', max_length=160, blank=True)
    rack = models.ForeignKey(Rack, blank=True, null=True, on_delete=models.PROTECT)
    start_u = models.PositiveSmallIntegerField(blank=True, null=True)
    height_u = models.PositiveSmallIntegerField(default=1)
    face = models.CharField(max_length=5, choices=[('front', 'Front'), ('rear', 'Rear'), ('both', 'Both')], default='both')
    notes = models.TextField(blank=True)
    management_url = models.URLField('Management address (iDRAC/iLO/IPMI)', max_length=200, blank=True)
    warranty_until = models.DateField('Warranty until', null=True, blank=True)
    revision = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        ordering = ['name', 'pk']
        verbose_name = 'device'
        verbose_name_plural = 'devices'
        permissions = [('connect_device', 'Can open a remote session to a device')]

    def __str__(self):
        return f'{self.name} [{self.asset_id}]'

    @property
    def position(self):
        if not self.rack_id:
            return self.location or 'Not specified'
        face = '' if self.face == 'both' else f' · {self.get_face_display()}'
        return f'{self.rack} · U{self.start_u} · {self.height_u}U{face}'

    @property
    def warranty_expired(self):
        return bool(self.warranty_until and self.warranty_until < timezone.now().date())

    def clean(self):
        for field in ('asset_id', 'name'):
            value = getattr(self, field)
            setattr(self, field, value.strip())
            if value and not value.strip():  # an empty value has already been refused by the field
                raise ValidationError({field: 'This field cannot be blank.'})
        # full_clean() runs clean() even after clean_fields() refused a value such as "2.5".
        if not all(isinstance(value, int) or value is None for value in (self.height_u, self.start_u)):
            return
        if self.height_u is None or self.height_u < 1:
            raise ValidationError({'height_u': 'Height must be at least 1U.'})
        if not self.rack_id:
            if self.start_u is not None:
                raise ValidationError({'start_u': 'Select a rack or clear the U number.'})
            return
        if self.start_u is None or self.start_u < 1 or self.start_u + self.height_u - 1 > self.rack.units:
            raise ValidationError({'start_u': 'The position is outside the rack.'})
        peers = Device.objects.filter(rack_id=self.rack_id).exclude(pk=self.pk)
        for peer in peers:
            if intersects(self.start_u, self.height_u, self.face, peer.start_u, peer.height_u, peer.face):
                raise ValidationError({'start_u': f'Collides with {peer}.'})

    def validate_unique(self, exclude=None):
        super().validate_unique(exclude)
        if exclude and 'asset_id' in exclude:
            return
        # Records made before this check may differ only in case; they stay editable.
        unchanged = self.pk and Device.objects.filter(pk=self.pk, asset_id=self.asset_id).exists()
        if not unchanged and Device.objects.filter(asset_id__iexact=self.asset_id).exclude(pk=self.pk).exists():
            raise ValidationError({'asset_id': 'Another device has this asset ID (letter case is ignored).'})

    def save(self, *args, **kwargs):
        with transaction.atomic():
            current = Device.objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
            if current and current.revision != self.revision:
                raise ValidationError('The device has changed since it was last read.')
            if self.rack_id:
                self.rack = Rack.objects.select_for_update().get(pk=self.rack_id)
            self.full_clean()
            self.revision += 1
            super().save(*args, **kwargs)


class Address(models.Model):
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='addresses')
    ip = models.GenericIPAddressField(null=True, blank=True)
    role = models.CharField(max_length=40, default='management')
    mac = models.CharField('MAC address', max_length=17, blank=True)

    class Meta:
        verbose_name = 'address'
        verbose_name_plural = 'addresses'
        constraints = [models.UniqueConstraint(fields=['device', 'ip'], name='unique_device_address')]
        # Searches, duplicate checks, DHCP sync and scans look addresses up by value.
        indexes = [models.Index(fields=['ip'], name='address_ip'), models.Index(fields=['mac'], name='address_mac')]

    def clean(self):
        if not self.ip and not self.mac:
            raise ValidationError('Provide at least an IP address or a MAC address.')
        if self.mac:
            # Labels print aa:bb:.., aa-bb-.., aabb.ccdd.eeff or the bare digits.
            digits = re.sub(r'[\s:.-]', '', self.mac.lower())
            if not re.fullmatch(r'[0-9a-f]{12}', digits):
                raise ValidationError({'mac': 'A MAC address has 12 hex digits, e.g. aa:bb:cc:dd:ee:ff.'})
            self.mac = ':'.join(digits[index:index + 2] for index in range(0, 12, 2))

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.ip or self.mac or f'Address #{self.pk}'


class NetworkPort(models.Model):
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='network_ports', verbose_name='Device')
    name = models.CharField('Port name', max_length=80)
    vlan = models.ForeignKey('Vlan', null=True, blank=True, on_delete=models.PROTECT,
                             related_name='ports', verbose_name='Access VLAN')
    revision = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        ordering = ['name', 'pk']
        constraints = [models.UniqueConstraint(fields=['device', 'name'], name='unique_network_port')]
        verbose_name = 'network port'
        verbose_name_plural = 'network ports'

    def __str__(self):
        return f'{self.device} / {self.name}'

    def save(self, *args, **kwargs):
        with transaction.atomic():
            current = NetworkPort.objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
            if current and current.revision != self.revision:
                raise ValidationError('The network port has changed since it was last read.')
            self.revision += 1
            super().save(*args, **kwargs)


class NetworkLink(models.Model):
    port_a = models.OneToOneField(NetworkPort, related_name='link_a', on_delete=models.PROTECT, verbose_name='Port A')
    port_b = models.OneToOneField(NetworkPort, related_name='link_b', on_delete=models.PROTECT, verbose_name='Port B')

    class Meta:
        constraints = [models.CheckConstraint(condition=~models.Q(port_a=models.F('port_b')), name='different_network_link_ports')]
        verbose_name = 'network link'
        verbose_name_plural = 'network links'

    def __str__(self):
        return f'{self.port_a} ↔ {self.port_b}'

    def clean(self):
        if not self.port_a_id or not self.port_b_id:
            return
        if self.port_a_id == self.port_b_id:
            raise ValidationError('Select two different ports.')
        ends = (self.port_a_id, self.port_b_id)
        occupied = NetworkLink.objects.exclude(pk=self.pk).filter(
            models.Q(port_a_id__in=ends) | models.Q(port_b_id__in=ends),
        )
        if occupied.exists():
            raise ValidationError('The port already has a recorded link.')

    def save(self, *args, **kwargs):
        with transaction.atomic():
            # Serialize link writers that share a port, even when it is on opposite sides.
            list(NetworkPort.objects.select_for_update().filter(pk__in=(self.port_a_id, self.port_b_id)).order_by('pk'))
            self.full_clean()
            super().save(*args, **kwargs)


class Vlan(models.Model):
    id = models.PositiveSmallIntegerField('VLAN number', primary_key=True)
    name = models.CharField('Name', max_length=80, blank=True)
    revision = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        ordering = ['id']
        verbose_name = 'VLAN'
        verbose_name_plural = 'VLANs'

    def clean(self):
        if self.id is not None and not 1 <= self.id <= 4094:
            raise ValidationError({'id': 'The VLAN number must be between 1 and 4094.'})

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if not self._state.adding:
                current = Vlan.objects.select_for_update().filter(pk=self.pk).first()
                if current and current.revision != self.revision:
                    raise ValidationError('The VLAN has changed since it was last read.')
            self.full_clean()
            self.revision += 1
            super().save(*args, **kwargs)

    def __str__(self):
        return f'VLAN {self.id} ({self.name})' if self.name else f'VLAN {self.id}'


class Subnet(models.Model):
    cidr = models.CharField('Network (CIDR)', max_length=43, unique=True)
    vlan = models.ForeignKey(Vlan, null=True, blank=True, on_delete=models.PROTECT, related_name='subnets')
    name = models.CharField('Name', max_length=80, blank=True)
    reservations = models.TextField('Reserved addresses and ranges', max_length=4000, blank=True, default='')
    scan_policy = models.CharField('Network scan', max_length=8, default='services',
                                   choices=[('services', 'Hosts, open ports and services'),
                                            ('ports', 'Hosts and open ports'), ('off', 'Do not scan')])
    scan_exclude = models.TextField('Addresses left out of the scan', max_length=4000, blank=True, default='')
    scan_gently = models.BooleanField('Scan slowly', default=False)

    class Meta:
        ordering = ['cidr']
        verbose_name = 'IP network'
        verbose_name_plural = 'IP networks'

    def clean(self):
        if not self.cidr:
            return  # the field has already been refused
        try:
            network = ip_network(self.cidr, strict=True)
        except ValueError as exc:
            raise ValidationError({'cidr': f'Invalid CIDR network: {exc}'}) from exc
        self.cidr = str(network)
        try:
            reservation_ranges(network, self.reservations)
        except ValueError as exc:
            raise ValidationError({'reservations': str(exc)}) from exc
        try:
            reservation_ranges(network, self.scan_exclude)
        except ValueError as exc:
            raise ValidationError({'scan_exclude': str(exc)}) from exc

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.cidr} (VLAN {self.vlan_id})' if self.vlan_id else self.cidr

    @property
    def network(self):
        return ip_network(self.cidr)

    def occupies(self, ip):
        return ip_address(ip) in self.network


class Service(models.Model):
    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name='services')
    name = models.CharField(max_length=100)
    uptime_id = models.PositiveBigIntegerField(unique=True, verbose_name='uptime-mini monitor ID')
    interval = models.PositiveIntegerField(default=30, verbose_name='Check interval (s)')
    phase = models.CharField(max_length=16, default='unknown', editable=False)
    last_seen = models.DateTimeField(null=True, editable=False)
    latency_ms = models.FloatField(null=True, editable=False)

    class Meta:
        verbose_name = 'service'
        verbose_name_plural = 'services'

    @property
    def state(self):
        if self.phase in ('paused', 'missing'):
            return self.phase
        freshness = health_state(self.phase != 'down', self.last_seen, timezone.now(), max(self.interval, 1))
        return self.phase if freshness in ('up', 'down') else freshness

    def __str__(self):
        return self.name


class Observation(models.Model):
    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name='observations')
    timestamp = models.DateTimeField()
    up = models.BooleanField()
    latency_ms = models.FloatField()

    class Meta:
        ordering = ['-timestamp']
        constraints = [models.UniqueConstraint(fields=['service', 'timestamp'], name='unique_service_sample')]
        indexes = [models.Index(fields=['timestamp'], name='observation_time')]  # the 30-day cleanup


class MonitorSync(models.Model):
    timestamp = models.DateTimeField(auto_now=True)
    ok = models.BooleanField()


class Change(models.Model):
    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name='changes')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    # Kept beside the reference, so that removing an account does not turn its edits into automatic ones.
    actor_name = models.CharField(max_length=150, blank=True, editable=False)
    timestamp = models.DateTimeField(auto_now_add=True)
    before = models.CharField(max_length=350)
    after = models.CharField(max_length=350)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f'{self.after} ({self.who})'[:120]

    @property
    def who(self):
        if self.actor:
            return self.actor.get_username()
        return f'{self.actor_name} (removed account)' if self.actor_name else 'automatic'

    def save(self, *args, **kwargs):
        if self.actor and not self.actor_name:
            self.actor_name = self.actor.get_username()
        # Summaries are assembled from several fields and can outgrow the column.
        # SQLite would store them anyway; PostgreSQL would reject the insert.
        for name in ('before', 'after'):
            value, limit = getattr(self, name), self._meta.get_field(name).max_length
            if len(value) > limit:
                setattr(self, name, value[:limit - 1] + '…')
        super().save(*args, **kwargs)


class ApiToken(models.Model):
    """Bearer token for /api/v1/. It carries the permissions of its user."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='api_tokens')
    name = models.CharField('Name', max_length=80)
    key_hash = models.CharField(max_length=64, unique=True, editable=False)
    created = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField('Last used', null=True, blank=True, editable=False)
    expires = models.DateTimeField('Expires', null=True, blank=True)

    class Meta:
        ordering = ['-created']
        verbose_name = 'API token'
        verbose_name_plural = 'API tokens'

    def __str__(self):
        return f'{self.name} ({self.user})'

    @staticmethod
    def issue(user, name, expires=None):
        """Create a token and return its raw value, which is not stored (only the SHA-256 hash is)."""
        import hashlib
        import secrets
        raw = f'yik_{secrets.token_urlsafe(32)}'
        ApiToken.objects.create(user=user, name=name, expires=expires, key_hash=hashlib.sha256(raw.encode()).hexdigest())
        return raw


class AuditEntry(models.Model):
    """One write to the inventory, or a session, scan or export. Kept when the record or the account is removed."""
    timestamp = models.DateTimeField('Time', auto_now_add=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name='+')
    actor_name = models.CharField('Account', max_length=150, blank=True)
    source = models.CharField(max_length=10, choices=[('web', 'Web'), ('api', 'API'), ('command', 'Command')])
    action = models.CharField(max_length=10, choices=[('created', 'Created'), ('changed', 'Changed'),
                                                     ('removed', 'Removed'), ('opened', 'Session opened'),
                                                     ('scanned', 'Scanned'), ('exported', 'Exported')])
    kind = models.CharField('Record type', max_length=40)
    object_id = models.CharField('Record ID', max_length=40)
    label = models.CharField('Record', max_length=200)

    class Meta:
        ordering = ['-timestamp', '-pk']
        verbose_name = 'audit log entry'
        verbose_name_plural = 'audit log'
        indexes = [models.Index(fields=['timestamp', 'id'], name='audit_time'),
                   models.Index(fields=['kind', 'object_id'], name='audit_record')]

    def __str__(self):
        return f'{self.get_action_display()} {self.kind}: {self.label}'


class TwoFactor(models.Model):
    """The authenticator secret of an account. It is in force once `confirmed` is set."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='two_factor')
    secret = models.TextField(editable=False)  # encrypted, see infra.crypto
    confirmed = models.DateTimeField(null=True, blank=True)
    last_step = models.BigIntegerField(default=0)  # time step of the last code used

    class Meta:
        verbose_name = 'two-factor sign-in'
        verbose_name_plural = 'two-factor sign-ins'

    def __str__(self):
        return str(self.user)


class RecoveryCode(models.Model):
    two_factor = models.ForeignKey(TwoFactor, on_delete=models.CASCADE, related_name='recovery_codes')
    code_hash = models.CharField(max_length=64)


class AssistantSettings(models.Model):
    """The model connection saved in the application. The one row overrides the environment."""
    provider = models.CharField('Provider', max_length=10, default='off',
                                choices=[('off', 'No model'), ('ollama', 'Ollama'),
                                         ('vllm', 'vLLM or another OpenAI-compatible server'), ('openai', 'OpenAI'),
                                         ('deepseek', 'DeepSeek')])
    model = models.CharField('Model', max_length=200, blank=True)
    url = models.CharField('Server address', max_length=300, blank=True)
    token = models.TextField(blank=True, editable=False)  # encrypted, see infra.crypto
    agent = models.BooleanField('Agent', default=False)
    vision_model = models.CharField('Model for photos', max_length=200, blank=True)
    cloud = models.BooleanField('External service allowed', default=False)
    scan = models.BooleanField('Network scan', default=True)
    arp_hosts = models.TextField('ARP sources', blank=True, max_length=2000)
    time_limit = models.PositiveIntegerField('Seconds for one answer', blank=True, null=True,
                                             validators=[MinValueValidator(30), MaxValueValidator(600)])

    class Meta:
        verbose_name = 'assistant settings'
        verbose_name_plural = 'assistant settings'

    def __str__(self):
        parts = [self.get_provider_display(), self.model, self.url, 'agent' if self.agent else '',
                 'external allowed' if self.cloud else '', 'network scan' if self.scan else '']
        return ', '.join(part for part in parts if part)


class Conversation(models.Model):
    """One assistant chat of an account: the questions and short answers, not the cards."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='conversations')
    title = models.CharField(max_length=80)
    turns = models.JSONField(default=list)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated', '-pk']

    def __str__(self):
        return self.title


class SsoIdentity(models.Model):
    """The account an identity at the OpenID Connect provider signs in to. `subject` never changes there."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sso_identities')
    issuer = models.CharField(max_length=300)
    subject = models.CharField(max_length=255)
    created = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'single sign-on identity'
        verbose_name_plural = 'single sign-on identities'
        constraints = [models.UniqueConstraint(fields=['issuer', 'subject'], name='unique_sso_identity')]

    def __str__(self):
        return f'{self.user} ({self.subject} at {self.issuer})'
