import hashlib
import io
from pathlib import Path
import zipfile
from unittest.mock import Mock
import pytest
import settings
import updater


@pytest.fixture
def usb(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(updater, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(updater, 'is_update_supported', lambda: True)
    monkeypatch.setattr(updater, '_is_running_from_removable_location', lambda: False)
    (tmp_path/'python').mkdir()
    (tmp_path/'python/python312._pth').touch()
    (tmp_path/'USB-TEST.txt').touch()
    (tmp_path/'portable-updates.enabled').touch()
    return tmp_path


def test_usb_check_button_and_startup(usb, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from dialogs import SettingsDialog
    from AutoSpecUploaderGUI import MainWindow
    app = QApplication.instance() or QApplication([])
    window = Mock()
    monkeypatch.setattr('inventory_prefetch.StartupInventory.start', lambda self: None)
    MainWindow._deferred_startup(window)
    window._start_startup_update_check.assert_called_once()
    dialog = SettingsDialog()
    assert dialog._check_updates_btn.isEnabled()
    fake = Mock()
    monkeypatch.setattr('dialogs.UpdateCheckWorker', fake)
    dialog._check_updates_btn.click()
    fake.return_value.start.assert_called_once()
    assert not dialog._check_updates_btn.isEnabled()
    dialog._on_update_check_finished(dict(supported=True, latest_version='2.2.45-beta.56', message='Older'))
    assert dialog._check_updates_btn.isEnabled() and dialog._update_status.text() == 'Older'
    dialog.close()
    app.processEvents()


def test_usb_download_and_script(usb, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('PCAutoSpec.exe', b'fixture only')
    data = buf.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    release = dict(tag_name='v2.2.45', assets=[
        dict(name='PCAutoSpec-Setup.exe', browser_download_url='https://example.invalid/install'),
        dict(name='PCAutoSpec-portable.zip', browser_download_url='https://example.invalid/full'),
        dict(name='PCAutoSpec-USB.zip', browser_download_url='https://example.invalid/usb', digest='sha256:'+digest)])
    response = Mock()
    response.json.return_value = [release]
    response.headers = {}
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.iter_content.return_value = [data]
    monkeypatch.setattr(updater.requests, 'get', Mock(return_value=response))
    info = updater.check_for_updates(False)
    assert info['available'] and info['package_kind']=='portable' and info['download_url'].endswith('/usb')
    result = updater.download_update(info)
    path = Path(result['package_path'])
    assert path.parent.parent == usb
    assert updater.check_for_updates(False)['downloaded']
    launch = Mock()
    monkeypatch.setattr(updater.subprocess, 'Popen', launch)
    monkeypatch.setattr(updater.sys, 'platform', 'win32')
    updater.launch_pending_update(str(path), expected_sha256=info['sha256'])
    launch.assert_called_once()
    script = (path.parent/'launch-update.ps1').read_text(encoding='utf-8-sig')
    for required in [str(usb/'PCAutoSpec.exe'), 'settings.json', 'pcautospec-device.json',
                     '.pcautospec-hub-required', '.pcautospec-label.json', 'logs', digest]:
        assert required in script
    path.write_bytes(b'changed')
    with pytest.raises(RuntimeError):
        updater.launch_pending_update(str(path), expected_sha256=info['sha256'])
    launch.assert_called_once()
    response.iter_content.return_value = [b'wrong']
    with pytest.raises(RuntimeError):
        updater.download_update(info)
    release['tag_name']='v2.2.45-beta.56'
    assert not updater.check_for_updates(True)['available']
    release['tag_name']='v2.2.45'
    release['assets'].pop()
    assert not updater.check_for_updates(False)['download_url']


def test_usb_install_retry_in_settings(usb, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    from dialogs import SettingsDialog
    app = QApplication.instance() or QApplication([])
    data = b"verified USB fixture"
    digest = hashlib.sha256(data).hexdigest()
    response = Mock(headers={})
    response.json.return_value = [dict(tag_name='v2.2.46-beta.1', prerelease=True, assets=[
        dict(name='PCAutoSpec-USB.zip', browser_download_url='https://example.invalid/usb',
             digest='sha256:'+digest)])]
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.iter_content.return_value = [data]
    monkeypatch.setattr(updater.requests, 'get', Mock(return_value=response))
    monkeypatch.setattr(updater, '_usb_receipt', None)
    info = updater.check_for_updates(True)
    path = Path(updater.download_update(info)['package_path'])
    worker = Mock()
    monkeypatch.setattr('dialogs.UpdateCheckWorker', worker)
    box = Mock()
    box.exec.return_value = int(QMessageBox.Yes)
    monkeypatch.setattr('dialogs._make_msgbox', lambda *args: box)
    launch = Mock(side_effect=RuntimeError('locked'))
    monkeypatch.setattr('dialogs.launch_pending_update', launch)

    def reopen():
        return SettingsDialog(dict(settings.DEFAULTS, include_beta_updates=True))

    first = reopen()
    first._install_update_btn.click()
    launch.assert_called_once_with(str(path), expected_sha256=digest)
    assert first._install_update_btn.isEnabled()
    first.close()
    second = reopen()
    assert second._install_update_btn.isEnabled()
    worker.assert_not_called()
    second.close()
    # New process: USB metadata alone never authorizes installation.
    updater._usb_receipt = None
    (path.parent/'pending-update.json').write_text('{"version":"9.9.9"}')
    assert not updater.has_usb_candidate(False)
    restored = reopen()
    worker.return_value.start.assert_called_once()
    assert not restored._install_update_btn.isEnabled()
    restored._on_update_check_finished(updater.check_for_updates(True))
    assert restored._install_update_btn.isEnabled()
    path.write_bytes(b'wrong package')
    restored._install_update_btn.click()
    assert worker.return_value.start.call_count == 2
    restored._on_update_check_finished(updater.check_for_updates(True))
    assert not restored._install_update_btn.isEnabled()
    assert restored._download_update_btn.isEnabled()
    restored.close()
    app.processEvents()
