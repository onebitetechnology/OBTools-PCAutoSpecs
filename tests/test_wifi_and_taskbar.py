from types import SimpleNamespace
from unittest.mock import Mock, call

from diagnostics import advanced_health
from panels import SystemInfoPanel
from report_formatter import ReportFormatter
from AutoSpecUploaderGUI import _apply_windows_icons


def test_slow_snapshot_is_informational(monkeypatch):
    output = """    Name : Wi-Fi
    Description : Example adapter
    State : connected
    Radio type : 802.11ax
    Receive rate (Mbps) : 6
    Transmit rate (Mbps) : 866.7
    Signal : 95%
"""
    monkeypatch.setattr(advanced_health.subprocess, 'run', Mock(return_value=SimpleNamespace(stdout=output)))
    wifi = advanced_health.collect_wifi_info()
    specs = {'AdvancedHealth': {'wifi': wifi}}
    report = ReportFormatter()
    assert not any('WiFi' in s for s in report._get_critical_issues_list(specs))
    note = report.format_diagnostic_note(specs)
    assert 'VERY LOW' not in note and 'possible adapter issue' not in note
    assert 'WiFi link snapshot' not in note
    assert 'RX 6 Mbps / TX 866.7 Mbps' in report.format_detailed_report(specs)
    panel = Mock()
    SystemInfoPanel._update_network(panel, specs)
    panel._sec_network.add_info_row.assert_any_call('WiFi link snapshot', 'RX 6 Mbps / TX 866.7 Mbps')
    wifi['signal_pct'] = 15
    assert any('VERY WEAK' in s for s in report._get_critical_issues_list(specs))


def test_wifi_fields_use_one_connected_interface(monkeypatch):
    output = """    Name : First
    State : disconnected
    Description : Offline
    Name : Second
    State : connected
    Description : Active
    Receive rate (Mbps) : 1201,5
    Name : Third
    State : connected
    Description : Other
    Transmit rate (Mbps) : 6
"""
    monkeypatch.setattr(advanced_health.subprocess, 'run', Mock(return_value=SimpleNamespace(stdout=output.replace('\n', '\r\n'))))
    wifi = advanced_health.collect_wifi_info()
    assert wifi['adapter_name'] == 'Active' and wifi['tx_rate_mbps'] is None
    assert advanced_health.wifi_link_snapshot(wifi) == 'RX 1201.5 Mbps'


def test_windows_icons_use_both_sizes_and_keep_handles_until_destroyed():
    window, api = Mock(), Mock()
    window.winId.return_value = 123
    api.GetSystemMetrics.side_effect = [16, 32]
    api.LoadImageW.side_effect = [101, 102]
    api.SendMessageW.side_effect = [0, 101, 0, 102]
    _apply_windows_icons(window, api)
    assert api.SendMessageW.call_args_list == [
        call(123, 0x80, 0, 101), call(123, 0x7F, 0, 0),
        call(123, 0x80, 1, 102), call(123, 0x7F, 1, 0)]
    api.DestroyIcon.assert_not_called()
    for connection in window.destroyed.connect.call_args_list:
        connection.args[0]()
    assert api.DestroyIcon.call_args_list == [call(101), call(102)]


def test_usb_host_has_own_taskbar_group(monkeypatch):
    import ctypes
    import sys
    from AutoSpecUploaderGUI import _set_windows_app_id

    shell = Mock()
    shell.SetCurrentProcessExplicitAppUserModelID.return_value = 0
    monkeypatch.setattr(ctypes, 'WinDLL', lambda name: shell, raising=False)
    for host, suffix in [('PCAutoSpecUI.exe', '.USB'), ('pythonw.exe', '')]:
        monkeypatch.setattr(sys, 'executable', host)
        _set_windows_app_id()
        shell.SetCurrentProcessExplicitAppUserModelID.assert_called_with(
            'OneBiteTechnology.PCAutoSpec' + suffix)
