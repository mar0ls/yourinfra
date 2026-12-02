# Pinned by digest; Dependabot proposes newer ones.
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS runtime

LABEL org.opencontainers.image.title="YourInfra" \
      org.opencontainers.image.description="Self-hosted inventory of devices, racks and networks." \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=infra.settings \
    YOURINFRA_DB=/data/yourinfra.sqlite3 \
    YOURINFRA_CACHE_DIR=/data/cache

WORKDIR /app

RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin yourinfra

# Security fixes released after the base image was built.
RUN apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/*

COPY requirements.lock .
# The packaging tools are not needed at run time and carry their own advisories.
RUN pip install --no-cache-dir --require-hashes -r requirements.lock \
    && pip uninstall -y setuptools wheel

COPY . .

# Runs with DEBUG off so the manifest storage used at runtime is built.
# The key only satisfies the settings check and is not kept.
RUN YOURINFRA_SECRET_KEY=build-time-only-value-discarded-after-collectstatic python manage.py collectstatic --noinput

RUN mkdir -p /data /data/cache && chown -R yourinfra:yourinfra /data
VOLUME /data

USER yourinfra
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz/', timeout=2).status == 200 else 1)"

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["gunicorn", "infra.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", \
     "--worker-class", "gthread", "--threads", "4", "--timeout", "60", "--access-logfile", "-"]
