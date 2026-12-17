"""Job-level decisions shared by the collector and the desktop UI."""

DEVICE_TYPES = ('Laptop', 'Desktop', 'Mini PC', 'All-in-One')
DESKTOP_SKIP = frozenset({'display', 'keyboard', 'battery'})
NO_INPUT = 'Skipped – No User Input'
KEYBOARD_IDLE_MS = 5 * 60 * 1000


def device_policy(detected, override='Auto'):
    kind = override if override in DEVICE_TYPES else (detected or 'Unknown')
    if kind.startswith('Laptop ('):
        kind = 'Laptop'
    return kind, DESKTOP_SKIP if kind in ('Desktop', 'Mini PC') else frozenset()


def same_ticket(previous, current):
    return bool(previous and current and previous.get('id') and
                all(str(previous.get(k) or '').strip() == str(current.get(k) or '').strip()
                    for k in ('id', 'ticket_number', 'customer_name', 'device', 'target')))


def auto_upload_enabled(selected, ticket, info):
    return bool(selected and ticket and info and info.get('id') and
                str(info.get('ticket_number', '')) == str(ticket))
