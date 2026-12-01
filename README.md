# YourInfra

A self-hosted inventory of devices, racks and IP addresses. Services linked to devices can show their latest state and measurement history from an external monitor (see [Monitoring](#monitoring)).

It runs two ways: as a Docker image (including from Docker Hub, once you publish your own) or without Docker, straight from a clone of the repository. Both run the same code; only the startup differs.

## Running locally

In the project directory:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export YOURINFRA_DEBUG=1
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8000
```

Open <http://127.0.0.1:8000/>. Devices, addresses, racks, ports, cables, monitored services, VLANs and networks are managed in the application; use `/admin/` for operator accounts and for deleting devices or racks. An operator does not need `staff` status: read permissions for devices, racks and services are granted individually. Importing requires permission to view and add devices and to add addresses. Filling in existing devices also requires permission to change them. Approving a move requires permission to view and change devices and to view racks.

## Working with the inventory

- **Devices** (`/devices/`) lists every device with filters for text, location, rack, placement, vendor, warranty and addresses, plus sorting. Filters live in the URL, so a filtered view can be bookmarked or shared.
- **Add and edit.** "Add device" and "Edit device" handle the record and its IP and MAC addresses on one form, including rack position checks. Edits are recorded in the device timeline. If the device or its addresses changed after you opened the form (another operator, a sync, the API), nothing is saved and you are asked to reload. An IP already recorded on another device stops the first save, names the holder and offers "Save anyway": the same address can be correct in separate private networks or as a virtual IP. The CSV import preview flags such addresses and asks for the same confirmation.
- **Search** (Ctrl K or Cmd K, or `/search/`) finds devices by name, asset ID, serial, Service Tag, full or partial IP or MAC address, as well as racks and networks. A complete IP shows the exact match separately from addresses that merely start with it; a fragment such as `192.0.2.` matches the start of addresses. In the device list a complete IP shows only exact holders, with a link to the longer addresses.
- **Quick edit.** Every device list row and search result has an Edit action (Ctrl/Cmd Enter in quick search). Saving from a filtered list returns to that list.
- **Racks** (`/racks/`) shows free space per rack. Add and edit racks there; click a free unit in a rack view to add a device with the position filled in. A rack cannot be made shorter than its highest mounted device.
- **Ports, cables and services** are edited from the device page ("Ports and links" and "Services").

These screens follow Django permissions: adding or changing devices needs `add_device` or `change_device`; addresses need `add_address`, `change_address` or `delete_address`; choosing or viewing racks needs `view_rack`, editing them `add_rack` or `change_rack`. Ports, links and services use the matching `add_`, `change_` and `delete_` permissions of `networkport`, `networklink` and `service`; choosing a VLAN needs `view_vlan`.

## Running in Docker

The quickest start, with no Python installation:

```sh
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # paste the output into .env as YOURINFRA_SECRET_KEY
docker compose up -d --build
docker compose exec app python manage.py createsuperuser
```

Open <http://127.0.0.1:8000/>. Data persists in the `yourinfra-data` named volume (a SQLite file); `docker compose down` does not remove the volume. You can also build and run the image without compose:

```sh
docker build -t yourinfra .
docker run -d -p 8000:8000 \
  -e YOURINFRA_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')" \
  -v yourinfra-data:/data \
  yourinfra
```

The container migrates the database on startup, serves through `gunicorn` and delivers static files with WhiteNoise, so no separate Nginx is needed. It speaks plain HTTP by default, so that signing in works right away on a local network without a certificate. If you put it behind a TLS reverse proxy (Caddy, Traefik, nginx and so on), set `YOURINFRA_HTTPS=1`: session and CSRF cookies then require HTTPS, and the app trusts the proxy's `X-Forwarded-Proto` header. `/healthz/` is a public, stateless endpoint for the Docker `healthcheck`, Kubernetes or your monitoring; it returns `200 ok` without signing in.

To publish your own image on Docker Hub: `docker build -t yourname/yourinfra:latest . && docker push yourname/yourinfra:latest`. Anyone can then run it with the `docker run` command above, replacing `yourinfra` with `yourname/yourinfra:latest`, without cloning the repository.

The default database is SQLite in the volume. For PostgreSQL set `POSTGRES_HOST`, `POSTGRES_DB`, `POSTGRES_USER` and `POSTGRES_PASSWORD` (an example `db` service, disabled by default, is in `docker-compose.yml`). The full test suite and a real sign-in over HTTP have been verified against a real PostgreSQL 16.

## Monitoring

Monitoring is optional. YourInfra does not probe anything itself: it reads state from `uptime-mini`, a separate service that is not part of this repository. Any server that implements the endpoint below can take its place.

`GET <base>/api/status` returns a JSON list with one entry per monitor:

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

`phase` is one of `up`, `down`, `pending`, `recovering` or `unknown`. `current` may be `null` if nothing has been measured yet, and `history` is optional. Samples older than 30 days are discarded. If a token is configured, it is sent as `Authorization: Bearer <token>`.

On a device page, choose "Link monitor", enter the monitor ID and set its check interval. The ID cannot be changed later, because stored measurements belong to it; remove the service and link another. `YOURINFRA_UPTIME_URL` is the base address, without `/api/status`. If the API requires authentication, pass the token to the process in `YOURINFRA_UPTIME_TOKEN`.

```sh
python manage.py sync_uptime            # once
python manage.py sync_uptime --every 30 # repeat every 30 seconds in a separate process
```

A sync error means you are looking at earlier measurements. Views list failures before healthy services. The `/availability/` panel filters by location, device and service state. From the table you can go to the measurement history on the device page.

## Network topology

On a device's "Ports and links" tab, add a port and optionally choose the device and port it is cabled to; a remote port that does not exist yet is created. A port can have only one recorded link.

With permission to view devices, ports and links, the device page shows a "Ports and links" page: the list of ports, what each is connected to, and (with permission to view services) the state of services on direct neighbours. A recorded cable does not confirm the direction of traffic or the existence of a backup path. Treat it as a lead to check before unplugging equipment, not as proof of a dependency.

Bulk entry of cabling from CSV (UTF-8, columns `asset_a,port_a,asset_b,port_b`):

```sh
python manage.py import_links links.csv            # preview, writes nothing
python manage.py import_links links.csv --apply    # writes
```

The order of the two ends in a row does not matter: the same cable entered the other way round is reported as "unchanged". A port already taken by another link, or an unknown asset ID, stops the whole file without writing anything, in preview mode too.

## IPAM: networks and VLANs

On the "Networks" page, add a VLAN (number 1–4094 and a name), then a network (CIDR, which must be a network address such as `192.0.2.0/24`, not `192.0.2.5/24`) with an optional VLAN. The number of an existing VLAN cannot be changed, and a VLAN used by a network or port cannot be removed. Removing a network keeps the addresses on their devices. A network port can be given an access VLAN, shown on the "Ports and links" page.

Each network shows its first free address, with a shortcut to add a device that uses it; the device form can fill a free address from any network. Free means only "not recorded in the inventory": the network and IPv4 broadcast addresses are skipped, but DHCP ranges, gateways and undocumented hosts are not known, so check before using it. These screens need `view_device`, `view_subnet` and the matching `add_`, `change_` or `delete_` permission of `subnet` or `vlan`; VLANs also need `view_vlan`.

The `/ipam/` page (permission `infra.view_subnet`) lists every defined network with the number of used and free addresses and an expandable list of used addresses linking to their devices. Usage counts the addresses already recorded in the inventory (`Address`) that fall inside the CIDR; you do not assign addresses to networks by hand. Free and used counts cover the whole CIDR range, including the network and broadcast addresses.

## Discovery from DHCP

Sync IP addresses from a DHCP lease file in dnsmasq format (`<expiry_time> <mac> <ip> <hostname-or-*> <client-id-or-*>`, one lease per line):

```sh
python manage.py sync_dhcp_leases /var/lib/misc/dnsmasq.leases            # preview, writes nothing
python manage.py sync_dhcp_leases /var/lib/misc/dnsmasq.leases --apply    # writes
```

Matching works by MAC address first: if the MAC is known from an earlier sync and its IP has changed (for example a DHCP phone renewed its lease in another subnet), the IP is updated and the change is recorded in the device timeline. For an unknown MAC, the hostname is matched against asset IDs and device names; if exactly one device matches, a new address with the role `dhcp` is added. A lease with no match is skipped and reported as "unmatched": it creates no device and does not stop the other rows. A lease whose IP is already recorded on another device stops the whole file without writing anything, because that is a real conflict to check by hand.

## Discovery from LLDP

Discover actual network links from captured output of `lldpcli show neighbors -f keyvalue` (from the `lldpd` package, common on Linux and many switches). On the device you want to record, run:

```sh
lldpcli show neighbors -f keyvalue > neighbors.txt
```

Then copy the file over and import it, giving the asset ID of THAT device (the one the output was captured on):

```sh
python manage.py sync_lldp_neighbors LAB-01 neighbors.txt            # preview, writes nothing
python manage.py sync_lldp_neighbors LAB-01 neighbors.txt --apply    # writes
```

For each local interface with a neighbour in the file, the command reads the reported neighbour name (`chassis.name`) and port (`port.descr`), matches the neighbour by asset ID or device name and records the link exactly like `import_links` does (see "Network topology" above: same conflict detection, same idempotence regardless of direction). An unrecognised neighbour (not yet in the inventory) is skipped and reported without stopping the other interfaces. An unknown LOCAL device (wrong asset ID in the command) stops the whole import before anything is written.

## Discovery from Proxmox VE

Discover virtual machines, LXC containers and their MAC addresses in a Proxmox VE cluster through its REST API (read-only):

```sh
export YOURINFRA_PROXMOX_URL=https://pve.example.lan:8006
export YOURINFRA_PROXMOX_TOKEN='user@pve!tokenid=secret'
export YOURINFRA_PROXMOX_FINGERPRINT='SHA-256 fingerprint of the host certificate, e.g. from: openssl s_client -connect host:8006 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256'
python manage.py sync_proxmox            # preview, writes nothing
python manage.py sync_proxmox --apply    # writes
```

Create a dedicated read-only token instead of using `root@pam`: `pveum user add yourinfra@pve`, `pveum acl modify / -user yourinfra@pve -role PVEAuditor`, `pveum user token add yourinfra@pve sync --privsep 1`, and then `pveum acl modify / -token 'yourinfra@pve!sync' -role PVEAuditor` (a token with `privsep 1` has no permissions until it gets its own ACL). The Proxmox certificate is usually self-signed, so `YOURINFRA_PROXMOX_FINGERPRINT` is required and compared with the SHA-256 fingerprint actually presented on connection. Without it the command refuses to connect, and there is no option to turn certificate verification off.

For each machine or container, the MAC address from its network configuration is the only reliable identifier (Proxmox does not know a guest's IP without the guest agent, which may not be present). `Address` records created by the Proxmox sync therefore have a MAC and an empty IP until something fills it in, such as `sync_dhcp_leases` for the same MAC. Matching against the inventory tries a known MAC first (this survives renaming the machine in Proxmox), then the `PVE-<vmid>` asset ID from an earlier sync, and finally the machine name against existing devices. If none of these match, Proxmox is the only and authoritative source that the machine exists, so unlike DHCP and LLDP (which only report unrecognised entries and never create devices), `sync_proxmox` creates a new device with the asset ID `PVE-<vmid>`, the machine name and a note with its node, type and state. A new MAC on an already matched device is recorded in its timeline.

## Timeline

The device page links to a "Timeline" (`/devices/<id>/timeline/`), available with permission to view devices. It merges into one chronological list: moves made through the assistant, fields filled in by CSV import, IP address changes from the DHCP sync (who changed what and when, with old and new values), and "up" ↔ "down" service transitions found in the measurement history (only real state changes, not every measurement). Service transitions also require permission to view services; without it only inventory changes are shown.

## Field card

The device form has two further fields: a management address (iDRAC/iLO/IPMI, an ordinary URL) and a warranty end date. The "Field card" link on the device page (`/devices/<id>/card/`) shows a compact view for printing or reading on a phone in the server room: identifiers, the out-of-band management link, warranty status (clearly marked "Warranty expired" once the date has passed) and a QR code pointing back to the device page in YourInfra, so scanning it on site opens the right record.

## Assistant and import

- Without a model: `search ABC1234`, `status`, `move LAB-01 #1 U7` (`#1` is the rack ID). A move is saved only after you approve it.
- To enable a model, set `YOURINFRA_AI` (`ollama`, `vllm` or `openai`) and `YOURINFRA_MODEL`. For Ollama and vLLM, the optional `YOURINFRA_AI_URL` overrides the default local base address, and `YOURINFRA_VLLM_TOKEN` sets vLLM authentication. OpenAI requires an explicit `YOURINFRA_ALLOW_CLOUD=1` and `OPENAI_API_KEY`.
- A question typed into the form may be sent to the chosen model. Do not enter passwords or tokens. The application runs searches and checks permissions locally, without passing inventory results to the model.
- Set `YOURINFRA_AGENT=1`, `YOURINFRA_AI=ollama` and `YOURINFRA_MODEL` to enable the "Local diagnostics" option. This mode requires a local Ollama on `127.0.0.1` or `::1` and permission to view devices and services. Example: "What happened on LAB-01 over the last hour?". The model picks the identifier and time window (1 to 168 hours); YourInfra combines the inventory record, current state and stored measurements. Inventory data is not sent to the model. This mode runs no checks and changes no records.
- CSV import (UTF-8, commas or semicolons) requires the columns `asset_id,name`. It also accepts `vendor,model,serial,service_tag,location,ip,role`. A filled-in template with a column reference is in [`examples/`](examples/README.md); the import page offers it as a download. Rows are matched by asset ID, serial number or Service Tag. The preview shows new devices and fields to be filled in; stored fields and roles of existing addresses are never overwritten. Conflicting identifiers stop the import. If matching or data changes after the preview, you need a new preview. Every field filled in on an existing device is recorded in its timeline.

After opening a report you can choose "Ask about this window" and type, for example, "And over the last day?" without repeating the identifier. A report ties the follow-up to the same device and current session for 15 minutes. If the record has changed, start a new diagnostic.

## API

`/api/v1/` is a REST API for automation and external agents, independent of the browser session. Authentication uses an `Authorization` header whose value is the word `Token`, a space, and a key generated with the command below. A token is tied to an existing account and its permissions (it grants nothing beyond what the account already has in `/admin/`).

```sh
python manage.py create_api_token username --name=my-agent   # prints the token ONCE; it cannot be recovered later
curl -H "Authorization: Token $API_KEY" http://127.0.0.1:8000/api/v1/devices/
```

Resources: `devices/` (filter `?asset_id=`, details at `/api/v1/devices/<asset_id>/`), `racks/`, `services/` (the `state` field is the computed state, not the raw phase) and `subnets/`. Each list is paginated (`?page=`, 50 per page, in the form `{count, next, previous, results}`). `/api/v1/token/` returns the username and permission list for the current token, so an agent can check what it may do before trying. A missing or invalid token gives `401`, a token without permission for the resource gives `403`, and an unknown identifier gives `404`. Asset IDs may contain slashes (`/api/v1/devices/IT/2026/001/`).

Writing (JSON request body, `Content-Type: application/json` header): `POST /api/v1/devices/` creates a device (requires `asset_id`). `PATCH /api/v1/devices/<asset_id>/` changes the given fields and requires the `revision` field from your last read of that device; a value that differs from the database (someone else saved in the meantime) returns `409` instead of silently overwriting. Every change is recorded in the device timeline with the token's user as its author. `POST /api/v1/devices/<asset_id>/addresses/` adds an address (fields `ip`, `mac`, `role`). If the IP is already recorded on another device the answer is `409` and nothing is written; repeat the request with `"allow_duplicate_ip": true` to record it anyway. An unknown field, or a value of the wrong JSON type, gives `400`: numbers such as `rack`, `start_u`, `height_u` and `revision` must be sent as numbers, not strings. An asset ID cannot end with `/addresses`.

## Sign-in protection and error pages

There is one sign-in page, `/login/` (`/admin/login/` redirects to it). It counts failed attempts per IP address in a file-based cache in `/data/cache` (shared by all `gunicorn` workers, unlike the default per-process memory cache). After 5 failures it blocks further sign-ins (even with the correct password) for a period that doubles with each new lockout from that address, from 30 s up to 15 minutes. A successful sign-in clears the counter. The address is the one that connects to the app, so behind a reverse proxy all users share one counter. Outside Docker, the cache directory is set with `YOURINFRA_CACHE_DIR` (default `var/cache/` in the project directory).

404, 403 (including an invalid CSRF token) and 500 errors have their own pages matching the rest of the application. They appear only when `YOURINFRA_DEBUG` is unset (which is always the case in the Docker container).

## Local checks

```sh
YOURINFRA_DEBUG=1 python manage.py test
YOURINFRA_DEBUG=1 python manage.py check
YOURINFRA_DEBUG=1 python manage.py makemigrations --check --dry-run
```

`YOURINFRA_DEBUG=1` and `runserver` are meant only for local use on the loopback address.

Every push to `main` and every pull request runs CI (`.github/workflows/ci.yml`): the full test suite on SQLite, the full test suite on a real PostgreSQL service container, and a Docker image build with an HTTP test (`/healthz/`) against the running container.

## Environment variables (outside Docker)

| Variable | Meaning |
| --- | --- |
| `YOURINFRA_SECRET_KEY` | Required when `YOURINFRA_DEBUG` is unset. |
| `YOURINFRA_HOSTS` | Allowed host names, comma-separated. Default `localhost,127.0.0.1,[::1]`. |
| `YOURINFRA_HTTPS` | `1` if the app runs behind TLS (directly or through a reverse proxy that sets `X-Forwarded-Proto`). Enables secure session and CSRF cookies. Leave unset for plain HTTP. |
| `YOURINFRA_DB` | Path to the SQLite file. In the container it defaults to `/data/yourinfra.sqlite3`. |
| `POSTGRES_HOST`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT` | Set `POSTGRES_HOST` to use PostgreSQL instead of SQLite. |
| `YOURINFRA_STATIC_ROOT` | Target directory for `collectstatic`. Default `staticfiles/` in the project directory. |
| `YOURINFRA_CACHE_DIR` | Cache directory (sign-in throttling). In the container it defaults to `/data/cache`, elsewhere `var/cache/` in the project directory. |
| `YOURINFRA_PROXMOX_URL`, `YOURINFRA_PROXMOX_TOKEN`, `YOURINFRA_PROXMOX_FINGERPRINT` | For `sync_proxmox`; see "Discovery from Proxmox VE" above. |

## License

MIT; see [`LICENSE`](LICENSE).
