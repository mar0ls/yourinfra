#!/bin/sh
set -e

# Files created from now on, and the database, are readable by this user only.
umask 077
chmod 700 /data 2>/dev/null || true
[ -f "${YOURINFRA_DB:-}" ] && chmod 600 "$YOURINFRA_DB" || true

if [ "$1" = 'gunicorn' ] || [ "$1" = 'python' ]; then
    # stderr, so that a command writing a file to stdout stays clean.
    python manage.py migrate --noinput >&2
fi

exec "$@"
