from django.apps import AppConfig


class InfraConfig(AppConfig):
    name = 'infra'
    verbose_name = 'Inventory'

    def ready(self):
        from django.contrib.auth import get_user_model
        from django.db.models.signals import post_save

        from . import api_auth, audit

        audit.connect()
        post_save.connect(api_auth.revoke_on_password_change, sender=get_user_model(),
                          dispatch_uid='revoke-tokens')
