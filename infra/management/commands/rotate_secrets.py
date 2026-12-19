from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from infra.crypto import UnreadableSecret, reseal
from infra.models import AssistantSettings, TwoFactor


class Command(BaseCommand):
    help = ('Seal the stored secrets (authenticator secrets, the model API token) again with YOURINFRA_SECRET_KEY, '
            'so that the keys in YOURINFRA_SECRET_KEY_FALLBACKS can be dropped afterwards.')

    def handle(self, *args, **options):
        done, unreadable = 0, []
        with transaction.atomic():
            for model, field in ((TwoFactor, 'secret'), (AssistantSettings, 'token')):
                for record in model.objects.select_for_update().exclude(**{field: ''}):
                    try:
                        setattr(record, field, reseal(getattr(record, field)))
                    except UnreadableSecret:
                        unreadable.append(f'{model._meta.verbose_name} {record}')
                        continue
                    # update() skips save(), so the audit log and revisions are left alone.
                    model.objects.filter(pk=record.pk).update(**{field: getattr(record, field)})
                    done += 1
        self.stdout.write(f'{done} secret(s) sealed with the current key.')
        if unreadable:
            self.stderr.write('Not opened by the current key or any fallback key, left as they were: '
                              + '; '.join(unreadable))
        elif settings.SECRET_KEY_FALLBACKS:
            self.stdout.write('YOURINFRA_SECRET_KEY_FALLBACKS can be removed once the sessions signed with the old '
                              'key no longer matter (removing it signs those sessions out).')
