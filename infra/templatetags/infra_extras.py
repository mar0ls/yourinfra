from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

# Internal state/phase slugs (infra.rules, infra.uptime, infra.models) are English
# identifiers used in code and CSS class names; this is their user-facing label.
# Keep in sync with infra.rules.STATE_PRIORITY and infra.uptime.PHASES.
STATE_LABELS = {
    'up': 'Up',
    'down': 'Down',
    'pending': 'Pending',
    'recovering': 'Recovering',
    'stale': 'Stale data',
    'missing': 'Monitor missing',
    'unknown': 'Unknown',
    'paused': 'Paused',
}

SUPERSCRIPT = str.maketrans('0123456789', '⁰¹²³⁴⁵⁶⁷⁸⁹')


@register.filter
def state_label(state):
    return STATE_LABELS.get(state, state)


@register.filter
def wrap_ip(ip):
    """Let a long IPv6 address wrap after its colons instead of widening a table."""
    return mark_safe(':<wbr>'.join(escape(group) for group in str(ip).split(':')))


@register.filter
def compact_count(count):
    """Shorten the address counts of large IPv6 networks, e.g. 1.8 × 10¹⁹."""
    if count < 1_000_000:
        return str(count)
    mantissa, exponent = f'{count:.1e}'.split('e+')
    return f'≈ {mantissa} × 10{str(int(exponent)).translate(SUPERSCRIPT)}'


# How the administration index and sidebar group Django's alphabetical model list.
ADMIN_SECTIONS = (
    ('People and access', 'Who can sign in, what they may do, and keys for automation.',
     {'User': 'Accounts that can sign in', 'Group': 'Shared sets of permissions',
      'ApiToken': 'Issue new keys with the create_api_token command',
      'AuditEntry': 'Who created, changed or removed records'}),
    ('Removing records', 'Devices and racks can be deleted only here. Edit them in the application.',
     {'Device': 'A device with history or services is protected', 'Rack': 'Only an empty rack can be deleted'}),
    ('Also editable in the application', 'The same records, as raw tables for bulk corrections.',
     {'Service': 'Monitors linked to devices', 'NetworkPort': 'Ports on devices', 'NetworkLink': 'Cables between ports',
      'Subnet': 'Address ranges', 'Vlan': 'VLAN numbers and names'}),
)


@register.filter
def admin_sections(app_list):
    """Regroup the models the user may see; anything unlisted keeps a place at the end."""
    models = {model['object_name']: model for app in app_list or () for model in app['models']}
    sections = []
    for title, description, hints in ADMIN_SECTIONS:
        found = [{**models.pop(name), 'hint': hint} for name, hint in hints.items() if name in models]
        if found:
            sections.append({'title': title, 'description': description, 'models': found})
    if models:
        sections.append({'title': 'Other records', 'description': '', 'models': list(models.values())})
    return sections
