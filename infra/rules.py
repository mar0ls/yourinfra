from datetime import timedelta


def intersects(start, height, face, other_start, other_height, other_face):
    return (face == other_face or 'both' in (face, other_face)) and (
        start < other_start + other_height and other_start < start + height
    )


def free_rack_starts(units, height, face, placements):
    """Every unit a device of this height can start at, on the requested face or faces."""
    occupied = sorted((start, start + size) for start, size, side in placements
                      if start is not None and (face == side or 'both' in (face, side)))
    start = 1
    free = []
    for lower, upper in occupied:
        free.extend(range(start, lower - height + 1))
        start = max(start, upper)
    free.extend(range(start, units - height + 2))
    return free


def health_state(up, observed_at, now, interval):
    if observed_at is None or up is None:
        return 'unknown'
    if now - observed_at > timedelta(seconds=3 * interval):
        return 'stale'
    return 'up' if up else 'down'


# Most urgent first; used to order services and to summarise a device by its worst one.
STATE_PRIORITY = {'down': 0, 'pending': 1, 'recovering': 2, 'stale': 3,
                  'missing': 4, 'unknown': 5, 'paused': 6, 'up': 7}
