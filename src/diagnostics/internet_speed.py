"""Bounded HTTPS throughput samples on the PC's current internet route."""
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
import ipaddress
import math
import psutil
import secrets
import time

import requests


# Three concurrent transfers per round, at most 63.6 MB of test payload total.
STREAMS = 3
SIZES = (100_000, 500_000, 2_000_000, 8_000_000)
ORIGIN = 'https://speed.cloudflare.com'
DIRECTION_SECONDS = 10


def _transfer(session, direction, size, body, deadline, scan_cancelled=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0 or (scan_cancelled and scan_cancelled()):
        return False
    timeout = min(remaining, 4.0)
    opts = dict(allow_redirects=False, timeout=timeout, stream=True)
    session.cookies.clear()
    if direction == 'upload':
        with session.post(ORIGIN + '/__up', data=body, **opts) as response:
            # Never count locally buffered writes or a captive portal's HTML.
            if response.status_code != 200 or response.headers.get('cf-meta-upload-bytes') != str(size):
                return False
            return not next(response.iter_content(1024), b'')

    params = {'bytes': size, 'nonce': secrets.token_hex(8)}
    with session.get(ORIGIN + '/__down', params=params, **opts) as response:
        if (response.status_code != 200 or
                response.headers.get('Content-Type', '').split(';')[0] != 'application/octet-stream' or
                response.headers.get('Content-Encoding', 'identity') != 'identity' or
                response.headers.get('Content-Length', str(size)) != str(size)):
            return False
        received = 0
        for chunk in response.iter_content(64 * 1024):
            received += len(chunk)
            if (scan_cancelled and scan_cancelled()) or received > size or time.monotonic() > deadline:
                return False
        return received == size


def _record_source(response, samples):
    # Only keep the local socket address long enough to identify the adapter.
    try:
        address = response.raw.connection.sock.getsockname()[0]
        samples.append(ipaddress.ip_address(address.split('%')[0]))
    except (AttributeError, OSError, ValueError, TypeError, IndexError):
        samples.append(None)


def _resolve_interface(samples):
    if not samples or None in samples:
        return None
    try:
        addresses = psutil.net_if_addrs()
    except (OSError, psutil.Error):
        return None
    matches = {}
    for name, entries in addresses.items():
        for entry in entries:
            try:
                ip = ipaddress.ip_address(entry.address.split('%')[0])
            except (ValueError, AttributeError):
                continue
            matches.setdefault(ip, set()).add(name)
    if any(len(matches.get(ip, ())) != 1 for ip in samples):
        return None
    names = set().union(*(matches[ip] for ip in samples))
    return names.pop() if len(names) == 1 else 'Multiple interfaces'


def speed_route(advanced):
    result = advanced.get('internet_speed') or {}
    name = result.get('interface')
    if not name:
        return 'Connection unidentified'
    wifi = advanced.get('wifi') or {}
    if name == wifi.get('interface'):
        return 'Wi-Fi'
    ports = (advanced.get('ethernet') or {}).get('ports', [])
    if any(name == port.get('interface') for port in ports):
        return 'Ethernet'
    return name


def _measure(direction, deadline, sources=None, scan_cancelled=None):
    # Retain the largest completed batch. Skip larger transfers on slow links.
    rate = None
    with ExitStack() as stack:
        sessions = [stack.enter_context(requests.Session()) for _ in range(STREAMS)]
        batch = []
        for session in sessions:
            if sources is not None:
                session.hooks['response'].append(lambda response, **kw: _record_source(response, batch))
            session.trust_env = False
            session.headers.update({'Accept-Encoding': 'identity', 'Cache-Control': 'no-store',
                                    'Content-Type': 'application/octet-stream'})
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=STREAMS))
        for size in SIZES:
            if (scan_cancelled and scan_cancelled()) or time.monotonic() >= deadline:
                break
            body = secrets.token_bytes(size) if direction == 'upload' else None
            batch.clear()
            start = time.monotonic()
            tasks = [pool.submit(_transfer, s, direction, size, body, deadline, scan_cancelled) for s in sessions]
            wait(tasks)
            elapsed = time.monotonic() - start
            if elapsed <= 0 or start + elapsed > deadline:
                break
            try:
                if not all(task.result() for task in tasks):
                    break
            except (requests.RequestException, OSError):
                break
            if sources is not None:
                sources[:] = batch if len(batch) == STREAMS else [None]
            rate = size * STREAMS * 8 / elapsed / 1_000_000
            if elapsed >= 1.5:
                break
    return rate


def collect_internet_speed(scan_cancelled=None):
    # Independent directions allow an upload blocked by a firewall to leave a
    # usable download result. Never send ticket, device or customer content.
    result = {'status': 'unavailable'}
    sources = []
    end = time.monotonic() + 2 * DIRECTION_SECONDS
    for direction in ('download', 'upload'):
        if scan_cancelled and scan_cancelled():
            return {"status": "cancelled"}
        deadline = min(end, time.monotonic() + DIRECTION_SECONDS)
        if deadline <= time.monotonic():
            break
        try:
            observed = []
            value = _measure(direction, deadline, observed, scan_cancelled)
        except (requests.RequestException, OSError):
            continue
        if value is not None:
            result[direction + '_mbps'] = value
            sources.extend(observed or [None])
    if scan_cancelled and scan_cancelled():
        return {"status": "cancelled"}
    interface = _resolve_interface(sources)
    if interface:
        result['interface'] = interface
    if 'download_mbps' in result and 'upload_mbps' in result:
        result['status'] = 'ok'
    return result


def speed_rows(result):
    if not result:
        return []
    if result.get('status') == 'skipped':
        return [('Internet speed', 'Skipped')]
    rows = []
    for direction in ('Download', 'Upload'):
        value = result.get(direction.lower() + '_mbps')
        text = 'Unavailable'
        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
            text = f'{value:.2f} Mbps' if value < 1 else f'{value:.1f} Mbps'
        rows.append(('Internet ' + direction.lower(), text))
    return rows
