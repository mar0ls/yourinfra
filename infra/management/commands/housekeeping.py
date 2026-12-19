from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from infra import audit
from infra.models import AuditEntry


class Command(BaseCommand):
    help = ('Remove expired sessions and, with YOURINFRA_AUDIT_RETENTION_DAYS or --audit-days, audit entries older '
            'than that. Run it daily from cron or a systemd timer.')

    def add_arguments(self, parser):
        parser.add_argument('--audit-days', type=int, default=None,
                            help='Override YOURINFRA_AUDIT_RETENTION_DAYS; 0 keeps every audit entry.')

    def handle(self, *args, **options):
        days = settings.AUDIT_RETENTION_DAYS if options['audit_days'] is None else options['audit_days']
        if days < 0:
            raise CommandError('--audit-days cannot be negative.')
        sessions, _ = Session.objects.filter(expire_date__lt=timezone.now()).delete()
        self.stdout.write(f'{sessions} expired session(s) removed.')
        if days:
            cutoff = timezone.now() - timedelta(days=days)
            removed, _ = AuditEntry.objects.filter(timestamp__lt=cutoff).delete()
            if removed:
                # The removal itself stays in the log.
                audit.write('removed', 'audit log entry', '', f'{removed} entries older than {days} days')
            self.stdout.write(f'{removed} audit entr{"y" if removed == 1 else "ies"} older than {days} days removed.')
        if connection.vendor == 'sqlite':
            with connection.cursor() as cursor:
                cursor.execute('PRAGMA optimize')
