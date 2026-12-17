from types import SimpleNamespace as NS
from unittest.mock import Mock
import ctypes as c

import windows_taskbar as shell
from diagnostics import internet_speed as speed
from panels import SystemInfoPanel
from report_formatter import ReportFormatter


def test_startup_cpu_is_informational():
    formatter = ReportFormatter()
    specs = {'SystemHealth': 'CPU Usage: 25.3% (pre-test baseline) | Memory Usage: 42%'}
    assert '25.3%' not in formatter.format_diagnostic_note(specs)
    assert '25.3%' in formatter.format_detailed_report(specs)
    assert not formatter._get_critical_issues_list(specs)
    assert 'CPU Usage: HIGH' not in formatter.format_diagnostic_note(specs)
    specs['SystemHealth'] = 'CPU Usage: 76% | Memory Usage: 95%'
    assert 'RAM Usage: HIGH' in formatter.format_diagnostic_note(specs)


def test_connection_by_socket_and_separate_section(monkeypatch):
    monkeypatch.setattr(speed.psutil, 'net_if_addrs', lambda: {
        'Wireless': [NS(address='192.0.2.10')], 'Wired': [NS(address='192.0.2.12')]})
    samples = []
    for address in ('192.0.2.10', '192.0.2.12'):
        sock = Mock()
        sock.getsockname.return_value = (address, 5555)
        speed._record_source(NS(raw=NS(connection=NS(sock=sock))), samples)
    assert speed._resolve_interface(samples) == 'Multiple interfaces'
    assert speed._resolve_interface([None]) is None
    advanced = {
        'ethernet': {'ports': [{'interface': 'Wired', 'name': 'LAN', 'state': 'Disconnected'}]},
        'wifi': {'interface': 'Wireless', 'status': 'ok', 'signal_pct': 91},
        'internet_speed': {'status': 'ok', 'download_mbps': 307.2, 'upload_mbps': 124.1}}
    specs = {'AdvancedHealth': advanced}
    for sample, label in zip(samples, ['Wi-Fi', 'Ethernet']):
        advanced['internet_speed']['interface'] = speed._resolve_interface([sample])
        panel = Mock()
        SystemInfoPanel._update_network(panel, specs)
        panel._sec_network.add_info_row.assert_any_call('Internet speed test', label, bold=True)
        note = ReportFormatter().format_diagnostic_note(specs)
        assert 'Internet speed test:' not in note and '307.2 Mbps' in note
        note = ReportFormatter().format_detailed_report(specs)
        assert note.index('Disconnected') < note.index('WiFi Signal') < note.index('Internet speed test:')
        assert f'Internet speed test:</strong> {label} (Cloudflare)' in note


def test_taskbar_writes_and_clears_window_properties(monkeypatch, tmp_path):
    calls = []
    table = (c.c_void_p * 8)()
    store = c.pointer(c.cast(table, c.POINTER(c.c_void_p)))
    def open_store(hwnd, iid, out):
        c.cast(out, c.POINTER(c.c_void_p))[0] = c.cast(store, c.c_void_p)
        return 0
    def write(ptr, key, value):
        calls.append((key.contents.pid, c.wstring_at(value.contents.string) if value.contents.vt else None))
        return 0
    save = c.CFUNCTYPE(c.c_int32, c.c_void_p, c.POINTER(shell.PropertyKey), c.POINTER(shell.Variant))(write)
    release = c.CFUNCTYPE(c.c_uint32, c.c_void_p)(lambda ptr: 1)
    table[6], table[2] = c.cast(save, c.c_void_p), c.cast(release, c.c_void_p)
    monkeypatch.setattr(c, 'WINFUNCTYPE', c.CFUNCTYPE, raising=False)
    monkeypatch.setattr(c, 'WinDLL', lambda _: NS(SHGetPropertyStoreForWindow=open_store), raising=False)
    window = NS(winId=lambda: 42)
    shell.set_taskbar(window, tmp_path)
    assert calls == shell.properties(tmp_path)
    assert calls[1][1].endswith('PCAutoSpec.exe,-1')
    shell.set_taskbar(window, tmp_path, clear=True)
    assert calls[4:] == [(n, None) for n in (5, 4, 3, 2)]
