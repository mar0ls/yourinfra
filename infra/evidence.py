"""Whether a value the model proposes was written by the person or came from a tool result.

A model makes up serial numbers and addresses that look right. Each value must appear in the text it
was given, compared as what it is: an IP as an address, a MAC by its digits, anything else as a whole word.
"""
import re
from ipaddress import ip_address

from .arpssh import MAC

MAC_TEXT = re.compile(r'(?<![0-9a-f])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}(?![0-9a-f])')
# Values a model could make up; each must appear in the person's text or in a tool result.
GROUNDED = ('serial', 'service_tag', 'ip', 'mac')
PHOTO_LABELS = {
    'model': r'product name|model(?: no\.?)?',
    'serial': r'serial(?: number)?|s/n|sn',
    'service_tag': r'service tag',
    'mac': r'mac(?: address| addr\.?)?',
}
EVIDENCE_FIELDS = ('model', 'serial', 'service_tag', 'mac')
NETWORK_TEXT = re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}/\d{1,2}')
IPV4_TEXT = re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])')
FIELD_LABELS = {'asset_id': 'Asset ID', 'name': 'Name', 'service_tag': 'Service Tag', 'start_u': 'Start unit',
                'height_u': 'Height (U)', 'warranty_until': 'Warranty until', 'management_url': 'Management URL'}


def ip_values(text):
    """The IP addresses written in the text, as addresses: 192.0.2.5 is not in 192.0.2.50."""
    found = set()
    for token in IPV4_TEXT.findall(text) + re.findall(r'[0-9a-f]*:[0-9a-f:.]*', text.lower()):
        for candidate in (token, token.strip('.:')):
            try:
                found.add(ip_address(candidate))
            except ValueError:
                continue
    return found


def grounded(key, value, seen):
    text = seen.casefold()
    if key == 'mac':
        digits = re.sub(r'[^0-9a-f]', '', value.lower())
        return any(re.sub(r'[^0-9a-f]', '', found) == digits for found in MAC_TEXT.findall(text))
    if key == 'ip':
        try:
            return ip_address(value.strip().strip('[]')) in ip_values(text)
        except ValueError:
            pass  # the host name of a management URL
    # A whole word, so that "5" does not count as found inside 192.0.2.5 or 4c:5e.
    return re.search(rf'(?<!\w)(?<!\w[.:-]){re.escape(value.casefold())}(?!\w|[.:-]\w)', text) is not None


def labeled_readings(text, key):
    """Recognize common explicit labels in inventory text or a transcription."""
    label = PHOTO_LABELS[key]
    return re.findall(rf'^[ \t]*(?:{label})(?:[ \t]*[:=][ \t]*|[ \t]+)([^\r\n]*)',
                      text, re.IGNORECASE | re.MULTILINE)


def comparable_reading(key, value):
    if key == 'mac' and '?' not in value:
        return re.sub(r'[\s:.-]', '', value.casefold())
    return value.strip().casefold()


def unclear_photo_fields(text):
    fields = []
    for key in EVIDENCE_FIELDS:
        values = {comparable_reading(key, entry) for entry in labeled_readings(text, key)}
        if len(values) > 1 or any(not value or '?' in value for value in values):
            fields.append(FIELD_LABELS.get(key, key.replace('_', ' ').capitalize()))
    return fields


def proposal_evidence(plan, seen):
    evidence = []
    person = getattr(seen, 'person', seen)
    for item in plan:
        if item['action'] == 'skip':
            continue
        proposed = {**item['fields'], 'mac': item['mac']}
        for key in EVIDENCE_FIELDS:
            value = proposed.get(key)
            if not value:
                continue
            line = next((line.strip() for line in person.splitlines() if grounded(key, value, line)), '')
            origin = 'Your input or photo transcription'
            if not line:
                origin = 'Inventory lookup'
                line = value
            elif len(line) > 240:
                line = value
            evidence.append((item['asset_id'], FIELD_LABELS.get(key, key.replace('_', ' ').capitalize()),
                             origin, line))
    return evidence


def addresses_in(text):
    found = []
    for value in IPV4_TEXT.findall(text):
        try:
            found.append(str(ip_address(value)))
        except ValueError:
            pass
    found += [':'.join(re.findall('..', re.sub(r'[^0-9a-f]', '', mac))) for mac in MAC_TEXT.findall(text.lower())]
    return list(dict.fromkeys(found))


def unused_addresses(question, proposals):
    """Addresses in the person's text that none of the proposals records."""
    question = NETWORK_TEXT.sub(' ', question)  # 192.0.2.0/24 names a network, not a device
    used = ' '.join(proposal.get('used', '') for proposal in proposals)
    return [value for value in addresses_in(question) if value not in addresses_in(used)]


def pad_macs(text):
    """macOS writes 2:b:c:0:11:f in `arp -a`; the rest of the application expects two digits."""
    return MAC.sub(lambda found: ':'.join(part.zfill(2) for part in found[0].split(':'))
                          if ':' in found[0] else found[0], text)
