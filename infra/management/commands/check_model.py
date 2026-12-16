import time

from django.core.management.base import BaseCommand, CommandError

from infra.assistant import model_config, model_reply, parse_reply


class Command(BaseCommand):
    help = 'Send one short request to the configured model and report what happens.'

    def handle(self, *args, **options):
        try:
            config = model_config()
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        if config is None:
            raise CommandError('YOURINFRA_AI is not set; no model is used.')
        provider, model, url, token = config
        self.stdout.write(f'{provider} {model} {url} (token: {"set" if token else "none"})')
        started = time.monotonic()
        try:
            content = model_reply(config, 'Reply with JSON only.',
                                  [{'role': 'user', 'content': 'Return {"ok": true}'}], max_tokens=64, timeout=60)
            parse_reply(content)
        except (OSError, ValueError) as exc:
            # The server's own error text is in the warning logged above.
            raise CommandError(f'{type(exc).__name__}: {exc}') from None
        self.stdout.write(self.style.SUCCESS(f'OK in {time.monotonic() - started:.1f} s'))
