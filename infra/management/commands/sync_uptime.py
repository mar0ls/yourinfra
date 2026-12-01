from time import sleep

from django.core.management.base import BaseCommand, CommandError

from infra.models import MonitorSync
from infra.uptime import apply_snapshot, fetch_snapshot


class Command(BaseCommand):
    help = 'Import monitoring state from uptime-mini (read-only).'

    def add_arguments(self, parser):
        parser.add_argument('--every', type=int, default=0, help='Run repeatedly at this interval in seconds.')

    def handle(self, *args, **options):
        interval = options['every']
        if interval and interval < 5:
            raise CommandError('Use an interval of at least 5 seconds.')
        while True:
            try:
                count = apply_snapshot(fetch_snapshot())
                self.stdout.write(f'Updated monitor samples for {count} linked services.')
            except (OSError, ValueError):
                MonitorSync.objects.update_or_create(pk=1, defaults={'ok': False})
                message = 'uptime-mini unavailable or invalid response; last measurements were retained.'
                if not interval:
                    raise CommandError(message) from None
                self.stderr.write(message)
            if not interval:
                return
            sleep(interval)
