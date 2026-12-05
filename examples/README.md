# CSV import template

[`devices-import-template.csv`](devices-import-template.csv) is a filled-in example. Replace its rows with your own and upload the file on the "CSV import" page, which also offers it as a download. Nothing is written until you approve the preview.

The addresses come from `192.0.2.0/24`, a range reserved for documentation, and the serial numbers are made up.

## Columns

| Column | Required | Meaning | Limit |
| --- | --- | --- | --- |
| `asset_id` | yes | Your own unique identifier, e.g. `SRV-001`; letter case does not make two IDs different | 80 characters |
| `name` | yes | Device or host name | 120 characters |
| `vendor` | no | Manufacturer | 80 characters |
| `model` | no | Model | 80 characters |
| `serial` | no | Serial number | 100 characters |
| `service_tag` | no | Vendor service tag | 80 characters |
| `location` | no | Free-text location for equipment outside a rack; for a VM, e.g. its host | 160 characters |
| `rack` | no | A rack as shown on the racks page, `location / name`, or its name alone if no other rack has it | |
| `start_u` | with `rack` | Lowest unit the device occupies | |
| `height_u` | no | Height in units, 1 if empty | |
| `face` | no | `front`, `rear` or `both` (default) | |
| `warranty_until` | no | `2027-03-31` or `31.03.2027` | |
| `management_url` | no | iDRAC, iLO or IPMI address | 200 characters |
| `notes` | no | Free text | |
| `ip` | no | One IPv4 or IPv6 address, without a prefix length | |
| `mac` | no | A MAC address with colons, dashes, dots or no separators | |
| `role` | no | What the address is for. Defaults to `management` | 40 characters |

Leave out the columns you do not use. Column names may be in any letter case; no other columns are accepted. The template has no rack values, because the racks have to exist first.

## Rules

- UTF-8, separated by commas or semicolons. Put a value that contains the separator in double quotes. In a spreadsheet choose "CSV UTF-8". Empty rows are skipped.
- At most 200 rows and 64 KiB per file.
- One row per device and one address per row. To give a device a second address, import it again with only that address changed, or add it on the device form.
- A row matches an existing device by `asset_id`, `serial` or `service_tag`. The import fills empty fields, places a device that has no rack position yet, and adds a new address; it never overwrites a stored value. The preview names values in the file that differ from the stored ones.
- Conflicting identifiers stop the whole file, and so does a rack position taken by another device or another row.
- An IP already used by another device is flagged in the preview and needs an explicit confirmation.
- The CSV export of the application has the same columns. Values that a spreadsheet would run as a formula (starting with `=`, `+`, `-` or `@`) are exported with a leading apostrophe, and the import removes it again.
