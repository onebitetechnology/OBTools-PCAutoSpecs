import json
from pathlib import Path

import pytest
import hub_registration as hub


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(hub, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(hub, "_windows_drive", lambda directory: (1234, "DRIVE-01"))
    return tmp_path


def test_register_then_check(local, monkeypatch):
    calls = []
    token = 'x' * 43

    def fake(self, url, **kwargs):
        assert url == hub.ENDPOINT and kwargs['allow_redirects'] is False
        assert not self.trust_env
        calls.append(kwargs)
        return type('Result', (), {'status_code': 200, 'json': lambda self: {
            'label': 'Bench', 'credential': token}})()

    monkeypatch.setattr(hub.requests.Session, 'post', fake)
    code = '-'.join(['0123'] * 8)
    assert hub.register(code) == 'Bench'
    assert json.loads(hub.device_file().read_text()) == {'credential': token, 'drive_v1': hub._drive_id()}
    assert hub.check_registration() == 'Bench'
    assert calls[0]['json']['code'] == code
    assert calls[1]['headers']['Authorization'] == 'Bearer ' + token
    assert 'code' not in calls[1]['json']
    assert not (local / 'settings.json').exists()


def test_invalid_replacement_preserves_registration(local, monkeypatch):
    hub.device_file().write_text('original')
    monkeypatch.setattr(hub, '_post', lambda **kwargs: {'credential': 'bad'})
    with pytest.raises(hub.RegistrationError):
        hub.register('-'.join(['abcd'] * 8))
    assert hub.device_file().read_text() == 'original'
    assert list(local.iterdir()) == [hub.device_file()]


def test_no_invalid_credentials_sent(local):
    with pytest.raises(hub.RegistrationError):
        hub.check_registration()
    with pytest.raises(hub.RegistrationError):
        hub.register('short')


def test_credential_excluded_from_update_and_git():
    root = Path(__file__).resolve().parents[1]
    assert hub.NAME in (root / '.gitignore').read_text().splitlines()
    assert any('/XF' in line and hub.NAME in line
               for line in (root / 'src/updater.py').read_text().splitlines())


def test_existing_usb_stays_locked_after_settings_save_and_credential_loss(local, monkeypatch):
    import settings
    from repairdesk_api import RepairDeskAPI
    monkeypatch.setattr(settings, 'get_app_dir', lambda: str(local))
    hub.device_file().write_text('invalid')
    assert settings.uses_staff_hub()
    hub.device_file().unlink()
    settings.save_settings(dict(api_key='old', oauth_access_token='old',
                                technicians=[dict(name='Bench', api_key='old')], store_name='Test'))
    saved = (local/'settings.json').read_text()
    assert 'old' not in saved and json.loads(saved)['hub_required']
    assert settings.load_settings()['store_name'] == 'Test'
    (local/'settings.json').unlink()
    assert isinstance(hub.ticket_api(), hub.StaffHubTickets)
    with pytest.raises(RuntimeError, match='requires Staff Hub'):
        RepairDeskAPI(api_key='old')._request('GET', 'https://example.invalid')


def test_legacy_binds_offline_and_copy_cannot_check_in(local, monkeypatch):
    from unittest.mock import Mock
    import shutil
    post = Mock(side_effect=AssertionError('No network allowed'))
    monkeypatch.setattr(hub.requests.Session, 'post', post)
    old = 'a' * 43
    hub.device_file().write_text(json.dumps(dict(credential=old)))
    hub.cache_label(old, 'USB-02')
    hub.prepare_registration()
    original = hub.device_file().read_bytes()
    assert b'DRIVE-01' not in original and hub.cached_label() == 'USB-02'
    usb = local / 'different-mount'
    usb.mkdir()
    for f in (hub.device_file(), hub._label_path()):
        shutil.copyfile(f, usb / f.name)
    monkeypatch.setattr(hub, 'get_app_dir', lambda: str(usb))
    hub.prepare_registration()
    assert hub._credential() == old
    assert hub.device_file().read_bytes() == original
    monkeypatch.setattr(hub, '_windows_drive', lambda _: (1234, 'DIFFERENT'))
    assert not hub.cached_label()
    for action in (hub.prepare_registration, hub.check_registration, hub.read_technicians,
                   lambda: hub.StaffHubTickets().get_ticket_customer('123'),
                   lambda: hub.StaffHubTickets()._request({'action': 'submit'})):
        with pytest.raises(hub.DriveMismatch):
            action()
    hub.request_missing_label(lambda *_: pytest.fail('copied label'))
    post.assert_not_called()
    assert hub.device_file().read_bytes() == original
    monkeypatch.setattr(hub, '_post', lambda code: {'credential':'b'*43, 'label':'USB-03'})
    assert hub.register('-'.join(['abcd'] * 8)) == 'USB-03'
    hub.prepare_registration()
    assert hub.cached_label() == 'USB-03' and hub._credential() == 'b'*43
    assert (local / hub.NAME).read_bytes() == original


def test_missing_serial_uses_formatted_volume(local, monkeypatch):
    monkeypatch.setattr(hub, '_windows_drive', lambda _: (1122, ''))
    hub.device_file().write_text(json.dumps(dict(credential='a'*43)))
    hub.prepare_registration()
    assert hub._credential() == 'a'*43
    monkeypatch.setattr(hub, '_windows_drive', lambda _: (3344, ''))
    with pytest.raises(hub.DriveMismatch):
        hub.prepare_registration()


def test_migration_failure_does_not_destroy_original(local, monkeypatch):
    from unittest.mock import Mock
    original = json.dumps(dict(credential='a'*43))
    hub.device_file().write_text(original)
    monkeypatch.setattr(hub.os, 'replace', Mock(side_effect=OSError()))
    with pytest.raises(hub.RegistrationError, match='write access'):
        hub.prepare_registration()
    assert hub.device_file().read_text() == original
    assert list(local.iterdir()) == [hub.device_file()]
    monkeypatch.setattr(hub, '_windows_drive', Mock(side_effect=OSError()))
    with pytest.raises(hub.RegistrationError, match='Cannot verify'):
        hub.prepare_registration()
    assert hub.device_file().read_text() == original


def test_storage_descriptor_bounds():
    import struct
    data = bytearray(64)
    struct.pack_into('<I', data, 4, len(data))
    assert hub._descriptor_serial(data) == ''
    struct.pack_into('<I', data, 24, 40)
    data[40:46] = b' abc1 '
    assert hub._descriptor_serial(data) == 'ABC1'
    for offset in (1, 64, 200):
        struct.pack_into('<I', data, 24, offset)
        with pytest.raises(ValueError):
            hub._descriptor_serial(data)


@pytest.mark.skipif(__import__('sys').platform != 'win32', reason='Windows volume query')
def test_windows_volume_query(tmp_path):
    volume, serial = hub._windows_drive(tmp_path)
    assert volume or serial
    assert hub._windows_drive(tmp_path.parent) == (volume, serial)
