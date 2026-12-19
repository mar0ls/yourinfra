"""Test runner whose parallel workers each get their own cache directory.

The sign-in throttle and the request limits count in the file cache, which every worker would otherwise share.
"""
import os
import tempfile

from django.conf import settings
from django.test.runner import DiscoverRunner, ParallelTestSuite, _init_worker
from django.test.utils import override_settings


def init_worker(*args, **kwargs):
    _init_worker(*args, **kwargs)
    folder = tempfile.mkdtemp(prefix=f'yourinfra-test-cache-{os.getpid()}-')
    caches = {alias: {**config, 'LOCATION': config['LOCATION'].replace(settings.CACHE_DIR, folder, 1)}
              for alias, config in settings.CACHES.items()}
    override_settings(CACHE_DIR=folder, CACHES=caches).enable()


class SeparateCacheSuite(ParallelTestSuite):
    init_worker = init_worker


class Runner(DiscoverRunner):
    parallel_test_suite = SeparateCacheSuite
