"""Entries in a device's timeline, shared by the web views and the API."""
from .models import Change


def note_change(device_ids, user, summary):
    # The timeline is visible with view_device alone, so it names no ports, neighbours or services.
    for device_id in set(device_ids):
        Change.objects.create(device_id=device_id, actor=user, before='—', after=summary)
