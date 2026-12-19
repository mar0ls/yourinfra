"""Limits on long work done inside a request: model questions and network scans.

Each running job holds an exclusive lock on a file beside the cache, shared by all worker processes. The
system releases the lock when the process ends, so a killed worker leaves nothing behind.
"""
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.files import locks


class Busy(Exception):
    """The work cannot start now; the message is safe to show."""


@contextmanager
def _held(name):
    folder = Path(settings.CACHE_DIR) / 'busy'
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(folder / f'{name}.lock', 'ab')
    try:
        if not locks.lock(handle, locks.LOCK_EX | locks.LOCK_NB):
            yield False
            return
        try:
            yield True
        finally:
            locks.unlock(handle)
    finally:
        handle.close()


@contextmanager
def question(user):
    """One model question at a time for each account, and at most AGENT_CONCURRENCY for all of them."""
    with _held(f'question-{user.pk}') as mine:
        if not mine:
            raise Busy('Your previous question is still being answered. Wait for it, then ask again.')
        if not settings.AGENT_CONCURRENCY:
            yield
            return
        with _slot() as slot:
            if slot is None:
                raise Busy('The assistant is answering other questions. Try again in a minute.')
            yield


@contextmanager
def _slot():
    for number in range(settings.AGENT_CONCURRENCY):
        with _held(f'model-{number}') as free:
            if free:
                yield number
                return
    yield None


@contextmanager
def scan():
    """One network scan at a time on this installation."""
    with _held('scan') as free:
        if not free:
            raise Busy('Another network scan is running. Ask again when it has finished.')
        yield
