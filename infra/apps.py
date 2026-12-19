from django.apps import AppConfig


class InfraConfig(AppConfig):
    name = 'infra'
    verbose_name = 'Inventory'

    def ready(self):
        from django.contrib.auth import get_user_model
        from django.db.backends.signals import connection_created
        from django.db.models.signals import post_migrate, post_save

        from . import api_auth, audit, schema, sqlite

        connection_created.connect(sqlite.unicode_like, dispatch_uid='sqlite-unicode-like')
        audit.connect()
        post_migrate.connect(schema.asset_id_index, sender=self, dispatch_uid='asset-id-index')
        post_save.connect(api_auth.revoke_on_password_change, sender=get_user_model(),
                          dispatch_uid='revoke-tokens')
