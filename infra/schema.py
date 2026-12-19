"""A unique index that a migration could not create on every existing database."""
import logging

from django.db import connections
from django.db.models import Count
from django.db.models.functions import Lower

log = logging.getLogger('infra.schema')
ASSET_ID_INDEX = 'device_asset_id_nocase'


def asset_id_index(using='default', **kwargs):
    """Make asset IDs unique regardless of letter case in the database too, once no two records collide.

    Runs after every migrate, so an installation whose older records differ only in case gets the index
    at the first start after they were renamed.
    """
    from .models import Device

    if Device._meta.db_table not in connections[using].introspection.table_names():
        return  # migrated back past the table
    clashes = list(Device.objects.using(using).annotate(key=Lower('asset_id')).values('key')
                   .annotate(count=Count('pk')).filter(count__gt=1).values_list('key', flat=True)[:10])
    if clashes:
        log.warning('asset IDs differ only in letter case, so their unique index is not created yet: %s',
                    ', '.join(clashes))
        return
    with connections[using].cursor() as cursor:
        cursor.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS {ASSET_ID_INDEX} ON infra_device (LOWER(asset_id))')
