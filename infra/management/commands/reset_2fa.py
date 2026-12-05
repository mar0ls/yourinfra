from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from infra import two_factor


class Command(BaseCommand):
    help = 'Turn off two-factor sign-in for an account that has lost its authenticator and recovery codes.'

    def add_arguments(self, parser):
        parser.add_argument('username')

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            user = User.objects.get(username=options['username'])
        except User.DoesNotExist as exc:
            raise CommandError(f"No such user: {options['username']!r}.") from exc
        if two_factor.disable(user):
            self.stdout.write(f'Two-factor sign-in is off for {user}.')
        else:
            self.stdout.write(f'{user} did not have two-factor sign-in on.')
