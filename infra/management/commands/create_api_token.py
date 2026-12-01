from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from infra.models import ApiToken


class Command(BaseCommand):
    help = ('Issue a new /api/v1/ token for a user. Prints the raw token exactly once; '
            'only its SHA-256 hash is ever stored, so it cannot be recovered afterwards.')

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('--name', default='api', help='Label for this token (shown in /admin/, not secret).')

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            user = User.objects.get(username=options['username'])
        except User.DoesNotExist as exc:
            raise CommandError(f"No such user: {options['username']!r}.") from exc
        raw = ApiToken.issue(user, name=options['name'])
        self.stdout.write(f'Token for {user}: {raw}')
        self.stdout.write('Save it now — it cannot be shown again.')
