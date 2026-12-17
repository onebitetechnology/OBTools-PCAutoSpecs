from unittest.mock import Mock
from uuid import uuid4

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

import dialogs
import hub_registration as hub
from report_formatter import ReportFormatter
from system_specs import wifi_diagnosis
from test_job_flow import gui, scan_window

PASSWORD = 'Example phrase for testing'


@pytest.fixture
def saved(gui):
    return hub.save_report(str(uuid4()), PASSWORD,
        ReportFormatter().format_diagnostic_note({'CPU': 'Original CPU'}) + '<img src="bad">',
        'Original <Tech>', notes='Check <case>', scanned_at='2026-12-17T12:00:00-07:00')


def test_crypto_vector():
    data = hub._gcm(bytes(32), bytes(12), bytes(16))
    assert data.hex() == 'cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919'
    assert hub._gcm(bytes(32), bytes(12), data[:-16], data[-16:]) == bytes(16)
    with pytest.raises(hub.SavedReportError):
        hub._gcm(bytes(32), bytes(12), data[:-16], bytes(16))


def test_encrypted_copy(saved, tmp_path, monkeypatch):
    assert hub.saved_reports() == [saved]
    blob = saved.read_bytes()
    assert b'Original' not in blob and PASSWORD.encode() not in blob
    with pytest.raises(hub.SavedReportError):
        hub.unlock_report(saved, 'wrong passphrase')
    with pytest.raises(hub.SavedReportError):
        hub.save_report(saved.stem, PASSWORD, 'new report', 'Test')
    new_root = tmp_path / 'another-drive'
    new_root.mkdir()
    saved.parent.rename(new_root / saved.parent.name)
    monkeypatch.setattr(hub, 'get_app_dir', lambda: str(new_root))
    path, = hub.saved_reports()
    report = hub.unlock_report(path, PASSWORD)
    assert 'Original CPU' in report['note']
    assert report['scan'] == saved.stem
    path.write_bytes(blob[:41] + bytes([blob[41] ^ 1]) + blob[42:])
    with pytest.raises(hub.SavedReportError):
        hub.unlock_report(path, PASSWORD)


def test_save_completed_scan(scan_window, monkeypatch):
    w = scan_window
    monkeypatch.setattr(QMessageBox, 'warning', Mock())
    w._device_type = 'Desktop'
    w._auto_upload = False
    w._save_password = PASSWORD
    w._job_tech_name = 'Local Tech'
    w._start_spec_collection()
    w._on_specs_collected({'CPU':'Original CPU', 'AdvancedHealth':{}})
    path, = hub.saved_reports()
    record = hub.unlock_report(path, PASSWORD)
    assert 'Original CPU' in dialogs.deferred_note(record, 'Tech')
    assert record['technician'] == 'Local Tech'
    assert not w._save_password
    w._begin_upload.assert_not_called()


@pytest.mark.parametrize('result', ['sent', 'cancel', 'review', 'revoked'])
def test_saved_workflow(saved, monkeypatch, result):
    identity = hub._identity('a' * 43)
    monkeypatch.setattr(hub, '_credential', lambda: 'a' * 43)
    roster = {'u': 'Tech'}
    monkeypatch.setattr(hub, 'read_technicians', lambda: (identity, roster))
    monkeypatch.setattr(dialogs.HubTechnicians, '_load', lambda self: None)
    monkeypatch.setattr(dialogs, 'report_passphrase', lambda *_: PASSWORD)
    calls = []
    def request(self, payload):
        calls.append(payload)
        if payload['action'] == 'lookup':
            return dict(id='456', ticket_number='123', target='x', reference='y', customer_name='Customer')
        assert hub.saved_reports()[0].suffix == '.review'
        return dict(success=True, noteId='' if result == 'review' else 'receipt')
    monkeypatch.setattr(hub.StaffHubTickets, '_request', request)
    box = Mock()
    def confirm():
        assert len(calls) == 1
        if result == 'revoked':
            roster.clear()
        return (QMessageBox.No if result == 'cancel' else QMessageBox.Yes).value
    box.exec.side_effect = confirm
    monkeypatch.setattr(dialogs, '_make_msgbox', lambda *args: box)
    dlg = dialogs.SavedReportsDialog()
    dlg.tech._loaded(identity, roster)
    dlg._unlock()
    assert 'Original CPU' in dlg.preview.toPlainText()
    dlg.ticket.setText('T-123')
    assert not dlg.send.isEnabled()
    dlg.tech.setCurrentIndex(1)
    assert dlg.send.isEnabled()
    dlg._send()
    for _ in range(500):
        if dlg.worker is None:
            break
        QTest.qWait(10)
    assert dlg.worker is None
    path, = hub.saved_reports()
    if result in ('cancel', 'revoked'):
        assert path == saved and len(calls) == 1
        return
    assert path.suffix == '.' + result
    assert len(calls) == 2 and calls[1]['scan'] == saved.stem
    note = calls[1]['note']
    assert 'Uploaded by: Tech' in note and 'Original &lt;Tech&gt;' in note
    assert '2026-12-17' in note and 'Check &lt;case&gt;' in note and '<img' not in note
    dlg._unlock()
    assert dlg.ticket.text() == '123'
    if result == 'sent':
        assert not dlg.send.isEnabled()
    else:
        monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.No)
        dlg._send()
        assert not dlg.worker and len(calls) == 2


@pytest.mark.parametrize('status,adapters,errors,expected', [
    ('ok', [(22, False)], [], 'ok'),
    ('disconnected', [(0, True)], [], 'disconnected'),
    ('permission_required', [], [], 'permission_required'),
    ('no_adapter', [], [], 'no_adapter'),
    ('no_adapter', None, [], 'interface_unavailable'),
    ('no_adapter', [(22, False)], [], 'disabled'),
    ('no_adapter', [], [dict(name='Wireless AC', error_code=28)], 'driver_missing'),
    ('no_adapter', [], [dict(name='Network Controller', error_code=28)], 'unidentified'),
    ('no_adapter', [(10, False)], [], 'device_error'),
])
def test_wifi(status, adapters, errors, expected):
    wifi = wifi_diagnosis(dict(status=status), adapters, errors)
    assert wifi['status'] == expected
    if 'detail' in wifi:
        html = ReportFormatter().format_diagnostic_note({'AdvancedHealth': {'wifi': wifi}})
        assert wifi['detail'] in html


def test_offline_job_setup(gui, monkeypatch):
    monkeypatch.setattr('settings.uses_staff_hub', lambda: True)
    monkeypatch.setattr(hub, '_credential', lambda: 'a' * 43)
    monkeypatch.setattr(dialogs.HubTechnicians, '_load', lambda self: None)
    monkeypatch.setattr(dialogs, 'report_passphrase', lambda *args, **kw: PASSWORD)
    dlg = dialogs.StartupDialog()
    dlg._name_input.ready.emit('', None)
    dlg._device_choice.setCurrentText('Desktop')
    dlg._name_input.setEditText('Offline Tech')
    dlg._ticket_input.setText('123')
    assert not dlg._offline_label.isHidden()
    assert not dlg._start_btn.isEnabled()
    dlg._more.setChecked(True)
    dlg._save_later.setChecked(True)
    dlg._scan_only.click()
    assert dlg.result() and not dlg.auto_upload and dlg.save_password == PASSWORD
    assert dlg.tech_name == 'Offline Tech' and dlg.ticket_id == '123'


def test_unverified_save_does_not_publish(gui, monkeypatch):
    monkeypatch.setattr(hub.os, 'fsync', Mock(side_effect=OSError('drive full')))
    with pytest.raises(OSError):
        hub.save_report(str(uuid4()), PASSWORD, 'test', 'Test')
    assert not list(hub.report_folder().iterdir())
