# Nerva (Apache-2.0) names the services of scanned hosts. Built from a pinned release, because its
# published binaries come with a Go and a golang.org/x/net that have known vulnerabilities.
FROM --platform=$BUILDPLATFORM golang:1.27.5-trixie@sha256:7431b4b97b9492df0caa432bb1ea7f2c82c7018d2f7a19ae682695d521b74ac2 AS nerva
ARG TARGETOS TARGETARCH
RUN git clone --quiet --depth 1 --branch v1.94.2 https://github.com/praetorian-inc/nerva /src \
    && test "$(git -C /src rev-parse HEAD)" = 5ae036404007214a8cac3dd03a37169d59595f4a
WORKDIR /src
ENV CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH
# Downloaded modules are checked against the Go checksum database.
RUN go get golang.org/x/net@v0.64.0 \
    && go build -trimpath -ldflags '-s -w -X main.version=1.94.2' -o /out/nerva ./cmd/nerva \
    && cp LICENSE /out/LICENSE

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
# openssh-client reads the ARP tables of other hosts for the network scan.
RUN apt-get update && apt-get -y upgrade \
    && apt-get -y install --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY --from=nerva /out/nerva /usr/local/bin/nerva
COPY --from=nerva /out/LICENSE /usr/local/share/licenses/nerva/LICENSE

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
