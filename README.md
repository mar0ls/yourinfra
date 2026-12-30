<p align="center">
  <img src="docs/img/logo.png" alt="YourInfra" width="600">
</p>

<p align="center"><strong>Self-hosted inventory of devices, racks, IP addresses and cabling for a home lab or a small site.</strong></p>

<p align="center">Paste <code>dmidecode</code> output, a label or an invoice line. A local model turns it into a card, and nothing is saved until you press Save.</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/manual/yourinfra-manual.pdf">Manual</a> ·
  <a href="#connecting-a-model">Connect a model</a> ·
  <a href="#api">API</a> ·
  <a href="#configuration">Configuration</a>
</p>

<p align="center">
  <a href="https://github.com/mar0ls/yourinfra/actions/workflows/ci.yml"><img src="https://github.com/mar0ls/yourinfra/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/mar0ls/yourinfra/tags"><img src="https://img.shields.io/github/v/tag/mar0ls/yourinfra?label=release" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white" alt="Python 3.11">
  <img src="https://img.shields.io/badge/django-5.2-092E20?logo=django&logoColor=white" alt="Django 5.2">
  <img src="https://img.shields.io/badge/docker-mar0ls%2Fyourinfra-2496ED?logo=docker&logoColor=white" alt="Docker image mar0ls/yourinfra">
</p>

<p align="center">
  <img src="docs/img/agent.png" alt="The assistant proposes a new server from pasted hardware details, as a card to check and save" width="860">
  <br><sub>The assistant is optional. It works with Ollama or vLLM; a cloud model is used only if you allow it.</sub>
</p>

<p align="center">
  <img src="docs/img/demo.gif" alt="Overview, search, a device with its ports, a rack, networks and CSV import" width="860">
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/img/rack.png" alt="Rack elevation with front and rear"><br><sub>Rack elevation, front and rear. A free unit opens the device form for that position.</sub></td>
    <td width="50%"><img src="docs/img/ports.png" alt="Ports and cables of a device"><br><sub>Ports and cables, with the device and port on the other end.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/img/networks.png" alt="Networks and VLANs"><br><sub>Networks and VLANs: recorded, reserved and available addresses, their devices, the first free one.</sub></td>
    <td><img src="docs/img/import.png" alt="CSV import preview"><br><sub>CSV import shows every row before anything is saved, including a duplicate IP.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/img/dark.png" alt="Overview in the dark theme"><br><sub>Dark theme.</sub></td>
    <td><img src="docs/img/phone.png" alt="Device list, a device and a rack on a phone"><br><sub>On a phone: cards instead of tables, and labels can be scanned with the camera.</sub></td>
  </tr>
</table>

Django with SQLite or PostgreSQL. The application is one container; SSH, RDP and VNC in the browser are optional and need two more, [Apache Guacamole](#remote-sessions). The interface, the documentation and the code are in English. The screenshots show made-up data.

## Documentation

| | |
| --- | --- |
| [User manual (PDF)](docs/manual/yourinfra-manual.pdf) | Installation, every screen, imports, discovery, API, administration. Built from [`docs/manual/`](docs/manual/) with `make -C docs/manual`. |
| [Threat model](docs/threat-model.md) | What is protected, what was tested, what is still open. |
| [Import template](examples/README.md) | A filled-in CSV and a column reference. |
| [UI notes](DESIGN.md) | Colours, layout and behaviour rules for contributors. |
| [Security policy](SECURITY.md) | How to report a vulnerability. |

## Features

| | |
| --- | --- |
| **Inventory** | Devices with IP and MAC addresses, warranty, management URL, notes and a change timeline. Search (Ctrl K or Cmd K) by name, asset ID, serial, Service Tag, vendor, model, location, address, rack or network. |
| **Racks** | Front and rear elevation, free units that open the device form, a search for room of a given height, printable QR labels. |
| **Network** | Ports and cables, VLANs, IP networks with reserved ranges, address counts and the first available address. |
| **Data in and out** | CSV import with a preview, CSV and JSON export, a JSON API with per-user tokens. Discovery from DHCP leases, LLDP, Proxmox VE and, through the assistant, a network scan. |
| **Operations** | Overview of expired warranties, duplicate addresses, missing locations and uncabled ports, with an ntfy or e-mail digest. Service state from an external monitor. Prometheus metrics and JSON logs. |
| **Access** | Accounts, permissions and an audit log in the application, single sign-on with OpenID Connect, two-factor sign-in, rate limits, encrypted backups. |
| **Remote sessions** | SSH and RDP links for local programs, a connection list for mRemoteNG, and optional sessions in the browser. |
| **Assistant** | Optional. With a local model, or a cloud one that you allow, it turns pasted output or a photo of a label into a card that you check and save. |

## Quick start

```sh
docker run -d --name yourinfra -p 127.0.0.1:8000:8000 \
  -e YOURINFRA_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')" \
  -v yourinfra-data:/data \
  mar0ls/yourinfra:0.2.4
docker exec -it yourinfra python manage.py createsuperuser
```

Open <http://127.0.0.1:8000/>. This is enough for a try-out; for a lasting installation keep the key, as below.

## Docker

Published image:

```sh
docker run -d --name yourinfra -p 127.0.0.1:8000:8000 \
  -e YOURINFRA_SECRET_KEY="<at least 32 random characters>" \
  -v yourinfra-data:/data \
  mar0ls/yourinfra:0.2.4
docker exec -it yourinfra python manage.py createsuperuser
```

With Compose, saved as `docker-compose.yml` (also in [`examples/docker-compose.image.yml`](examples/docker-compose.image.yml)):

```yaml
services:
  app:
    image: mar0ls/yourinfra:0.2.4
    restart: unless-stopped
    ports:
      # Reachable from this host only; see README, "Network access", before opening it up.
      - "${YOURINFRA_BIND:-127.0.0.1}:8000:8000"
    environment:
      YOURINFRA_SECRET_KEY: ${YOURINFRA_SECRET_KEY:?Set YOURINFRA_SECRET_KEY in .env}
      YOURINFRA_HOSTS: ${YOURINFRA_HOSTS:-localhost,127.0.0.1}
      YOURINFRA_HTTPS: ${YOURINFRA_HTTPS:-}
      YOURINFRA_HSTS_SUBDOMAINS: ${YOURINFRA_HSTS_SUBDOMAINS:-}
      YOURINFRA_HSTS_PRELOAD: ${YOURINFRA_HSTS_PRELOAD:-}
      YOURINFRA_TRUSTED_PROXIES: ${YOURINFRA_TRUSTED_PROXIES:-}
      YOURINFRA_REQUIRE_2FA: ${YOURINFRA_REQUIRE_2FA:-}
      YOURINFRA_RATE_LIMIT: ${YOURINFRA_RATE_LIMIT:-}
      YOURINFRA_API_RATE_LIMIT: ${YOURINFRA_API_RATE_LIMIT:-}
      YOURINFRA_ASSISTANT_RATE_LIMIT: ${YOURINFRA_ASSISTANT_RATE_LIMIT:-}
      # Model for the assistant, set in .env (README, "Connecting a model"); empty means none.
      YOURINFRA_AI: ${YOURINFRA_AI:-}
      YOURINFRA_MODEL: ${YOURINFRA_MODEL:-}
      YOURINFRA_AI_URL: ${YOURINFRA_AI_URL:-}
      YOURINFRA_VLLM_TOKEN: ${YOURINFRA_VLLM_TOKEN:-}
      YOURINFRA_AGENT: ${YOURINFRA_AGENT:-}
      YOURINFRA_VISION_MODEL: ${YOURINFRA_VISION_MODEL:-}
      YOURINFRA_MAC_LOOKUP: ${YOURINFRA_MAC_LOOKUP:-}
      YOURINFRA_ALLOW_CLOUD: ${YOURINFRA_ALLOW_CLOUD:-}
      OPENAI_API_KEY: ${OPENAI_API_KEY:-}
      DEEPSEEK_API_KEY: ${DEEPSEEK_API_KEY:-}
      YOURINFRA_SCAN: ${YOURINFRA_SCAN:-}
      YOURINFRA_AGENT_TIME_LIMIT: ${YOURINFRA_AGENT_TIME_LIMIT:-}
      YOURINFRA_AGENT_CONCURRENCY: ${YOURINFRA_AGENT_CONCURRENCY:-}
      # Earlier secret keys during a rotation (README, "Changing the secret key").
      YOURINFRA_SECRET_KEY_FALLBACKS: ${YOURINFRA_SECRET_KEY_FALLBACKS:-}
      # Sign-in through an OpenID Connect provider (README, "Single sign-on").
      YOURINFRA_SSO_ISSUER: ${YOURINFRA_SSO_ISSUER:-}
      YOURINFRA_SSO_CLIENT_ID: ${YOURINFRA_SSO_CLIENT_ID:-}
      YOURINFRA_SSO_CLIENT_SECRET: ${YOURINFRA_SSO_CLIENT_SECRET:-}
      YOURINFRA_SSO_LABEL: ${YOURINFRA_SSO_LABEL:-}
      YOURINFRA_SSO_SCOPES: ${YOURINFRA_SSO_SCOPES:-}
      YOURINFRA_SSO_USERNAME_CLAIM: ${YOURINFRA_SSO_USERNAME_CLAIM:-}
      YOURINFRA_SSO_GROUPS_CLAIM: ${YOURINFRA_SSO_GROUPS_CLAIM:-}
      YOURINFRA_SSO_ADMIN_GROUP: ${YOURINFRA_SSO_ADMIN_GROUP:-}
      YOURINFRA_SSO_NEW_ACCOUNTS: ${YOURINFRA_SSO_NEW_ACCOUNTS:-}
      YOURINFRA_SSO_PASSWORDS: ${YOURINFRA_SSO_PASSWORDS:-}
      # Operations (README, "Monitoring YourInfra"): metrics token, log format, audit retention.
      YOURINFRA_METRICS_TOKEN: ${YOURINFRA_METRICS_TOKEN:-}
      YOURINFRA_LOG_FORMAT: ${YOURINFRA_LOG_FORMAT:-}
      YOURINFRA_AUDIT_RETENTION_DAYS: ${YOURINFRA_AUDIT_RETENTION_DAYS:-}
      # A proxy for services on the internet only: OpenAI, DeepSeek, MAC vendors, ntfy, the SSO provider.
      HTTPS_PROXY: ${HTTPS_PROXY:-}
      NO_PROXY: ${NO_PROXY:-}
      YOURINFRA_ARP_HOSTS: ${YOURINFRA_ARP_HOSTS:-}
      YOURINFRA_SSH_KEY: ${YOURINFRA_SSH_KEY:-}
      YOURINFRA_GUACAMOLE_URL: ${YOURINFRA_GUACAMOLE_URL:-}
      YOURINFRA_GUACAMOLE_KEY: ${YOURINFRA_GUACAMOLE_KEY:-}
    # A model server on the Docker host is reached as host.docker.internal (Linux needs this line).
    extra_hosts:
      - "host.docker.internal:host-gateway"
    volumes:
      - yourinfra-data:/data

  # Apache Guacamole for SSH, RDP and VNC in the browser: docker compose --profile remote up -d
  guacd:
    image: guacamole/guacd:1.6.0
    profiles: [remote]
    restart: unless-stopped
  guacamole:
    image: guacamole/guacamole:1.6.0
    profiles: [remote]
    restart: unless-stopped
    depends_on: [guacd]
    ports:
      - "${YOURINFRA_BIND:-127.0.0.1}:8080:8080"
    environment:
      GUACD_HOSTNAME: guacd
      JSON_ENABLED: "true"
      JSON_SECRET_KEY: ${YOURINFRA_GUACAMOLE_KEY:-}

volumes:
  yourinfra-data:
```

```sh
python3 -c "import secrets; print('YOURINFRA_SECRET_KEY=' + secrets.token_urlsafe(50))" > .env
docker compose up -d
docker compose exec app python manage.py createsuperuser
```

From the source:

```sh
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # put it in .env as YOURINFRA_SECRET_KEY
docker compose up -d --build
docker compose exec app python manage.py createsuperuser
```

Open <http://127.0.0.1:8000/>. The database is in the `yourinfra-data` volume, which `docker compose down` keeps. Compose publishes the port on the loopback address only; see "Network access" below.

- The secret key needs at least 32 characters. Keep it: it also encrypts the authenticator secrets and the model's API key. To change it, see "Changing the secret key".
- The container migrates the database on start, runs `gunicorn` and serves static files with WhiteNoise. Requests and sign-ins are logged to its output. Run one container per database: two would migrate it at the same time.
- `python manage.py housekeeping` removes expired sessions and, with `YOURINFRA_AUDIT_RETENTION_DAYS`, old audit entries. Run it daily, e.g. `docker compose exec -T app python manage.py housekeeping` from cron.
- `/healthz/` answers `200 ok` without signing in.

### Network access

The application speaks plain HTTP, so passwords and tokens are readable on the network unless TLS is added. To open it from other machines, put a TLS reverse proxy in front of it and set:

- `YOURINFRA_HOSTS` to every name or address you use. Keep `127.0.0.1` in the list, because the container health check uses it.
- `YOURINFRA_HTTPS=1`: cookies then require HTTPS, HSTS is sent and `X-Forwarded-Proto` is trusted, so the application must be reachable only through the proxy. `YOURINFRA_HSTS_SUBDOMAINS=1` and `YOURINFRA_HSTS_PRELOAD=1` extend HSTS to the whole domain.
- `YOURINFRA_TRUSTED_PROXIES` to the proxy's address as the application sees it (not a range that also contains clients), so that sign-in limits and logs use the client's address from `X-Forwarded-For`. A proxy on the Docker host reaches a published port from the gateway of the Compose network, e.g. `172.18.0.1`; the request log shows it.
- `YOURINFRA_PUBLIC_URL` to the address users open, so that QR codes on labels point to it.

With nginx on the same host:

```nginx
server {
    listen 443 ssl;
    server_name inventory.example.com;
    # ssl_certificate and ssl_certificate_key ...

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # An agent answer takes up to the time limit in Assistant settings: 90 s by default, at most 600 s.
        proxy_read_timeout 610s;
    }

    # Only with the remote profile; then YOURINFRA_GUACAMOLE_URL=https://inventory.example.com/guacamole
    location /guacamole/ {
        proxy_pass http://127.0.0.1:8080/guacamole/;
        proxy_buffering off;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $http_connection;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 1h;
    }
}
```

Every browser and phone must trust the proxy's certificate: a name under a domain you own can get a public one through a DNS challenge, otherwise install your own CA on each device. With `YOURINFRA_HTTPS=1` HSTS is sent, and a browser then no longer offers to continue past a certificate warning. Avoid names ending in `.local`, which many phones look up with multicast DNS only; `.home.arpa` or `.internal` in your local DNS work.

A page opened over plain HTTP from another computer shows a warning. To publish plain HTTP on a network you trust, set `YOURINFRA_BIND=0.0.0.0` for Compose, or use `-p 8000:8000`, and set `YOURINFRA_HOSTS`.

For PostgreSQL set `POSTGRES_HOST`, `POSTGRES_DB`, `POSTGRES_USER` and `POSTGRES_PASSWORD`; `docker-compose.yml` has a commented `db` service.

### Upgrading

Make a backup (see "Backups"), change the image tag and recreate the container: it migrates the database on start. From 0.2.2 and earlier to 0.2.3:

- The network scan is new. Where Assistant settings were saved in the application it starts switched off there; otherwise it is on unless `YOURINFRA_SCAN=0`. Each network can limit or forbid it under Networks.
- Remote sessions in the browser need the permission "Can open a remote session to a device", which only administrators have at first, and the Guacamole services of the `remote` profile.
- Behind a reverse proxy, let a request take as long as the assistant's time limit (see the nginx example above).

From 0.2.3 and earlier to 0.2.4:

- The SQLite database switches to WAL on the first start: `yourinfra.sqlite3-wal` and `-shm` appear beside it and belong to it. Copy the files only with the application stopped; `backup_db` is safe at any time and writes one file.
- New indexes are built on the first start. Asset IDs that differ only in letter case get a unique index as soon as no two records collide; until then the log names them at each start.
- The assistant's time limit is at most 600 s; a saved value above that is lowered.
- An account asks one model question at a time, and at most four are answered at once (`YOURINFRA_AGENT_CONCURRENCY`); only one network scan runs at a time.
- OpenAI, DeepSeek, the MAC vendor lookup, an `https://` ntfy topic and the sign-in provider go through `HTTPS_PROXY` when it is set; `NO_PROXY` applies. Model servers, Proxmox and the monitor on your network never do.

### Without internet access

Once running, YourInfra needs no internet connection. Its pages load nothing from outside. The features that use the internet stay off unless you set them: single sign-on, OpenAI and DeepSeek, and the MAC vendor lookup.

- **The image.** On a machine with internet access, pull and save it: `docker pull mar0ls/yourinfra:0.2.4`, then `docker save mar0ls/yourinfra:0.2.4 | gzip > yourinfra.tar.gz`. Copy the file over and run `docker load -i yourinfra.tar.gz`. For the `remote` profile, do the same with `guacamole/guacd:1.6.0` and `guacamole/guacamole:1.6.0`.
- **The model.** Run Ollama or vLLM on your network (see "Connecting a model"), with the model downloaded where the internet is reachable and copied over. `YOURINFRA_ALLOW_CLOUD=0` forbids the external services, also in Assistant settings.
- **The clock.** Two-factor codes need the server's clock to be correct, so point the host at an NTP server on your network.
- **Your own CA.** A sign-in provider, model server or ntfy server can use a certificate from your own CA. In that case, give the container the CA certificate in PEM format and set `SSL_CERT_FILE` to its path. The public CAs stay trusted. Without the CA certificate, the log shows `CERTIFICATE_VERIFY_FAILED` and the sign-in page says that the provider cannot be reached.

```yaml
services:
  app:
    environment:
      SSL_CERT_FILE: /etc/yourinfra/ca.pem
    volumes:
      - yourinfra-data:/data
      - ./ca.pem:/etc/yourinfra/ca.pem:ro
```

## Without Docker

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.in
export YOURINFRA_DEBUG=1
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8000
```

`YOURINFRA_DEBUG=1` and `runserver` are for local use on the loopback address only.

## Using it

Everything is edited in the application: devices, addresses, racks, ports, cables, services, VLANs, networks, accounts and API tokens. `/admin/` is optional.

- **Removing a device** also removes its addresses, ports, cables (from the other device too), monitored services and timeline. The confirmation page lists what goes, and the audit log keeps a record of the removal. It needs `delete_device` and, for what the device has, `delete_networkport`, `delete_networklink` and `delete_service`. A rack is removed once it is empty.
- **Moving a device:** "Pick a free unit on the rack view" on the device form shows the rack with the units where the device fits, counting its height and face; the chosen one is filled into the form.
- **Notes:** "Add a note" on the device page appends a line with the date and your name, without opening the form.
- **Ports:** a name with a range in brackets, such as `ether[1-24]` or `Gi0/[01-48]`, adds up to 96 ports at once. When recording a cable, the form suggests the ports of the device at the other end and says which are taken.
- **Scanning:** on a phone with a browser that can read codes (Chrome on Android, for example) and over HTTPS, the search page and the asset ID, serial, Service Tag and MAC fields get a "Scan" button. A scanned label of this application opens the device.


- Device list filters are kept in the URL, so a view can be bookmarked. Saving from a filtered list returns to it.
- On **Racks**, use **Find space** to search by height, mounting face and optional location. Each result is a unit the device can start at and opens the device form with that placement. View-only operators can open the corresponding unit on the rack.
- On **Networks**, edit a network to reserve a gateway address or a DHCP range. Enter one address or inclusive range per line. Suggestions in the network view, device form and assistant skip these per-network reservations. The network counters show distinct recorded IPs, reserved IPs without a record and the host addresses still available for suggestions.
- A complete IP address matches exactly; longer addresses starting with it are listed separately. A fragment such as `192.0.2.` matches the start of addresses.
- Recording an IP that another device already has needs an explicit confirmation in the form, the CSV import and the API.
- A form refuses to save if the record changed after it was opened.
- A rack cannot be made shorter than its highest device.
- A suggested address is one that is neither recorded nor reserved. Other DHCP ranges, gateways and undocumented hosts are unknown to the application.
- A VLAN used by a network or port cannot be removed. Removing a network keeps the addresses on their devices.
- The overview links every warning to a filtered device list: expired or ending warranty, duplicate IPs, devices without a location and ports without a cable.
- The field card (`/devices/<id>/card/`) is a printable summary with a QR code linking to the device page. A rack can print one label per device at `/racks/<id>/labels/`. The codes use `YOURINFRA_PUBLIC_URL` when it is set, otherwise the address the page was opened with; the labels page warns when that is `localhost`.
- Asset IDs are unique regardless of letter case. MAC addresses are accepted with colons, dashes, dots or no separators.

The device timeline records changes to a device, its addresses, ports and services made in the application, assistant moves, API writes, fields that a CSV import fills in on existing devices, DHCP address changes and new MACs from Proxmox. It also shows when monitored services went up or down.

The audit log at `/audit/` records who created, changed or removed a device, address, rack, port, cable, network, VLAN, service, account or API token, from the application, the API, `/admin/` or a command, and who opened a remote session, scanned a network or exported the inventory. It names the record, not the old and new values, and can be filtered by account or record, source, action, type and date. Entries for devices and racks that still exist link to them; a device page links to its entries.

## Export and backup

"Export" in the sidebar downloads the inventory as CSV (needs `view_device`) or JSON (needs permission to view everything it contains). The same is available on the host:

```sh
python manage.py export_inventory --format json --output /data/inventory.json
python manage.py export_inventory --format csv --output /data/inventory.csv
python manage.py backup_db /data/backup.sqlite3.enc   # asks for a passphrase
```

`export_inventory` writes to standard output by default and needs `--output` and `--force` to replace a file. JSON holds racks, VLANs, networks with their reservations, addresses, ports, cables and services; it does not contain accounts, tokens or history. CSV uses exactly the columns of the import template, so it can be imported again; it keeps one address per device and warns on stderr when the 200-row or 64 KiB import limits or the missing fields make that lossy. The CSV is the import format and is not escaped against spreadsheet formula injection; do not open it in a spreadsheet without checking it.

### Backups

`backup_db` copies the SQLite database with SQLite's online backup API, checks the copy and encrypts it with a passphrase of at least 12 characters (scrypt and AES-256-GCM). The passphrase is asked for, or read from `YOURINFRA_BACKUP_PASSPHRASE` or `--passphrase-file`. Without it the backup cannot be restored. Without a destination a timestamped file is written next to the database; `--plain` writes an unencrypted SQLite file instead.

```sh
export YOURINFRA_BACKUP_PASSPHRASE='...'                 # for cron, keep it in a file only root can read
docker compose exec -T -e YOURINFRA_BACKUP_PASSPHRASE app python manage.py backup_db /data/backup.sqlite3.enc --force
docker compose cp app:/data/backup.sqlite3.enc ./
```

To restore, `restore_db` decrypts the backup, checks its integrity and that it is a YourInfra database, copies the current database next to it as `yourinfra.sqlite3.before-restore-<time>`, and only then replaces it. A wrong passphrase or a damaged file changes nothing. Restart the application afterwards, so that an older backup is migrated:

```sh
docker compose exec -T -e YOURINFRA_BACKUP_PASSPHRASE app python manage.py restore_db - --replace < backup.sqlite3.enc
docker compose restart app
```

`decrypt_backup - - < backup.sqlite3.enc > backup.sqlite3` gives the plain SQLite file, for example to inspect it.

With PostgreSQL encrypt the dump on its way out (`set -o pipefail`, so that a failed dump is noticed):

```sh
docker compose exec -T db pg_dump -U yourinfra -Fc yourinfra \
  | docker compose exec -T -e YOURINFRA_BACKUP_PASSPHRASE app python manage.py encrypt_backup - - > yourinfra.dump.enc
```

The running database is **not** encrypted by the application; only the authenticator secrets and the model's API key in it are, with a key derived from `YOURINFRA_SECRET_KEY`. Put the data volume on an encrypted disk (LUKS, FileVault, BitLocker or an encrypted ZFS dataset). Keep the secret key with your recovery material: after restoring with another key, two-factor sign-in works only with recovery codes until it is set up again.

The live SQLite database uses WAL, so `yourinfra.sqlite3-wal` holds the latest writes until SQLite moves them into the main file. Back it up with `backup_db`, or copy all three files with the application stopped.

### Changing the secret key

After a leak, or on a schedule, without signing everyone out or losing the authenticator secrets:

1. Set the new key in `YOURINFRA_SECRET_KEY` and the old one in `YOURINFRA_SECRET_KEY_FALLBACKS` (several are comma separated), and recreate the container. Sessions and stored secrets made with the old key still open.
2. Seal the stored secrets with the new key: `docker compose exec app python manage.py rotate_secrets`.
3. Remove `YOURINFRA_SECRET_KEY_FALLBACKS` and recreate the container. Sessions signed with the old key end then; after a leak, do this at once.

## Permissions

Operators need Django permissions, not `staff` status.

| Task | Permissions |
| --- | --- |
| Browse devices and the overview | `view_device` |
| Add or edit devices | `add_device`, `change_device` |
| Edit addresses | `add_address`, `change_address`, `delete_address` |
| Racks | `view_rack`, `add_rack`, `change_rack` |
| Networks and VLANs | `view_device`, `view_subnet`, plus `add_`, `change_` or `delete_` of `subnet` and `vlan`; VLANs also `view_vlan` |
| Ports and cables | `view_device`, `view_networkport`, `view_networklink`, plus the matching `add_`, `change_`, `delete_` |
| Services | `view_device`, `view_service`, plus the matching `add_`, `change_`, `delete_` |
| DHCP sync in the application | `view_device`, `change_address` |
| CSV import | `view_device`, `add_device`, `add_address`; `change_device` to fill in existing devices |
| Accounts | `auth.view_user`, `auth.add_user`, `auth.change_user`, `auth.delete_user`; without administrator status only accounts and permissions no wider than one's own |
| Audit log | `view_auditentry` |
| Export | `view_device` for CSV; JSON also `view_rack`, `view_subnet`, `view_vlan`, `view_networkport`, `view_networklink`, `view_service` |
| Removing devices and racks | `delete_device` (and the `delete_` permissions of the ports, cables and services it has); `delete_rack` |
| Own API tokens | `add_apitoken` to create; revoking one's own needs nothing |
| Sessions in the browser | `view_device`, `connect_device` |
| Network scan | `view_device`, `view_subnet`, `add_device`, `add_address` |

## CSV import

UTF-8, comma or semicolon separated, at most 200 rows and 64 KiB. `asset_id` and `name` are required. Optional: `vendor`, `model`, `serial`, `service_tag`, `location`, `rack` (as shown on the racks page, `location / name`, or the name alone if it is unique), `start_u`, `height_u`, `face`, `warranty_until` (`2027-03-31` or `31.03.2027`), `management_url`, `notes`, and one address as `ip`, `mac` and `role`. The CSV export has the same columns, so a file can be exported, edited and imported again; values that a spreadsheet would treat as a formula are exported with a leading apostrophe, which the import removes. A template with a column reference is in [`examples/`](examples/README.md) and on the import page.

Column names may be in any letter case, and empty rows are skipped. A file that is not UTF-8 is refused; in a spreadsheet choose "CSV UTF-8". Every refused row is reported with its column and value.

Rows are matched by asset ID, serial number or Service Tag. An existing device is placed in a rack only if it has no position yet. The preview lists new devices and the empty fields to be filled; stored values are never overwritten, and the preview names the ones that differ from the file. Conflicting identifiers stop the import, and data changed after the preview requires a new preview.

## Network discovery

Each command previews by default and writes only with `--apply`. The discovery commands list every change with the record it applies to and what matched it.

### Cables from CSV

```sh
python manage.py import_links links.csv [--apply]
```

Columns `asset_a,port_a,asset_b,port_b`. An unknown asset ID or a port already used by another link stops the whole file. A link entered the other way round counts as unchanged.

### DHCP leases (dnsmasq)

Open **DHCP sync** in the application and upload a UTF-8 dnsmasq lease file (up to 256 KiB and 1,000 leases). The preview shows each lease beside the current IP, with a link to the matched device. Conflicts appear first with links to devices that already hold the requested IP. Approval updates existing addresses matched by MAC and skips expired leases, conflicting rows and unknown MACs. You need permission to view devices and change addresses. Previews expire after 10 minutes and must be repeated if the results change. Approved updates are recorded on the device timeline and in the audit log.

Both the web upload and the command expect Unix expiry timestamps in seconds, with `0` for an infinite lease. Files from dnsmasq builds that store lease durations (`HAVE_BROKEN_RTC`) are unsupported. When active rows disagree on the IP for a MAC or on the MAC for an IP, all conflicting rows are skipped.

```sh
python manage.py sync_dhcp_leases /var/lib/misc/dnsmasq.leases [--apply]
```

A known MAC with a new address updates that address. For an unknown MAC, a device whose asset ID or name equals the lease hostname is reported; with `--trust-hostnames` the address is added to it, if exactly one matches. A lease whose IP is recorded elsewhere (on another device, or, for an unknown MAC, on any record), or that repeats an IP or MAC of an earlier lease, is skipped and reported as a conflict.

### LLDP

```sh
lldpcli show neighbors -f keyvalue > neighbors.txt     # on the device itself
python manage.py sync_lldp_neighbors LAB-01 neighbors.txt [--apply]
```

`LAB-01` is the asset ID of the device the output came from. Neighbours are matched by `chassis.name` against asset IDs and names, and the cables are only written with `--trust-names`. Unmatched neighbours and conflicts with recorded cables are skipped and reported.

Hostnames, neighbour names and guest names are chosen by the devices themselves, so a device can pose as another one. That is why name matching for DHCP and LLDP is opt-in. Read the preview before using `--apply`.

### Proxmox VE

```sh
export YOURINFRA_PROXMOX_URL=https://pve.example.lan:8006
export YOURINFRA_PROXMOX_TOKEN='user@pve!tokenid=secret'
export YOURINFRA_PROXMOX_FINGERPRINT='<SHA-256 fingerprint of the host certificate>'
python manage.py sync_proxmox [--apply]
```

The fingerprint is required; get it with `openssl s_client -connect host:8006 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256`. Use a read-only token:

```sh
pveum user add yourinfra@pve
pveum acl modify / -user yourinfra@pve -role PVEAuditor
pveum user token add yourinfra@pve sync --privsep 1
pveum acl modify / -token 'yourinfra@pve!sync' -role PVEAuditor
```

Guests are matched by MAC address, then by the asset ID `PVE-<vmid>`, then by name. An unmatched guest becomes a new device. Addresses created this way have a MAC and no IP.

## Monitoring

Service state is not probed by YourInfra (the only active connections to your hosts are a network scan you ask the assistant for). It reads state from an external monitor that implements `GET <base>/api/status`:

```json
[
  {
    "monitor": {"id": 1, "enabled": true},
    "phase": "up",
    "current": {"timestamp": "2026-01-01T12:00:00Z", "up": true, "latency_ms": 12.5},
    "history": [{"timestamp": "2026-01-01T11:59:30Z", "up": true, "latency_ms": 11.0}]
  }
]
```

`phase` is `up`, `down`, `pending`, `recovering` or `unknown`; `current` may be `null`; `history` is optional. Samples older than 30 days are dropped; a sample more than five minutes in the future makes the sync fail.

Set `YOURINFRA_UPTIME_URL` (base address without `/api/status`) and, if needed, `YOURINFRA_UPTIME_TOKEN` (sent as a bearer token; use HTTPS). Link a monitor ID to a device with "Link monitor", then run:

```sh
python manage.py sync_uptime              # once
python manage.py sync_uptime --every 30   # keep running
```

If a sync fails, the last measurements stay and are marked as such.

### Monitoring YourInfra

Set `YOURINFRA_METRICS_TOKEN` to serve Prometheus metrics at `/metrics`, with that token as a bearer token; without it the path answers 404. They cover the counts of devices, racks, networks and addresses, devices with an expired warranty, linked monitors by state and the time of the last monitor read, audit entries by action, the size of the SQLite file, and assistant questions and network scans by outcome (`answered`, `stopped`, `busy`, `error`) with their duration.

```yaml
scrape_configs:
  - job_name: yourinfra
    scheme: https
    authorization:
      credentials: <YOURINFRA_METRICS_TOKEN>
    static_configs:
      - targets: [inventory.example.com]
```

`YOURINFRA_LOG_FORMAT=json` writes one JSON object per line, for Loki, Elasticsearch or another collector: the application's messages with `time`, `level`, `logger` and `message`, and gunicorn's request log with the client, method, path, status and duration. The default is plain text.

## Alerts

`notify_attention` prints the same reminders as the overview: expired or ending warranty, duplicate addresses, devices without a location and ports without a cable.

```sh
python manage.py notify_attention             # print the digest; no network calls
python manage.py notify_attention --send      # send it to every configured channel
```

Set `YOURINFRA_NTFY_URL` (and optionally `YOURINFRA_NTFY_TOKEN`) for ntfy: the digest is POSTed to that topic URL; use an HTTPS URL, because a token travels in a bearer header. For e-mail set `YOURINFRA_NOTIFY_EMAIL_TO` and the `YOURINFRA_SMTP_*` variables in the configuration table, with TLS or SSL. `YOURINFRA_PUBLIC_URL` adds links to the filtered device lists. Nothing is sent when there is nothing to report. The digest contains counts and, with that base address, links to your installation; choose a channel you trust. Run the command from cron or a systemd timer, for example daily.

## API

"API tokens" at the foot of the sidebar lists your tokens, revokes them and, with the permission "Can add API token" (`add_apitoken`), creates one after asking for your password. The token is shown once; only its hash is stored. An administrator can also issue one on the host:

```sh
python manage.py create_api_token <user> --name=<label>   # printed once, valid 365 days (--days, --no-expiry)
curl -H "Authorization: Token $API_KEY" http://127.0.0.1:8000/api/v1/devices/
```

A token has the permissions of its user and expires after the chosen time. A new password for the account revokes its tokens; other accounts' tokens are deleted in `/admin/`. Tokens do not ask for a second factor, so keep them like passwords.

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/token/` | User and permissions of the token |
| `GET /api/v1/devices/` (`?asset_id=`) | List devices |
| `POST /api/v1/devices/` | Create a device; `asset_id` and `name` required |
| `GET`, `PATCH /api/v1/devices/<asset_id>/` | Read or change a device |
| `POST /api/v1/devices/<asset_id>/addresses/` | Add an address: `ip`, `mac`, `role` |
| `GET`, `POST /api/v1/devices/<asset_id>/ports/` | List or add a port; `vlan` may be null |
| `GET`, `PATCH`, `DELETE /api/v1/ports/<id>/` | Read, change or remove a port |
| `GET`, `POST /api/v1/links/` | List or add a cable between two port IDs |
| `GET`, `DELETE /api/v1/links/<id>/` | Read or remove a cable |
| `GET`, `POST /api/v1/vlans/` | List or add a VLAN |
| `GET`, `PATCH`, `DELETE /api/v1/vlans/<id>/` | Read, rename or remove a VLAN; the number cannot change |
| `GET /api/v1/racks/`, `services/`, `subnets/` (and `<id>/`) | Read only; a network includes its reservations |

Reading devices needs `view_device`; creating, changing and adding addresses need `view_device` together with `add_device`, `change_device` or `add_address`. Setting `rack`, `start_u`, `height_u` or `face` also needs `view_rack`. Ports and cables use the same `view_device`, `view_networkport` and `view_networklink` combination as the application; VLANs need `view_device`, `view_subnet` and `view_vlan`. Removing a port that has a cable also needs `delete_networklink`.

Lists are paginated (`?page=`, 50 per page) as `{count, next, previous, results}`. A list refuses query parameters it does not know, and a `page` that is not a whole number from 1, with `400`. `PATCH` on a device, port or VLAN requires the `revision` from your last read and answers `409` if it is stale. Adding an IP held by another device answers `409` unless the body has `"allow_duplicate_ip": true`. A port name is unique on its device, ignoring case; a busy port or a VLAN in use answers `409`. Writable device fields: `asset_id` (only when creating), `name`, `vendor`, `model`, `serial`, `service_tag`, `location`, `rack` (ID), `start_u`, `height_u`, `face` (`front`, `rear`, `both`), `management_url` and `warranty_until` (`YYYY-MM-DD`); `rack` and `start_u` are set or cleared together. Notes are not part of the API. `next` and `previous` are relative URLs; ports can be filtered with `?vlan=`.

Every error is a JSON object with `detail`; a validation error names the field, as in `name: This field cannot be blank.` Unknown fields and wrong JSON types answer `400`; a missing token `401`; a missing permission `403`. Over the request limit the answer is `429` with `Retry-After`; a write that lost a race with another answers `409`, or `503` if the database stayed busy.

## Assistant

The assistant is a chat, on its own page or in a side panel opened from the header. Each account keeps its conversations (the questions and short answers, not the cards) until they are deleted, up to 20 of 20 turns each.

Without a model it understands `search <text>`, `status` and `move SRV-01 #1 U7` (`#1` is the rack ID). A move is saved only after approval.

### Connecting a model

Set it with the environment variables below, or as an administrator under **Assistant settings**, which also tests the connection. Saved settings override the environment until removed with "Use environment settings". **Load models** fills both model fields with drop-down lists from the server. OpenAI, DeepSeek and other services on the internet need "Allow an external service" ticked and an API key; no restart or change to Docker is needed. `YOURINFRA_ALLOW_CLOUD=0` in the environment forbids external services. The current password is asked for and then not again for 15 minutes, the key is stored encrypted and dropped when the provider or server address changes. The MAC vendor lookup is set in the environment only.

| `YOURINFRA_AI` | Server | `YOURINFRA_AI_URL` default | Token |
| --- | --- | --- | --- |
| `ollama` | Ollama, native API | `http://127.0.0.1:11434` | none |
| `vllm` | vLLM or another server with the OpenAI chat completions API | `http://127.0.0.1:8000` | `YOURINFRA_VLLM_TOKEN` |
| `openai` | api.openai.com only | fixed | `OPENAI_API_KEY`, and `YOURINFRA_ALLOW_CLOUD=1` |
| `deepseek` | api.deepseek.com only | fixed | `DEEPSEEK_API_KEY`, and `YOURINFRA_ALLOW_CLOUD=1` |

For your own server that speaks the OpenAI API, use `vllm`, not `openai`. `YOURINFRA_MODEL` is the name the server lists at `/v1/models`. For vLLM in `.env`:

```sh
YOURINFRA_AI=vllm
YOURINFRA_MODEL=Qwen/Qwen3-8B
# with or without /v1
YOURINFRA_AI_URL=http://host.docker.internal:8000
# the value of vllm serve --api-key, if one is set
YOURINFRA_VLLM_TOKEN=
YOURINFRA_AGENT=1
```

Inside a container `127.0.0.1` is the container itself. Use `host.docker.internal` for a server on the Docker host (the Compose files map it; with `docker run` on Linux add `--add-host=host.docker.internal:host-gateway`), and make the server listen on an address the container can reach. Then check the connection:

```sh
docker compose exec app python manage.py check_model
```

It sends one short request and prints the address used, or the reason for the failure with the server's answer. Where the internet is reached through a proxy, set `HTTPS_PROXY` (and `NO_PROXY` for local names): OpenAI and DeepSeek use it, an Ollama or vLLM server never does. YourInfra asks vLLM to skip the model's thinking step, and retries without the optional request fields if a server rejects them. The agent asks for up to 1500 tokens per step on top of its instructions and the records it reads, so give the model a context of at least 16k tokens.

Without the agent, the model turns the typed question into one of the commands above; only the question is sent to it, not inventory data.

### Agent

`YOURINFRA_AGENT=1` turns the assistant into a chat that works through tools. Ask a question, or paste what you have (`dmidecode -t system` output, `show version`, a label, an invoice line) and ask it to add or fill in a device:

```text
Add this server to rack A, it is 2U:
Manufacturer: Dell Inc.
Product Name: PowerEdge R740
Serial Number: 7XK2J93
iDRAC at 192.0.2.15, MAC 4c:d9:8f:00:11:22
```

![A card from the agent: a new device from pasted dmidecode output, with rack position and iDRAC address](docs/img/agent.png)

Drafts show the source text for model, serial, Service Tag and MAC when available. Model names must appear in the supplied text. When common labels in a photo transcription contain unreadable or conflicting values, the assistant flags those fields for review. Compare the transcription with the original label before saving.

The model can search devices, read one device (without its notes), list racks and the units where a device fits, list networks with their address counts and unrecorded addresses, and get the next asset ID for a prefix such as `SRV`. It cannot write. A new device, fields to fill in, an address, ports or a move come back as a card that you save or ignore:

- A card is checked like a row of the CSV import: it fills only empty fields of an existing device, and an IP held by another device needs a confirmation on the card.
- "Edit before saving" opens the device form with the card's values filled in, to correct an asset ID, a name or a field the model got wrong; the form saves as usual.
- Several devices at once, such as `arp -a` output or rows copied from a spreadsheet, come back as cards or as one card for the whole list. Devices whose MAC or IP is already recorded are left out and named on the card.
- A card belongs to your account and expires after 15 minutes. Saving is refused if the device changed in the meantime. Saved changes appear on the device timeline and in the audit log.
- Serial numbers, Service Tags, IP and MAC addresses, the address in a management URL, and the asset ID of a new device are accepted only if they appear in your text or in a tool result, as a whole word. A new asset ID may also continue a series that `next_asset_id` returned. A height other than 1U must be in your text, and a device is placed in a rack only if your text names that rack. IP and MAC addresses from your text that no card uses are listed under the answer, and so are proposals the application refused.
- Devices of a pasted list that come without asset IDs are numbered `DEV-…`; "Edit before saving" changes a single one.
- The model is offered only the tools your permissions allow.
- One question takes at most 10 steps and 90 seconds. Raise the time under Assistant settings (or `YOURINFRA_AGENT_TIME_LIMIT`) for a slow or reasoning model, up to 600 seconds. A reverse proxy needs a read timeout above that. The page counts the seconds while it waits.
- A question holds a worker of the application until it is answered, so an account asks one at a time and at most `YOURINFRA_AGENT_CONCURRENCY` (default 4) are answered at once; a question over that limit is refused with a message. Only one network scan runs at a time.

Your text, the last few questions and answers of the conversation, and the records the tools return are sent to the model. A local Ollama or vLLM keeps them on your network; an external service has to be allowed first. It was tested with `qwen3.5:4b` on Ollama, which takes 30 to 60 seconds for an example like the one above.

**Network scan.** Unless it is switched off in Assistant settings, or with `YOURINFRA_SCAN=0`, which also overrides saved settings, the composer offers "Scan the network" to accounts that may add devices. Tick it and ask, for example, "find new devices in 192.0.2.0/24". The network must be recorded under Networks, private and /24 or smaller. The application connects to TCP ports 22, 53, 80, 443, 445, 3389, 8006 and 9100 of each address; hosts that answer and are not recorded come back as one card with asset IDs `NET-…`, named from reverse DNS or by their IP. Nothing is saved until you press Save. From a container on a bridge network there are no MAC addresses, and a host that drops all of these connections is missed; when the application runs on the LAN itself (host networking on Linux, or without Docker, also on macOS) the ARP table supplies both. Scan only networks you are allowed to.

Every recorded network is scanned unless its settings under Networks say otherwise: **Hosts, open ports and services** (the default), **Hosts and open ports**, or **Do not scan**, with addresses to leave out and a slow mode. Services are named with [Nerva](https://github.com/praetorian-inc/nerva) (Apache-2.0), which the image builds from its source, without root, from the SSH banner, web server header, page title or protocol, and for ports it leaves unnamed from a web or RTSP request of its own and the TLS certificate (a name ending in `?` is a guess from the port number); they are saved in the notes of the devices on the card. Nerva has half the answer time limit; an unidentified port is listed by its number. Port 9100 is not probed, so that printers do not print. Without Docker, put `nerva` on the `PATH`. MAC addresses do not cross a router, so each VLAN needs an ARP source of its own.

**ARP tables of other hosts.** A host knows only the neighbours of its own segment. To add MAC addresses, silent hosts and other VLANs, name sources under Assistant settings (or `YOURINFRA_ARP_HOSTS`), one `user@host[:port]` each; a scan reads `ip neigh` or `arp` there over SSH (Linux, macOS, BSD or Windows). It reads them after its probes, so a router between the application and a VLAN has looked up every address in use there. Use a key made for this and limit it on each source, in `authorized_keys`:

```text
restrict,command="ip neigh show" ssh-ed25519 AAAA... yourinfra
```

On macOS and BSD the command is `arp -an`, on Windows `arp -a`. Mount the private key into the container, readable by user 1000 only, and point `YOURINFRA_SSH_KEY` at it (`volumes: ["./arp_key:/keys/arp:ro"]`). A source is trusted when first met; its key is kept in `known_hosts` beside the database and a different key is refused. After a reinstall or a replaced machine, **Forget host key** in Assistant settings accepts the new one. For a host whose address changes, write its asset ID instead (`inventory@LAB-01`): the address is taken from the inventory and the key stays with the device.

A scan also reports what moved: a recorded MAC answering at another IP, and another MAC at a recorded IP. It does not change stored addresses. Routers without a Unix shell, such as RouterOS, are not supported.

**Photos.** With `YOURINFRA_VISION_MODEL` set to a model that reads images (`qwen3.5:4b` does), the composer takes a photo of a rating plate, a label or a screen; on a phone it opens the camera. The browser shrinks the photo to at most 1600 pixels, the model transcribes its text, and the transcription goes to the agent like pasted text. It is shown with the answer, so that you can compare it with the card. JPEG, PNG and WebP up to 900 KiB are accepted.

**MAC vendors.** With `YOURINFRA_MAC_LOOKUP=1` the composer offers "Look up vendors of the MAC addresses online". When you tick it, for that question only, the application sends the first half of each MAC address in your text (at most ten) to `api.macvendors.com` before the model starts, and gives the vendors to the model. Locally administered addresses, such as the random ones phones use, are not sent. Answers are cached for 30 days. The model itself never reaches the internet.

With a local Ollama (`127.0.0.1` or `::1`), `YOURINFRA_AGENT=1` also enables read-only diagnostics of one device, for example "What happened on SRV-01 over the last hour?".

## Remote sessions

A device with an IP address has a **Connect** panel on its page. The `ssh://` link and the `.rdp` file open in the programs of your computer, with the login you type there; the browser remembers it, the server does not. The export page also offers a connection list for mRemoteNG.

For SSH, RDP and VNC inside the browser, run [Apache Guacamole](https://guacamole.apache.org/) next to YourInfra. In `.env`:

```sh
YOURINFRA_GUACAMOLE_KEY=    # openssl rand -hex 16
YOURINFRA_GUACAMOLE_URL=http://127.0.0.1:8080/guacamole    # as the browser reaches it
```

```sh
docker compose --profile remote up -d
```

Accounts need the permission "Can open a remote session to a device" (administrators have it). YourInfra sends Guacamole one encrypted connection that is valid for a minute; Guacamole asks for the device login. An RDP certificate is trusted when first met, so that the self-signed one of Windows works; Guacamole does not verify SSH host keys. Anyone who knows the key can open a session to any address Guacamole reaches, so keep it like a password, and put HTTPS in front of both before opening them beyond this computer.

## Configuration

| Variable | Meaning |
| --- | --- |
| `YOURINFRA_SECRET_KEY` | At least 32 characters; required unless `YOURINFRA_DEBUG=1` |
| `YOURINFRA_HOSTS` | Allowed host names, comma separated. Default `localhost,127.0.0.1,[::1]` |
| `YOURINFRA_HTTPS` | `1` behind TLS |
| `YOURINFRA_HSTS_SUBDOMAINS`, `YOURINFRA_HSTS_PRELOAD` | `1` to include subdomains or request preload |
| `YOURINFRA_TRUSTED_PROXIES` | Proxy addresses or networks whose `X-Forwarded-For` is believed, comma separated |
| `YOURINFRA_BIND` | Compose only: address the port is published on. Default `127.0.0.1` |
| `YOURINFRA_REQUIRE_2FA` | `1` makes every account set up two-factor sign-in before using the application |
| `YOURINFRA_RATE_LIMIT` | Requests per minute from one address. Default 600, `0` turns it off |
| `YOURINFRA_API_RATE_LIMIT` | API requests per minute for one account. Default 120 |
| `YOURINFRA_ASSISTANT_RATE_LIMIT` | Assistant questions per minute for one account. Default 20 |
| `YOURINFRA_BACKUP_PASSPHRASE` | Passphrase for `backup_db`, `encrypt_backup` and `decrypt_backup` |
| `YOURINFRA_DEBUG` | `1` for local development only |
| `YOURINFRA_DB` | SQLite file (container: `/data/yourinfra.sqlite3`) |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Use PostgreSQL |
| `YOURINFRA_CACHE_DIR` | Sign-in and request counters (container: `/data/cache`) |
| `YOURINFRA_STATIC_ROOT` | `collectstatic` target |
| `YOURINFRA_UPTIME_URL`, `YOURINFRA_UPTIME_TOKEN` | External monitor |
| `YOURINFRA_PROXMOX_URL`, `YOURINFRA_PROXMOX_TOKEN`, `YOURINFRA_PROXMOX_FINGERPRINT` | `sync_proxmox` |
| `YOURINFRA_NTFY_URL`, `YOURINFRA_NTFY_TOKEN` | `notify_attention` over ntfy |
| `YOURINFRA_NOTIFY_EMAIL_TO`, `YOURINFRA_NOTIFY_FROM` | `notify_attention` by e-mail (comma separated recipients) |
| `YOURINFRA_SMTP_HOST`, `YOURINFRA_SMTP_PORT`, `YOURINFRA_SMTP_USER`, `YOURINFRA_SMTP_PASSWORD`, `YOURINFRA_SMTP_TLS`, `YOURINFRA_SMTP_SSL` | SMTP for the digest; set TLS or SSL, not both |
| `YOURINFRA_PUBLIC_URL` | Base address used in digest links and in the QR codes of labels and field cards |
| `YOURINFRA_AI`, `YOURINFRA_MODEL`, `YOURINFRA_AI_URL`, `YOURINFRA_VLLM_TOKEN`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`, `YOURINFRA_ALLOW_CLOUD`, `YOURINFRA_AGENT`, `YOURINFRA_SCAN` | Assistant, see "Connecting a model" |
| `YOURINFRA_VISION_MODEL` | Model that reads photos for the agent, on the same provider |
| `YOURINFRA_MAC_LOOKUP` | `1` offers an online lookup of MAC vendors, per question |
| `YOURINFRA_ARP_HOSTS`, `YOURINFRA_SSH_KEY`, `YOURINFRA_SSH_KNOWN_HOSTS` | Hosts whose ARP tables a scan reads, see "Network scan" |
| `YOURINFRA_GUACAMOLE_URL`, `YOURINFRA_GUACAMOLE_KEY` | Sessions in the browser, see "Remote sessions" |
| `YOURINFRA_AGENT_TIME_LIMIT` | Seconds for one assistant question, 30 to 600. Default 90 |
| `YOURINFRA_AGENT_CONCURRENCY` | Model questions answered at once, all accounts together. Default 4, `0` for no limit |
| `YOURINFRA_SECRET_KEY_FALLBACKS` | Earlier secret keys while changing it, comma separated, see "Changing the secret key" |
| `YOURINFRA_SSO_ISSUER`, `YOURINFRA_SSO_CLIENT_ID`, `YOURINFRA_SSO_CLIENT_SECRET`, `YOURINFRA_SSO_LABEL`, `YOURINFRA_SSO_SCOPES`, `YOURINFRA_SSO_USERNAME_CLAIM`, `YOURINFRA_SSO_GROUPS_CLAIM`, `YOURINFRA_SSO_ADMIN_GROUP`, `YOURINFRA_SSO_NEW_ACCOUNTS`, `YOURINFRA_SSO_PASSWORDS` | Single sign-on, see "Single sign-on" |
| `YOURINFRA_METRICS_TOKEN` | Bearer token for `/metrics`; unset, the path answers 404 |
| `YOURINFRA_LOG_FORMAT` | `text` (default) or `json` |
| `YOURINFRA_AUDIT_RETENTION_DAYS` | `housekeeping` removes audit entries older than this. Default `0`, keep all |
| `HTTPS_PROXY`, `NO_PROXY` | Proxy for services on the internet only, see "Connecting a model" |
| `SSL_CERT_FILE` | PEM file with your own CA, trusted besides the public ones; see "Without internet access" |

## Accounts and sign-in

Accounts and their permissions are edited under `/accounts/` with the matching `auth.*_user` permission. An administrator can manage everything. Anyone else can give out only permissions they hold, and can manage only accounts that hold nothing they lack and are not staff or administrators. The last active administrator cannot be disabled or removed, you cannot disable or remove yourself, and your own password is changed under "Change password". Account management itself (`auth.view_user`, `add_user`, `change_user`, `delete_user`) can be granted on the same page. A new password set by a manager also lifts a sign-in lockout of the account, and the audit log says what an account edit changed (enabled, disabled, new password, permissions, details). Each account manages its own API tokens; disabling an account stops its tokens immediately. Everyone changes their own password under "Change password".

The audit log at `/audit/` is read-only and needs `view_auditentry`.

`/login/` is the only sign-in page. Failed attempts block further ones for 30 s, doubling up to 15 minutes, after:

- 5 for one account from one address,
- 20 from one address, across accounts,
- 20 for one account, across addresses. Someone who knows an account name can therefore lock it out for a while.

Sign-ins, failures and blocked attempts are logged with the account and address.

### Single sign-on

YourInfra can sign people in through an OpenID Connect provider such as Keycloak, Microsoft Entra ID, Authentik or Google. Register a confidential client there with the redirect address `https://<your host>/login/sso/callback/`, then set:

```sh
YOURINFRA_SSO_ISSUER=https://id.example.com/realms/it   # the issuer, without /.well-known/openid-configuration
YOURINFRA_SSO_CLIENT_ID=yourinfra
YOURINFRA_SSO_CLIENT_SECRET=...
YOURINFRA_SSO_LABEL=Keycloak                            # the button reads "Sign in with Keycloak"
```

The sign-in uses the authorization code flow with PKCE, a state and a nonce. The ID token is taken from the provider's token endpoint over verified HTTPS, and its issuer, audience, expiry and nonce are checked.

- **Which account.** The first sign-in links the provider's identity (its `sub`) to the account whose user name equals `preferred_username`, ignoring case; later ones follow that link, also after a rename at the provider. `YOURINFRA_SSO_USERNAME_CLAIM` names another claim, such as `email` or `upn`. Choose one that users cannot change themselves, because it decides which existing account they get.
- **New people.** By default someone without an account is refused. `YOURINFRA_SSO_NEW_ACCOUNTS=viewer` creates the account with only the "view" permissions (not the audit log); give it more under Accounts.
- **Administrators.** With `YOURINFRA_SSO_ADMIN_GROUP=yourinfra-admins`, membership in that group (claim `groups`, or `YOURINFRA_SSO_GROUPS_CLAIM`) makes the account an administrator at each sign-in, and its absence takes that away. The claim may also come from the userinfo endpoint.
- **Passwords.** `YOURINFRA_SSO_PASSWORDS=off` leaves password sign-in to administrators only, for when the provider is down. Accounts created through the provider have no password.
- **Second factor.** A session opened through the provider is not asked for the local authenticator, and `YOURINFRA_REQUIRE_2FA` does not apply to it: require the second factor at the provider. Pages that ask for the current password send an account without one to the provider to sign in again instead.
- Signing out ends the session in YourInfra, not at the provider.

### Two-factor sign-in

"Two-factor sign-in" at the foot of the sidebar sets up an authenticator app (TOTP) and shows ten recovery codes, each usable once. From then on the password alone does not open a session, and sessions opened earlier end. Five wrong codes, or five wrong current passwords on the pages that ask for it, block further attempts in the same way as failed sign-ins.

Set `YOURINFRA_REQUIRE_2FA=1` to require it for every account. For a lost authenticator without recovery codes an account manager can turn it off on the account's page, or on the host:

```sh
docker compose exec app python manage.py reset_2fa <user>
```

### Request limits

Besides sign-ins, requests are limited per client address, per API account and per assistant user (see the configuration table), and an address that sends 20 refused API tokens in five minutes is blocked for the rest of that time. Behind a proxy set `YOURINFRA_TRUSTED_PROXIES`, or all users share one address limit.

## Development

`requirements.in` holds version ranges; `requirements.txt` is generated from it, pins exact versions with hashes and is what the image and CI install. After changing the ranges run `make lock`, which recomputes it on Python 3.11 in a container (needs Docker), and commit the result. CI fails when the two files disagree. Dependabot recognises this pip-compile layout and should update both files in its pip pull requests; if the `lock` job fails on one, run `make lock` on the PR branch and push.

```sh
YOURINFRA_DEBUG=1 python manage.py test
YOURINFRA_DEBUG=1 python manage.py check
YOURINFRA_DEBUG=1 python manage.py makemigrations --check --dry-run
```

Work happens on `dev` and is merged into `main`. CI runs on pushes to `main` and on pull requests: tests on SQLite and PostgreSQL, a package audit, and a Docker build with an image scan and a health check. A `v*` tag on `main` whose version matches the manual and the Compose example also publishes the image to Docker Hub and creates a GitHub release with the manual.

## License

MIT, see [`LICENSE`](LICENSE).
