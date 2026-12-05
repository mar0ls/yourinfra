from django.core.management.base import BaseCommand

from infra import backup_crypto


class Command(BaseCommand):
    help = 'Decrypt a backup made by backup_db or encrypt_backup. "-" is stdin or stdout.'

    def add_arguments(self, parser):
        parser.add_argument('source')
        parser.add_argument('destination')
        parser.add_argument('--force', action='store_true', help='Overwrite an existing file.')
        backup_crypto.add_passphrase_argument(parser)

    def handle(self, *args, **options):
        passphrase = backup_crypto.read_passphrase(options['passphrase_file'], new=False)
        destination = backup_crypto.transform(backup_crypto.decrypt, options['source'], options['destination'],
                                              passphrase, options['force'])
        if destination != '-':
            self.stdout.write(f'Decrypted to {destination}.')
