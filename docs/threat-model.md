# Threat model

Scope: the application run from its Docker image on a home or small-office network. Analysis refreshed on 2026-12-05, after two-factor sign-in, request limits and encrypted backups were added before release 0.0.1, and again after a review of 0.0.1 that combined a code audit with scripted sessions of a new owner, a technician on a phone, an account manager, a read-only auditor and an API client; the status column describes the current code, not a release. Updated on 2026-12-13 for the DHCP lease upload, network reservations and the sources on agent cards, from code review and the test suite; the probes below were not repeated. Method: STRIDE over the data flows below, code review, the test suite, and probes against a throwaway database and container.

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
    files[Export and backup files]
  end
  monitor[External monitor]
  pve[Proxmox VE]
  model[Model provider, optional]
  alert[ntfy or SMTP, optional]
  browser -- HTTP or HTTPS, session --> app
  browser -- uploaded DHCP lease file --> app
  client -- HTTP or HTTPS, token --> app
  app --> db
  cli --> db
  cli -- export, backup --> files
  cli -- attention digest --> alert
  monitor -- states and samples --> cli
  pve -- guests and MACs --> cli
  device -- lease hostname, LLDP name --> cli
  app -- typed question; with the agent, also tool results and photos --> model
  app -- MAC prefixes, when ticked --> oui[MAC vendor service, optional]
  browser -- sign-in redirect --> idp[OpenID Connect provider, optional]
  app -- code for an ID token --> idp
  prom[Prometheus, optional] -- token --> app
```

Actors: an anonymous host on the network, an operator with limited permissions, an account manager, an auditor, an administrator, a token holder, a hostile LAN device, a compromised upstream service, and someone with access to the host or its volume.

## Controls that held in testing

- Every application page and API path (not Django administration) was requested with GET and POST, anonymously and as a user without permissions (186 requests after the fixes). Only the sign-in page, health check and API index answered anonymously; the user without permissions also got the search page, whose results are filtered by permission, the static import template and their own password page. No device or port was created or removed.
- CSRF is enforced on session requests; the API ignores session cookies.
- Markup stored in names, notes, vendor and rack fields and typed into search was escaped on the pages checked.
- External `next` targets are ignored; a foreign `Host` header gets 400; `javascript:` management URLs are rejected.
- Disabled users' tokens are refused. Only token hashes are stored.
- A wrong Proxmox certificate fingerprint aborts before any byte, including the token, is sent. Outbound requests ignore proxies and redirects and limit response size.
- The container runs as an unprivileged user that cannot write to the application directory. The database and source files are not served.
- `pip-audit` reported no known vulnerabilities for the locked Python packages. A Trivy scan of a freshly built image on 2026-12-05 found no critical findings and no high ones with an available fix; 47 high findings had no fix.
- Every page was opened in a browser under the content security policy; no application code was blocked.
- Account pages are permission-gated: only administrators may open another administrator, grant administration or remove the last active administrator; you cannot disable or remove yourself. Disabling an account blocks its tokens.
- The audit log records inventory writes and account creation, permission changes and removal; the page is read-only and needs `view_auditentry`. Authentication events go to the process log.
- API writes for ports, cables and VLANs check the same permissions as the application before looking a record up, require revisions for changes, and answer 409 for stale data, busy ports and VLANs in use.
- `export_inventory` and `backup_db` write through a private temporary file with mode `0600` and replace the destination atomically; the export contains no accounts or tokens, and the backup passes `PRAGMA integrity_check`.
- Encrypted backups reject a wrong passphrase, altered, truncated and extended files; the unencrypted intermediate copy stays next to the database.
- One-time codes follow the RFC 6238 test vectors, work once, and guessing them is locked out per account. The two-step sign-in was run in a browser under the content security policy.
- 800 concurrent API writes in bursts of eight against three gunicorn workers, on SQLite and on PostgreSQL, produced no server error and no write on a stale revision.
- `notify_attention` is opt-in, validates the ntfy URL, ignores proxies and redirects, uses a timeout, and sends counts and links rather than inventory names.
- Field cards and rack labels need `view_device` (labels also `view_rack`), and their absolute URLs use `YOURINFRA_PUBLIC_URL` or the validated `Host`.
- The 0.0.1 review re-ran, against a container: `javascript:` management URLs sent through the API, markup in names and vendors, CSRF without or with a wrong token, API permission checks with view-only and non-account-manager tokens, `X-Forwarded-For` without a trusted proxy, a session that skipped the second step, and a replayed one-time code. All held.
- The DHCP upload needs `view_device` and `change_address`, takes at most 256 KiB and 1,000 leases, and only changes the IP of addresses matched by MAC. Tests cover CSRF, an expired or foreign preview, lost permission, a destination taken or a lease expiring after the preview, and rollback when a write fails.
- By design: without the agent, the assistant accepts only four validated actions from a model, a move needs approval bound to the user and the device revision, and inventory data is not sent to the model.
- The agent (`YOURINFRA_AGENT=1`) has read tools and propose tools only; the model is offered the tools the account's permissions allow. Proposals are signed for the account, expire after 15 minutes, are checked again when saved (the CSV import's plan comparison, port names, the move revision), and are saved only by the person. Tests cover a card used by another account, a second save of the same card, a device changed after the proposal, made-up identifiers, permissions and device notes not reaching the model.

## STRIDE

The categories below describe the application as a whole. The findings table tracks the gaps worth changing; the rest is either covered by a control or accepted on purpose.

### Spoofing

- Sessions are kept in the database and named by a cookie; the only sign-in page is throttled per account and address, and a successful sign-in clears only its own counter (T1, T2). CSRF is enforced on session writes.
- Two-factor sign-in (TOTP with recovery codes) is optional, or required with `YOURINFRA_REQUIRE_2FA`. A session that did not pass the second step is ended, whichever way it was opened (T24). API tokens are separate credentials without a second factor.
- API tokens are random, stored as SHA-256 hashes, expire, are revoked by a new password and are refused when the account is disabled (T7). A stolen token or session works until it expires or is revoked.
- Accounts: without administrator status one can manage only accounts that hold nothing one lacks and are not staff or administrators, and can give out only permissions one holds (T23). The last active administrator cannot be removed. Disabling an account blocks its tokens; existing browser sessions end at their next request because the account is gone or inactive.
- Discovery data is spoofable by design: DHCP hostnames, LLDP neighbour names and cloned MACs are chosen by devices, so name matching is opt-in (T4). Proxmox data comes from an authenticated API but is matched by name only after MAC and asset ID.
- Single sign-on (OpenID Connect) uses the code flow with PKCE, a state bound to the session for ten minutes and a nonce; the ID token comes from the token endpoint over verified HTTPS and its issuer, audience, authorized party, expiry and nonce are checked (T40). An identity is linked by its `sub`; the first sign-in links it by user name.
- Residual: one-time codes can be phished and relayed in real time; there is no WebAuthn. Without `YOURINFRA_REQUIRE_2FA` an account may have a password only. A session opened through the provider relies on the provider's second factor.

### Tampering

- Inventory writes use form validation, database constraints, rack collision checks, optimistic `revision` on devices, ports and VLANs, and a transaction around cable changes. API writes mirror the web permissions and answer 409 on a stale revision, a busy port or a VLAN in use.
- CSV import previews before it writes. The DHCP, LLDP and Proxmox commands preview by default and write only with `--apply`; name matching needs an explicit switch (T4). The DHCP upload in the application writes only after approval (T32).
- Export and backup files are created with `mkstemp`, mode `0600`, and atomically replace the destination, so a pre-existing symlink is replaced rather than followed (T18). The backup is checked with `PRAGMA integrity_check`.
- Residual: anyone with the database, volume, secret key or host can rewrite any record and the audit log; that is outside the application boundary. SQLite ignores `select_for_update`; transactions take the write lock when they start, so writers are serialised there (T20).

### Repudiation

- `AuditEntry` records inventory writes and account creation, permission changes and removal, with the acting account, source (`web`, `api`, `command`), action, record type and record name. `Change` entries give the per-device timeline; authentication events and requests go to the process log. Removing an account keeps `actor_name` in old audit entries.
- The audit page is read-only and needs `view_auditentry`; Django administration exposes the same entries read-only.
- Residual: authentication events are not in `AuditEntry`, and audit rows are not signed or stored outside the database (T5). Someone who controls the host can remove them (accepted).

### Information disclosure

- The application speaks HTTP unless a TLS proxy is used (T3); secure cookies and HSTS are opt-in with `YOURINFRA_HTTPS`. Backups are encrypted with a passphrase and authenticator secrets are encrypted in the database; the rest of the live database is not (T17).
- API endpoints check permissions before looking a record up, so a token cannot use 403/404 as an existence oracle (T6); tokens are never returned after issue.
- Templates escape stored names and notes; the CSP forbids inline code; field cards and rack labels require `view_device` (labels also `view_rack`).
- The attention digest is opt-in and carries counts and links, not inventory names, but it still leaves the host; use an HTTPS ntfy URL and SMTP over TLS/SSL (T19).
- Export files can contain notes, management URLs and addresses; they are mode `0600`, and the JSON has no accounts or tokens. CSV is the importer format and is not spreadsheet-safe (T21). QR labels and field cards encode an absolute URL built from the validated `Host` header (T22).

### Denial of service

- Requests over 1 MiB are refused, gunicorn workers time out, sign-ins, requests, API calls and assistant questions are limited (T12), lists are paginated, and the assistant has a bounded action set. A model question holds a worker thread for up to 600 s, so each account asks one at a time and `YOURINFRA_AGENT_CONCURRENCY` caps them for all accounts; one network scan runs at a time (T41). Rack label pages are bounded by the rack height; export and backup are local commands, not web routes.
- The notification command uses a 10 s network timeout and attempts every configured channel before failing.
- Residual: the limits count requests after they reach a worker and do not protect against a flood; use a proxy for that. Someone sharing an address (NAT, an unconfigured proxy) can use up its limit for others. Export and backup scan the whole database, and a very large inventory makes them slow.

### Elevation of privilege

- Operators need model permissions; the API uses the token owner's permissions. Account management needs `auth.*_user`, the audit page `view_auditentry`, and only administrators may grant administration or touch another administrator.
- API writes require the same view plus add/change/delete permissions as the application; removing a linked port also needs `delete_networklink`. The asset-ID route guard keeps an asset ID from ending in `/addresses` or `/ports`.
- Residual: `auth.change_user` can reset passwords of accounts no wider than its own (accepted); staff who may edit users in Django administration can grant themselves anything (accepted); there are no per-device ACLs, so `view_device` covers the whole inventory (accepted); host access is total (accepted).

## Findings

Severity assumes a LAN installation. Anything reachable from the internet raises T2, T3, T5, T12 and T19.

| ID | STRIDE | Severity | Finding | Evidence | Proposed change | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Spoofing | Medium | Any account holder can guess other passwords without ever being blocked: a successful sign-in clears the counter of the whole address. | 40 of 40 guesses evaluated when an own account signed in after every fourth | Count per account and address; clear only that pair | Fixed: counted per account and address; success clears only that pair. 5 of 40 guesses evaluated. |
| T2 | Spoofing, DoS | Medium | The throttle is per connecting address only. Behind a proxy (or any shared address) five failures lock everyone out; one account tried from many addresses is never blocked. Parallel requests slightly exceed the limit. | Another user got 429 with the correct password; 0 of 60 distributed attempts blocked; 7 of 40 parallel attempts evaluated | Add a per-account counter, atomic increments and a trusted proxy setting | Fixed: added address and account counters, counting before the password check (5 of 40 parallel attempts evaluated) and `YOURINFRA_TRUSTED_PROXIES`. An account can now be locked out by others for up to 15 minutes. |
| T3 | Disclosure | Medium | Plain HTTP by default and Compose publishes on all interfaces, so passwords, sessions and tokens cross the network readable. | `check --deploy` warnings W004, W008, W012, W016; `docker-compose.yml` | Document a TLS proxy as the expected setup; consider binding to loopback by default | Partly: Compose publishes on loopback by default, a page opened over plain HTTP from another host warns, and README requires a TLS proxy for network access. HTTP remains possible. |
| T4 | Tampering, Spoofing | Medium | DHCP, LLDP and Proxmox syncs match on names that devices choose. A device that calls itself like an inventoried one gets its address attached there. The preview shows counts, not the records to be changed. One conflicting lease rejects the whole file. | Probe: a lease named after a device was attached to it; preview read `New: 1`; an LLDP neighbour was linked the same way. Proxmox: code review | Print every planned change with its target; skip and report conflicts | Fixed for DHCP and LLDP: matching by hostname or neighbour name needs `--trust-hostnames` or `--trust-names`. Proxmox guests, read from an authenticated API, are still matched by name; previews list it. |
| T5 | Repudiation | Medium | Several writes leave no timeline entry: device creation, API address creation, rack, network and VLAN changes, addresses added by DHCP, links from LLDP and CSV. Failed and successful sign-ins are not logged and there is no access log. | Probe: API create plus address added 0 entries; container log after 40 failed sign-ins shows only start-up lines | Record these writes; log authentication events | Fixed: audit log of inventory writes, account creation, permission changes, account removal, and an access log. Authentication events go to the process log. The audit log names records, not values. |
| T6 | Disclosure, Elevation | Low | API: `PATCH` returns the full record to a token without `view_device`; a token without permissions can tell existing asset IDs (403) from missing ones (404); placing a device in a rack needs no `view_rack`, unlike the application. | Probes | Check permission before lookup; require view permissions to match the web rules | Fixed. |
| T7 | Spoofing | Low | API tokens never expire and survive a password change. | Probe: token worked after a password change and when dated ten years back | Optional expiry; revoke on password change | Fixed: new tokens expire after 365 days unless asked otherwise, and a new or disabled password revokes the account's tokens and ends its sessions. A password hash upgraded at sign-in does not. |
| T8 | Spoofing | Low | Operators without `staff` cannot change their own password. | `/admin/password_change/` redirects them to sign-in | Add a password change page | Fixed. |
| T9 | DoS | Low | A JSON string with a lone surrogate makes the API answer 500. | Probe | Reject it as invalid input | Fixed. |
| T10 | Tampering | Low | A wrong or hostile monitor can show a service as up indefinitely with a future timestamp, and stop `sync_uptime --every` with an oversized number. | Probe: state `up` for 2099; `OverflowError` is not caught | Reject future timestamps and out-of-range values | Fixed. |
| T11 | Tampering | Low | Terminal control sequences in lease hostnames reach the operator's terminal in sync output. LLDP names are printed the same way. | Probe with an ANSI sequence in a lease | Escape names before printing | Fixed. |
| T12 | DoS | Low | Three synchronous workers, no request size or rate limit without a proxy; assistant calls can hold a worker for tens of seconds. | Configuration review, not load tested | Put a proxy in front; set limits and worker timeouts | Mostly fixed: threaded workers with a 60 s timeout, bodies over 1 MiB refused, request limits per address, per API account and per assistant user, and a block after repeated refused tokens. Flood protection is left to a proxy. |
| T13 | Elevation | Low | No Content-Security-Policy. No injection was found, so this is defence in depth. | Response headers | Add a policy; all scripts are already separate files | Fixed: policy without inline code. |
| T14 | Spoofing | Low | A one-character secret key is accepted. | Container start-up with `YOURINFRA_SECRET_KEY=x` | Refuse short keys outside debug mode | Fixed: at least 32 characters. |
| T15 | DoS | Low | `YOURINFRA_HTTPS=1` sends HSTS with `includeSubDomains` and `preload`, which can break other names under the same domain. | `infra/settings.py` | Make both opt-in | Fixed: both are opt-in. |
| T16 | Tampering | Low | Supply chain: dependency ranges instead of pins, base image and CI actions referenced by tag, no image scan, SBOM or signature. | `requirements.txt`, `Dockerfile`, CI | Pin by hash or digest and scan before publishing | Mostly fixed: hashed lock file, base image and actions pinned, CI audits packages and scans the image. Images are not signed. |
| T17 | Disclosure | Low | The database is not encrypted and there is no documented backup. | `/data` in the container | Document backup and protect the volume | Mostly fixed: `backup_db` encrypts by default (scrypt, AES-256-GCM), `encrypt_backup` does the same for `pg_dump`, and authenticator secrets are encrypted. The live database relies on disk encryption of the host (accepted). |
| T18 | Tampering, Disclosure | Low | `backup_db` and `export_inventory` wrote through a predictable `.tmp` path, so a local user with write access to the destination directory could read the intermediate file or pre-create a symlink. | Code review of both commands | Use an unpredictable private temporary file and replace atomically | Fixed: both commands use `mkstemp` (mode `0600`) and `os.replace`; a test confirms an existing symlink is replaced, not followed. |
| T19 | Disclosure | Low | The attention digest can cross the network in clear text: the ntfy URL may be `http://`, and SMTP TLS/SSL is optional. | `infra/notify.py`, `infra/settings.py` | Require HTTPS when a token is used and document SMTP TLS | Open: the command rejects a URL with credentials and ignores redirects and proxies, but plain HTTP is allowed. Use HTTPS and SMTP over TLS/SSL. |
| T20 | DoS, Tampering | Low | A concurrent create that hits a unique constraint can answer 500 instead of a conflict: API device and address creation, and account creation. | Code review | Catch `IntegrityError` and answer 409 | Fixed. Measured before the fix with bursts of eight writes: 500 for 19% of creations of different records and for lost revision races, because SQLite refused to upgrade a read transaction; those errors were not logged either. Now SQLite transactions wait for the write lock, lost races answer 409 or 503, and unhandled errors are logged. |
| T21 | Tampering | Low | CSV export is not spreadsheet-safe: a value beginning with `=`, `+`, `-` or `@` can be evaluated when the file is opened in a spreadsheet. | Code review of `infra/export.py` | Escape for spreadsheets or document that the CSV is for the importer | Fixed: the export (command and application) puts an apostrophe before a value starting with `=`, `+`, `-`, `@`, tab or carriage return, and the import removes it, so files still round-trip. |
| T22 | Spoofing | Low | Rack labels and field cards encode an absolute URL built from the request `Host`, so a host name allowed by `YOURINFRA_HOSTS` but controlled by an attacker could end up in a printed label. | Code review of `infra/views.py` | Keep the allowed hosts narrow and print under the intended name | Fixed when `YOURINFRA_PUBLIC_URL` is set; otherwise mitigated by `YOURINFRA_HOSTS`. The labels page names the address and warns about `localhost`. |
| T23 | Elevation | High | The accounts page let a holder of `auth.change_user` without administrator status grant themselves any inventory permission, and set the password of a staff account and sign in as it. It also changed one's own password without asking for the current one. Found in review before release. | Probe: the manager gained `delete_device`; a staff password was replaced | Limit managers to what they hold; send own password changes to the page that asks for the current one | Fixed. |
| T24 | Spoofing | Medium | A password alone opens an account, including an administrator's. | Configuration review | Offer a second factor and let an installation require it | Fixed: TOTP with single-use recovery codes, optional or required; secrets encrypted with a key derived from `YOURINFRA_SECRET_KEY`. Not phishing resistant (accepted). |
| T25 | Repudiation | Low | Removing an account turned its device timeline entries into "automatic" ones. API address writes left no timeline entry. | Probe: an edit by a removed account read "Inventory change (automatic)"; five API addresses, no entries | Keep the actor's name; record API addresses | Fixed: timeline entries keep the name, marked as a removed account; API addresses are on the timeline. Account edits in the audit log say what changed. |
| T26 | Spoofing, DoS | Low | A new password set by an account manager did not lift a sign-in lockout, and nothing in the application could. | Probe: 5 wrong passwords, a reset, then 429 with the new password | Clear the account's counters on a reset | Fixed: a reset starts a new generation of the account's counters, for every address. |
| T27 | DoS | Low | `GET /api/v1/devices/<id>/ports/?vlan=` with a 20-digit number answered 500; several API errors came back as HTML (CSRF page for POST to read-only lists, 404, 413, 500). | Probe | Range-check the filter; answer JSON under `/api/` | Fixed. |
| T28 | Tampering | Low | The documented restore could replace the database with an empty file after a failed decryption, because `decrypt_backup - - > file` creates the file first. | Probe: wrong passphrase left a 0-byte `backup.sqlite3`; the next documented step copies it over the database | A restore command that checks before it replaces | Fixed: `restore_db` decrypts, checks integrity and the schema, keeps the current database, then replaces it; on any error nothing changes. |
| T29 | Disclosure, Repudiation | Low | Features added after 0.0.1 widen what a session can do: download the whole inventory, create API tokens, and remove a device with its history. | Design review | Gate each on permissions, ask for the password where a credential is created, log exports | Mitigated: CSV export needs `view_device` and JSON every view permission it contains; exports are logged with account and address. Tokens need `add_apitoken` and the current password, and are limited to the own account. Removal needs `delete_device` plus the delete permission of every part that goes, is refused on stale data, and is audited. |
| T30 | Tampering, Disclosure | Low | With the agent, pasted text can carry instructions that steer the model (prompt injection), and the tools return device records (not notes) to the model. | Design review | Keep the model unable to write; check its values; keep the model local | Mitigated: the model only reads and proposes; identifiers it proposes must appear in the person's text or a tool result; a model name must appear in the supplied text, and a card shows where identifiers were taken from; every change is a card the person saves. A steered model can still propose wrong names or vendors on a card, or leave things out of its answer. Cloud models have to be allowed by an administrator or `YOURINFRA_ALLOW_CLOUD=1`. |
| T31 | Disclosure | Low | The MAC vendor lookup sends data to a third party (`api.macvendors.com`), and a photo can show more than the label, such as a screen or a room. | Design review | Keep both opt-in and send the least needed | Mitigated: the lookup needs `YOURINFRA_MAC_LOOKUP=1` and a tick for each question, sends only the first three bytes of MAC addresses from the person's text, skips locally administered ones, makes at most ten requests per question without proxies or redirects, and caches answers. Photos go only to the configured model (`YOURINFRA_VISION_MODEL`), are checked for type and size, and are not stored. |
| T32 | Tampering, Spoofing | Low | The DHCP upload lets an operator apply IP changes from a file whose hostnames and MAC addresses devices choose. | Design review | Change only what the person has seen, matched by MAC | Mitigated: hostnames are never used to write, nothing is created, conflicting and expired rows are skipped, the approval is bound to the account and session for ten minutes, the plan is rebuilt under a lock and refused if it differs, and changes are on the timeline and in the audit log. A cloned MAC still rewrites an address (accepted). |
| T33 | Disclosure | Medium | An administrator session can point the assistant at another server, including one on the internet, which then receives questions and inventory records. | Design review, tests | Ask for the password, keep the stored key with its server, require an explicit consent that the host can forbid | Mitigated: administrators only; current password, remembered for 15 minutes in that session; an external service needs its own tick; audited without the key, which is encrypted and dropped when the provider or address changes; `YOURINFRA_ALLOW_CLOUD=0` forbids external services. The address is checked when saved, not at each request. |
| T39 | Disclosure, Denial of service | Low | A scan connects to every address of a network and probes services with Nerva and its own web, RTSP and TLS requests; it can disturb fragile devices, trip intrusion detection or break a segment's rules. Service banners come from the scanned hosts. | Design review, tests | On by default, run only when a person with the permission ticks it for a question; recorded private networks only; per network: off, ports only, excluded addresses, slow mode; each scan in the audit log; `YOURINFRA_SCAN=0` turns it off over saved settings; banners reduced to plain words and kept out of the model's context | Accepted: a single organisation's network is assumed |
| T35 | Elevation of privilege | Low | For 15 minutes after a password confirmation, someone at an unattended session can create tokens or change the assistant without typing it. | Design review | Short window tied to the session and password | Accepted: signing out or changing the password ends the window; turning off two-factor sign-in still needs a code. |
| T36 | Spoofing, Disclosure | Medium | The SSH key for ARP sources could be stolen with the host or the container and used elsewhere. | Design review | A key of its own, limited on each source | Partly mitigated: the key is a mounted file, not stored in the database; the README limits it with `restrict,command=`; only administrators name sources, the values cannot become ssh options, host keys are pinned on first use. A source that is not limited gives the key holder a shell. |
| T37 | Elevation of privilege | Medium | With Guacamole, the shared key is enough to open sessions to anything Guacamole reaches, and the token travels in a URL. | Design review | Keep the key secret, make tokens short | Partly mitigated: a permission of its own, only recorded addresses of a device, tokens valid for 60 s, sessions in the audit log, no device login stored, cross-site requests refused. Proxy logs can hold a token until it expires. |
| T38 | Spoofing | Medium | Sessions through Guacamole do not verify SSH host keys, and trust an RDP certificate the first time, so someone on the path can pose as the device and collect the typed login. | Design review, tests | Use them on a trusted network | Accepted: stated in the README. Local programs reached through the `ssh://` link check host keys as usual. |
| T40 | Spoofing, Elevation of privilege | Medium | With single sign-on, whoever controls the provider, or a claim users can edit there, decides which account a person gets; the admin group grants administration. | Design review, tests | Link by `sub` after the first sign-in, check the ID token, keep account creation and administration opt-in | Partly mitigated: no account is created unless `YOURINFRA_SSO_NEW_ACCOUNTS=viewer`, and then with view permissions only; administration follows the group only with `YOURINFRA_SSO_ADMIN_GROUP`; an account linked to one identity refuses another; turned-off accounts stay out; links and admin changes are logged. The README asks for a user-name claim that users cannot change. The ID token signature is not checked, which OpenID Connect allows for a token received directly over TLS. |
| T41 | Denial of service | Low | Model questions and scans run inside the request; enough of them at once would leave no worker for other pages. | Audit 2026-12-19 | Limit them across worker processes | Mitigated: one question per account, at most `YOURINFRA_AGENT_CONCURRENCY` (default 4 of 12 threads) for all, one scan at a time; held with file locks that the system releases when a worker dies; time limit at most 600 s. |
| T42 | Disclosure | Low | `/metrics` gives counts of the inventory and of assistant use. | Design review | Off unless a token is set | Mitigated: 404 without `YOURINFRA_METRICS_TOKEN`, 401 for a wrong bearer token compared in constant time; only counts, no names or addresses. |
| T34 | Disclosure | Low | Assistant conversations are now kept in the database and in backups, including text a person pasted. | Design review | Keep them per account, bounded and deletable | Accepted: each account sees only its own, at most 20 conversations of 20 turns (questions cut to 500 characters), deletable one by one; cards and photos are not stored; removing the account removes them. Administrators with database access can read them. |

## Accepted by design

- Staff who may edit users can grant themselves any permission (Django administration).
- `auth.change_user` lets a manager set the password of, and so act as, any account that holds no more than the manager does and is not staff or an administrator.
- `view_device` includes addresses, notes and the change history, which can mention racks.
- Whoever controls the host, the volume or the secret key controls the application. The live database is not encrypted by the application: a key for it would have to sit on the same host. A leaked secret key can be replaced without losing the stored secrets: the old one goes to `YOURINFRA_SECRET_KEY_FALLBACKS`, `rotate_secrets` seals them again, then the fallback is removed.
- API tokens do not ask for a second factor, and one-time codes are not phishing resistant.
- A cloned MAC rewrites the recorded IP on the next DHCP sync; MAC addresses do not authenticate anything.
- With a model enabled, the typed question leaves the application; with the agent, so do earlier turns of the conversation and the device, rack and network records its tools return. A cloud provider needs explicit opt-in. An enabled `notify_attention` channel sends the attention counts and links to your installation to ntfy or an SMTP server; both are off by default.
- Removing a device also removes its timeline. The audit log keeps that the device, its addresses, ports, cables and services were removed, by whom and when, but not their values.
- Any account with `add_apitoken` can create tokens that carry its own permissions and skip the second factor. Creating one asks for the current password, which is throttled like other confirmations; the token is shown once.
- The pages allow the camera for this origin (`Permissions-Policy: camera=(self)`), so that a phone can scan codes. The browser still asks the user; frames from other origins cannot use it, because framing is refused.
- Rack labels and field cards contain the absolute URL derived from the request `Host` unless `YOURINFRA_PUBLIC_URL` is set (T22).

## Running it safely

- Keep the application on a trusted network or a VPN; use a TLS proxy and set the trusted proxy address (T3).
- Use `--trust-hostnames` and `--trust-names` only after reading the preview (T4).
- Delete API tokens that are no longer needed; a new password revokes all of an account's tokens (T7).
- Require two-factor sign-in with `YOURINFRA_REQUIRE_2FA=1`, or turn it on at least for administrators (T24). With single sign-on, require the second factor at the provider and use a user-name claim people cannot edit (T40).
- Run `housekeeping` daily, so that expired sessions do not pile up, and set `YOURINFRA_AUDIT_RETENTION_DAYS` if the audit log may not be kept for ever.
- Behind a proxy set `YOURINFRA_TRUSTED_PROXIES`, so that limits apply per client; leave flood protection to the proxy (T12).
- Grant `auth.*_user` and `view_auditentry` deliberately; an account manager can act as any account no wider than their own.
- Run `backup_db` regularly (or `pg_dump` through `encrypt_backup`), keep the copies off the host and the passphrase apart from them, and put the data volume on an encrypted disk (T17).
- For the attention digest use an HTTPS ntfy URL, ideally with a token, and SMTP over TLS or SSL (T19).
- Keep `YOURINFRA_HOSTS` to the names you really use, and open labels and field cards under the intended name (T22).
- Open exported CSV files in the importer rather than a spreadsheet, or check them first (T21).
