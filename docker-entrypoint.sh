#!/bin/sh
set -e

if [ "$1" = 'gunicorn' ] || [ "$1" = 'python' ]; then
    python manage.py migrate --noinput
fi

exec "$@"
