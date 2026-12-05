from django.core.management.base import BaseCommand

from infra import backup_crypto


class Command(BaseCommand):
    help = 'Encrypt a database dump with a passphrase, for example the output of pg_dump. "-" is stdin or stdout.'

    def add_arguments(self, parser):
        parser.add_argument('source')
        parser.add_argument('destination')
        parser.add_argument('--force', action='store_true', help='Overwrite an existing file.')
        backup_crypto.add_passphrase_argument(parser)

    def handle(self, *args, **options):
        passphrase = backup_crypto.read_passphrase(options['passphrase_file'], new=True)
        destination = backup_crypto.transform(backup_crypto.encrypt, options['source'], options['destination'],
                                              passphrase, options['force'])
        if destination != '-':
            self.stdout.write(f'Encrypted to {destination}.')
