from django.apps import AppConfig


class InfraConfig(AppConfig):
    name = 'infra'
    verbose_name = 'Inventory'

    def ready(self):
        from . import audit

        audit.connect()
