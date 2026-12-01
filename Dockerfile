FROM python:3.11-slim AS runtime

LABEL org.opencontainers.image.title="YourInfra" \
      org.opencontainers.image.description="Self-hosted IT inventory with automated discovery (DHCP/LLDP/Proxmox), an AI assistant, and uptime monitoring — a simpler, automation-first alternative to RackTables." \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=infra.settings \
    YOURINFRA_DB=/data/yourinfra.sqlite3 \
    YOURINFRA_CACHE_DIR=/data/cache

WORKDIR /app

RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin yourinfra

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Collecting static files needs settings to import but touches no database.
# Run it with DEBUG off (matching the running container) so the manifest
# WhiteNoise storage class is the one actually used at request time; only
# the SECRET_KEY check needs satisfying here, with a value never kept.
RUN YOURINFRA_SECRET_KEY=build-time-only-discarded python manage.py collectstatic --noinput

RUN mkdir -p /data /data/cache && chown -R yourinfra:yourinfra /data
VOLUME /data

USER yourinfra
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz/', timeout=2).status == 200 else 1)"

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["gunicorn", "infra.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]
