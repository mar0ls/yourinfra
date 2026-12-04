from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from infra import attention, notify


class Command(BaseCommand):
    help = 'Preview the attention digest, or send it to ntfy and e-mail.'

    def add_arguments(self, parser):
        parser.add_argument('--send', action='store_true', help='Deliver the digest; the default is to print it.')
        parser.add_argument('--ntfy-url', default='', help='Override YOURINFRA_NTFY_URL.')
        parser.add_argument('--email-to', default='', help='Override YOURINFRA_NOTIFY_EMAIL_TO; comma separated.')

    def handle(self, *args, **options):
        message, needs_attention = attention.digest(settings.YOURINFRA_PUBLIC_URL)
        ntfy_url = (options['ntfy_url'] or settings.YOURINFRA_NTFY_URL).strip()
        try:
            recipients = notify.parse_recipients(options['email_to'] or settings.YOURINFRA_NOTIFY_EMAIL_TO)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        channels = [name for name, configured in (('ntfy', ntfy_url), ('e-mail', recipients)) if configured]

        if not options['send']:
            self.stdout.write(message)
            if not needs_attention:
                return
            if channels:
                self.stdout.write(f'Would send to: {", ".join(channels)}. Use --send to deliver it.')
            else:
                self.stdout.write('No channel is configured; set YOURINFRA_NTFY_URL or YOURINFRA_NOTIFY_EMAIL_TO.')
            return
        if not channels:
            raise CommandError('No channel is configured; set YOURINFRA_NTFY_URL or YOURINFRA_NOTIFY_EMAIL_TO.')
        if not needs_attention:
            self.stdout.write(message)
            return

        sent, failures = [], []
        if ntfy_url:
            try:
                notify.check_ntfy_url(ntfy_url)
                notify.send_ntfy(ntfy_url, settings.YOURINFRA_NTFY_TOKEN, message)
            except Exception as exc:  # delivery errors include URLError and HTTP errors
                failures.append(f'ntfy: {exc}')
            else:
                sent.append('ntfy')
        if recipients:
            try:
                notify.send_email(recipients, message)
            except Exception as exc:  # SMTPException is not an OSError
                failures.append(f'e-mail: {exc}')
            else:
                sent.append('e-mail')
        if failures:
            raise CommandError('; '.join(failures))
        self.stdout.write(f'Sent to {", ".join(sent)}.')
