from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from infra.models import ApiToken


class Command(BaseCommand):
    help = ('Issue a new /api/v1/ token for a user. Prints the raw token exactly once; '
            'only its SHA-256 hash is ever stored, so it cannot be recovered afterwards.')

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('--name', default='api', help='Label for this token (shown in /admin/, not secret).')
        parser.add_argument('--days', type=int, default=365, help='Days until the token expires. Default 365.')
        parser.add_argument('--no-expiry', action='store_true', help='Issue a token that never expires.')

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            user = User.objects.get(username=options['username'])
        except User.DoesNotExist as exc:
            raise CommandError(f"No such user: {options['username']!r}.") from exc
        if not 1 <= options['days'] <= 3650:
            raise CommandError('--days must be from 1 to 3650; --no-expiry issues a token that never expires.')
        expires = None if options['no_expiry'] else timezone.now() + timedelta(days=options['days'])
        raw = ApiToken.issue(user, name=options['name'], expires=expires)
        self.stdout.write(f'Token for {user}: {raw}')
        self.stdout.write(f'Expires: {expires:%Y-%m-%d}' if expires else 'Expires: never')
        self.stdout.write('Save it now — it cannot be shown again.')
