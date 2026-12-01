# CSV import template

[`devices-import-template.csv`](devices-import-template.csv) is a filled-in example. Replace its rows with your own and upload the file on the "CSV import" page, which also offers it as a download. Nothing is written until you approve the preview.

The addresses come from `192.0.2.0/24`, a range reserved for documentation, and the serial numbers are made up.

## Columns

| Column | Required | Meaning | Limit |
| --- | --- | --- | --- |
| `asset_id` | yes | Your own unique identifier, e.g. `SRV-001` | 80 characters |
| `name` | yes | Device or host name | 120 characters |
| `vendor` | no | Manufacturer | 80 characters |
| `model` | no | Model | 80 characters |
| `serial` | no | Serial number | 100 characters |
| `service_tag` | no | Vendor service tag | 80 characters |
| `location` | no | Free-text location for equipment outside a rack; for a VM, e.g. its host | 160 characters |
| `ip` | no | One IPv4 or IPv6 address, without a prefix length | |
| `role` | no | What the address is for. Defaults to `management`; ignored without `ip` | 40 characters |

Optional columns may be left empty or removed altogether. Column names must be spelled exactly as above; no other columns are accepted.

## Rules

- UTF-8, separated by commas or semicolons. Put a value that contains the separator in double quotes.
- At most 200 rows and 64 KiB per file.
- One row per device. To give a device a second address, import it again with only that address changed, or add it on the device form.
- A row matches an existing device by `asset_id`, `serial` or `service_tag`. The import fills empty fields and adds a new address; it never overwrites a stored value.
- Conflicting identifiers stop the whole file.
- An IP already used by another device is flagged in the preview and needs an explicit confirmation.
- Rack position, MAC addresses, warranty dates and notes cannot be imported; add them on the device form.
