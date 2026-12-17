from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from diagnostics import internet_speed as speed
from panels import SystemInfoPanel
from report_formatter import ReportFormatter


class Response:
    def __init__(self, body=b'', status=200, **headers):
        self.status_code = status
        self.headers = headers
        self.body = body

    def iter_content(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset:offset + size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


def test_entire_test_payload_is_bounded():
    assert 2 * speed.STREAMS * sum(speed.SIZES) <= 64_000_000


def test_checked_transfers_and_mbps_calculation(monkeypatch):
    def get(self, url, **kwargs):
        assert url == 'https://speed.cloudflare.com/__down'
        assert not self.trust_env and not kwargs['allow_redirects']
        assert set(kwargs['params']) == {'bytes', 'nonce'}
        return Response(b'0' * kwargs['params']['bytes'], **{'Content-Type':'application/octet-stream'})

    def post(self, url, **kwargs):
        assert url == 'https://speed.cloudflare.com/__up'
        assert not self.trust_env and not kwargs['allow_redirects']
        assert isinstance(kwargs['data'], bytes)
        return Response(**{'cf-meta-upload-bytes': str(len(kwargs['data']))})

    monkeypatch.setattr(requests.Session, 'get', get)
    monkeypatch.setattr(requests.Session, 'post', post)
    monkeypatch.setattr(speed, 'SIZES', (100_000,))
    # A stable clock steps only on the coordinating thread.
    from threading import current_thread, main_thread
    ticks = iter([0, 0, 0.25] * 2)
    monkeypatch.setattr(speed, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) if current_thread() is main_thread() else 0))
    for direction in ('download','upload'):
        assert speed._measure(direction, 10) == pytest.approx(9.6)


@pytest.mark.parametrize('response', [
    Response(b'abc', **{'Content-Type':'application/octet-stream'}),
    Response(b'12345', **{'Content-Type':'text/html'}),
    Response(b'12345', status=302, **{'Content-Type':'application/octet-stream'}),
    Response(b'12345', **{'Content-Type':'application/octet-stream', 'Content-Encoding':'gzip'}),
])
def test_incomplete_redirected_or_replaced_response_rejected(response):
    session = Mock()
    session.get.return_value = response
    session.post.return_value = Response(**{'cf-meta-upload-bytes': '2'})
    end = speed.time.monotonic() + 2
    assert not speed._transfer(session, 'download', 5, None, end)
    assert not speed._transfer(session, 'upload', 5, b'12345', end)


def test_offline_is_unavailable_and_not_critical(monkeypatch):
    monkeypatch.setattr(requests.Session, 'get', Mock(side_effect=requests.ConnectionError))
    monkeypatch.setattr(requests.Session, 'post', Mock(side_effect=requests.Timeout))
    result = speed.collect_internet_speed()
    assert result == {'status': 'unavailable'}
    specs = {'AdvancedHealth': {'internet_speed': result}}
    assert not ReportFormatter()._get_critical_issues_list(specs)
    note = ReportFormatter().format_diagnostic_note(specs)
    assert 'Internet download:</strong> Unavailable' in note
    assert 'Internet upload:</strong> Unavailable' in note


def test_partial_result_survives_upload_failure(monkeypatch):
    monkeypatch.setattr(speed, '_measure', Mock(side_effect=[370.24, requests.Timeout()]))
    result = speed.collect_internet_speed()
    assert speed.speed_rows(result) == [('Internet download','370.2 Mbps'),('Internet upload','Unavailable')]


def test_report_and_panel_separate_throughput_from_wifi():
    specs = {'AdvancedHealth': {
        'internet_speed': {'status':'ok','download_mbps':370.1,'upload_mbps':62.3},
        'wifi': {'status':'ok','rx_rate_mbps':6,'tx_rate_mbps':866}}}
    report = ReportFormatter()
    note = report.format_diagnostic_note(specs)
    assert 'Internet download:</strong> 370.1 Mbps' in note
    assert 'Internet upload:</strong> 62.3 Mbps' in note
    assert 'RX 6 Mbps' not in note and 'VERY LOW' not in note
    assert 'RX 6 Mbps' in report.format_detailed_report(specs)
    assert 'Internet download' not in report.format_diagnostic_note(specs, upload_mode='overview')
    panel = Mock()
    SystemInfoPanel._update_network(panel, specs)
    panel._sec_network.add_info_row.assert_any_call('Internet download', '370.1 Mbps', bold=True)
    panel._sec_network.add_info_row.assert_any_call('Internet upload', '62.3 Mbps', bold=True)


def test_cancel_after_download_does_not_start_upload(monkeypatch):
    from threading import Event
    stop = Event()
    def download(direction, *args):
        assert direction == 'download'
        stop.set()
        return 100
    monkeypatch.setattr(speed, '_measure', download)
    assert speed.collect_internet_speed(scan_cancelled=stop.is_set) == {'status':'cancelled'}
