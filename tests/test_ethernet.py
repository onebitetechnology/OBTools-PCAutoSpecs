from unittest.mock import Mock

import pytest

from diagnostics import advanced_health as health
from panels import SystemInfoPanel
from report_formatter import ReportFormatter


def port(**kwargs):
    return dict({'InterfaceDescription': 'USB Dock', 'InterfaceType': 6,
                 'HardwareInterface': True, 'MediaConnectState': 1,
                 'ReceiveLinkSpeed': 2500000000, 'TransmitLinkSpeed': 2500000000}, **kwargs)


def collect(monkeypatch, data):
    monkeypatch.setattr(health, '_run_powershell_json', Mock(return_value=data))
    return health.collect_ethernet_info()


def test_wired_and_internet(monkeypatch):
    result = collect(monkeypatch, [port(), port(InterfaceType=71), port(Virtual=True),
                                   port(Hidden=True), port(HardwareInterface=False),
                                   port(InterfaceDescription='LAN', MediaConnectState=2)])
    assert len(result['ports']) == 2
    specs = {'Network': 'USB Dock - MAC: 00:11 (2 Gbps)',
             'AdvancedHealth': {'ethernet': result, 'internet_speed': {
                 'status': 'ok', 'download_mbps': 370, 'upload_mbps': 120}}}
    note = ReportFormatter().format_diagnostic_note(specs)
    assert 'Ethernet link speed:</strong> 2.5 Gbps' in note
    assert '2 Gbps' not in note and 'Disconnected' in note
    assert 'Internet download:</strong> 370.0 Mbps' in note
    panel = Mock()
    SystemInfoPanel._update_network(panel, specs)
    panel._sec_network.add_info_row.assert_any_call('Ethernet link speed', '2.5 Gbps', bold=True)


@pytest.mark.parametrize('data,expected', [
    (None, 'Unavailable'), ([], 'No adapter detected'),
    ([port(InterfaceAdminStatus=2)], 'Disabled'),
    ([port(MediaConnectState=2)], 'Disconnected'),
    ([port(MediaConnectState=0)], 'Unknown'),
    ([port(ReceiveLinkSpeed=0, TransmitLinkSpeed=2**64-1)], 'Unavailable'),
    ([port(ReceiveLinkSpeed=100000000, TransmitLinkSpeed=1000000000)], 'RX 100 Mbps / TX 1 Gbps')
])
def test_link_states(monkeypatch, data, expected):
    result = collect(monkeypatch, data)
    assert health.ethernet_rows(result)[-1][1] == expected
    assert not ReportFormatter()._get_critical_issues_list({'AdvancedHealth': {'ethernet': result}})
