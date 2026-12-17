import json
from pathlib import Path

import pytest
import hub_registration as hub


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(hub, 'get_app_dir', lambda: str(tmp_path))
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
    assert json.loads(hub.device_file().read_text()) == {'credential': token}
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
