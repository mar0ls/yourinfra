# Threat model

Scope: the application run from its Docker image on a home or small-office network. Analysis at commit `9aa4957` on 2026-12-01; the status column describes release 0.0.1 as of 2026-12-02. Method: STRIDE over the data flows below, code review, and probes against a throwaway database and container.

Not covered: Django, gunicorn and database internals, the host, a reverse proxy, load testing, operating system packages in the image, and review by anyone other than the authors.

## What is worth protecting

| Asset | Why |
| --- | --- |
| Inventory: IPs, MACs, serials, management URLs, cabling, notes | A map of the network for an intruder |
| Passwords, sessions, API tokens, `YOURINFRA_SECRET_KEY` | Access to everything above |
| Monitor, Proxmox and model provider tokens | Access to other systems |
| Correctness of the inventory and of service states | Decisions such as what to unplug rely on them |
| History of changes | Finding out who changed what |

## Data flows and trust boundaries

```mermaid
flowchart LR
  subgraph lan[Network, untrusted]
    browser[Operator browser]
    client[API client]
    device[Any device on the LAN]
  end
  subgraph host[Container host]
    app[YourInfra: gunicorn, Django]
    db[(SQLite volume or PostgreSQL)]
    cli[Management commands]
  end
  monitor[External monitor]
  pve[Proxmox VE]
  model[Model provider, optional]
  browser -- HTTP or HTTPS, session --> app
  client -- HTTP or HTTPS, token --> app
  app --> db
  cli --> db
  monitor -- states and samples --> cli
  pve -- guests and MACs --> cli
  device -- lease hostname, LLDP name --> cli
  app -- typed question --> model
```

Actors: an anonymous host on the network, an operator with limited permissions, an administrator, a token holder, a hostile LAN device, a compromised upstream service, and someone with access to the host or its volume.

## Controls that held in testing

- Every application page and API path (not Django administration) was requested with GET and POST, anonymously and as a user without permissions (186 requests after the fixes). Only the sign-in page, health check and API index answered anonymously; the user without permissions also got the search page, whose results are filtered by permission, the static import template and their own password page. No device or port was created or removed.
- CSRF is enforced on session requests; the API ignores session cookies.
- Markup stored in names, notes, vendor and rack fields and typed into search was escaped on the pages checked.
- External `next` targets are ignored; a foreign `Host` header gets 400; `javascript:` management URLs are rejected.
- Disabled users' tokens are refused. Only token hashes are stored.
- A wrong Proxmox certificate fingerprint aborts before any byte, including the token, is sent. Outbound requests ignore proxies and redirects and limit response size.
- The container runs as an unprivileged user that cannot write to the application directory. The database and source files are not served.
- `pip-audit` reported no known vulnerabilities for the locked Python packages. A Trivy scan of the image found no critical findings and no high ones with an available fix; 53 high findings in Debian packages had no fix on 2026-12-02.
- Every page was opened in a browser under the content security policy; no application code was blocked.
- By design: the assistant accepts only four validated actions from a model, a move needs approval bound to the user and the device revision, and inventory data is not sent to the model.

## Findings

Severity assumes a LAN installation. Anything reachable from the internet raises T2, T5 and T12.

| ID | STRIDE | Severity | Finding | Evidence | Proposed change | Status in 0.0.1 |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Spoofing | Medium | Any account holder can guess other passwords without ever being blocked: a successful sign-in clears the counter of the whole address. | 40 of 40 guesses evaluated when an own account signed in after every fourth | Count per account and address; clear only that pair | Fixed: counted per account and address; success clears only that pair. 5 of 40 guesses evaluated. |
| T2 | Spoofing, DoS | Medium | The throttle is per connecting address only. Behind a proxy (or any shared address) five failures lock everyone out; one account tried from many addresses is never blocked. Parallel requests slightly exceed the limit. | Another user got 429 with the correct password; 0 of 60 distributed attempts blocked; 7 of 40 parallel attempts evaluated | Add a per-account counter, atomic increments and a trusted proxy setting | Fixed: added address and account counters, counting before the password check (5 of 40 parallel attempts evaluated) and `YOURINFRA_TRUSTED_PROXIES`. An account can now be locked out by others for up to 15 minutes. |
| T3 | Disclosure | Medium | Plain HTTP by default and Compose publishes on all interfaces, so passwords, sessions and tokens cross the network readable. | `check --deploy` warnings W004, W008, W012, W016; `docker-compose.yml` | Document a TLS proxy as the expected setup; consider binding to loopback by default | Partly: Compose publishes on loopback by default, a page opened over plain HTTP from another host warns, and README requires a TLS proxy for network access. HTTP remains possible. |
| T4 | Tampering, Spoofing | Medium | DHCP, LLDP and Proxmox syncs match on names that devices choose. A device that calls itself like an inventoried one gets its address attached there. The preview shows counts, not the records to be changed. One conflicting lease rejects the whole file. | Probe: a lease named after a device was attached to it; preview read `New: 1`; an LLDP neighbour was linked the same way. Proxmox: code review | Print every planned change with its target; skip and report conflicts | Fixed for DHCP and LLDP: matching by hostname or neighbour name needs `--trust-hostnames` or `--trust-names`. Proxmox guests, read from an authenticated API, are still matched by name; previews list it. |
| T5 | Repudiation | Medium | Several writes leave no timeline entry: device creation, API address creation, rack, network and VLAN changes, addresses added by DHCP, links from LLDP and CSV. Failed and successful sign-ins are not logged and there is no access log. | Probe: API create plus address added 0 entries; container log after 40 failed sign-ins shows only start-up lines | Record these writes; log authentication events | Fixed: audit log of inventory writes, authentication events and access log. The audit log names records, not values. |
| T6 | Disclosure, Elevation | Low | API: `PATCH` returns the full record to a token without `view_device`; a token without permissions can tell existing asset IDs (403) from missing ones (404); placing a device in a rack needs no `view_rack`, unlike the application. | Probes | Check permission before lookup; require view permissions to match the web rules | Fixed. |
| T7 | Spoofing | Low | API tokens never expire and survive a password change. | Probe: token worked after a password change and when dated ten years back | Optional expiry; revoke on password change | Mostly fixed: new tokens expire after 365 days unless asked otherwise. A password change still does not revoke them. |
| T8 | Spoofing | Low | Operators without `staff` cannot change their own password. | `/admin/password_change/` redirects them to sign-in | Add a password change page | Fixed. |
| T9 | DoS | Low | A JSON string with a lone surrogate makes the API answer 500. | Probe | Reject it as invalid input | Fixed. |
| T10 | Tampering | Low | A wrong or hostile monitor can show a service as up indefinitely with a future timestamp, and stop `sync_uptime --every` with an oversized number. | Probe: state `up` for 2099; `OverflowError` is not caught | Reject future timestamps and out-of-range values | Fixed. |
| T11 | Tampering | Low | Terminal control sequences in lease hostnames reach the operator's terminal in sync output. LLDP names are printed the same way. | Probe with an ANSI sequence in a lease | Escape names before printing | Fixed. |
| T12 | DoS | Low | Three synchronous workers, no request size or rate limit without a proxy; assistant calls can hold a worker for tens of seconds. | Configuration review, not load tested | Put a proxy in front; set limits and worker timeouts | Partly: threaded workers with a 60 s timeout, bodies over 1 MiB refused. No rate limiting; use the proxy. |
| T13 | Elevation | Low | No Content-Security-Policy. No injection was found, so this is defence in depth. | Response headers | Add a policy; all scripts are already separate files | Fixed: policy without inline code. |
| T14 | Spoofing | Low | A one-character secret key is accepted. | Container start-up with `YOURINFRA_SECRET_KEY=x` | Refuse short keys outside debug mode | Fixed: at least 32 characters. |
| T15 | DoS | Low | `YOURINFRA_HTTPS=1` sends HSTS with `includeSubDomains` and `preload`, which can break other names under the same domain. | `infra/settings.py` | Make both opt-in | Fixed: both are opt-in. |
| T16 | Tampering | Low | Supply chain: dependency ranges instead of pins, base image and CI actions referenced by tag, no image scan, SBOM or signature. | `requirements.txt`, `Dockerfile`, CI | Pin by hash or digest and scan before publishing | Mostly fixed: hashed lock file, base image and actions pinned, CI audits packages and scans the image. Images are not signed. |
| T17 | Disclosure | Low | The database is not encrypted and there is no documented backup. | `/data` in the container | Document backup and protect the volume | Partly: the database is readable only by the application user and backup is documented. It is not encrypted. |

## Accepted by design

- Staff who may edit users can grant themselves any permission (Django administration).
- `view_device` includes addresses, notes and the change history, which can mention racks.
- Whoever controls the host, the volume or the secret key controls the application.
- A cloned MAC rewrites the recorded IP on the next DHCP sync; MAC addresses do not authenticate anything.
- With a model enabled, the typed question leaves the application; a cloud provider needs explicit opt-in.

## Running 0.0.1 safely

- Keep the application on a trusted network or a VPN; use a TLS proxy and set the trusted proxy address (T3).
- Use `--trust-hostnames` and `--trust-names` only after reading the preview (T4).
- Delete API tokens that are no longer needed, and after changing a password that may have leaked (T7).
- Put rate limits on the proxy (T12), protect access to the data volume and encrypt backups (T17).
