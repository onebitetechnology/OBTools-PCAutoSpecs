import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from scan_policy import NO_INPUT, device_policy, auto_upload_enabled
from inventory_prefetch import FIELDS, StartupInventory
from workers import UploadWorker
from report_formatter import ReportFormatter
from dialogs import StartupDialog, KeyboardTestDialog
from AutoSpecUploaderGUI import MainWindow
import settings
import hub_registration as hub


@pytest.fixture
def gui(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(hub, 'get_app_dir', lambda: str(tmp_path))
    app = QApplication.instance() or QApplication([])
    yield app
    for window in app.topLevelWidgets():
        window.hide()
        window.deleteLater()
    app.processEvents()


@pytest.mark.parametrize('kind', ['Desktop', 'Mini PC'])
def test_desktop_and_override(kind):
    assert device_policy(kind)[1] == {'display', 'keyboard', 'battery'}
    assert not device_policy(kind, 'Laptop')[1]
    assert device_policy('Laptop', 'Desktop')[1] == device_policy(kind)[1]
    assert not device_policy('All-in-One')[1]
    assert not device_policy('Unknown')[1]


def test_inventory_take_once_and_expire():
    inventory = StartupInventory()
    readers = SimpleNamespace(**{name:lambda _: 'result' for _, name in FIELDS})
    readers._get_system_type = lambda _: 'Desktop'
    readers._get_gpu_info = Mock(side_effect=OSError())
    inventory._collect(readers, None)
    assert inventory.progress()[1] == 'Desktop'
    values = inventory.take()
    assert 'Storage' in values and 'GPU' not in values
    assert inventory.take() == {}
    inventory = StartupInventory()
    inventory._collect(readers, None)
    inventory._started -= 301
    assert inventory.take() == {}


def test_startup_modes_and_confirmation(gui):
    dlg = StartupDialog()
    dlg._name_input.setText('Jo')
    assert dlg.upload_scope == 'full'
    dlg._device_choice.setCurrentText('Desktop')
    dlg._ticket_input.setText('202')
    dlg._on_confirm_ticket = Mock()
    dlg._start_btn.click()
    dlg._on_confirm_ticket.assert_called_once()
    assert dlg.result() != StartupDialog.DialogCode.Accepted
    dlg._scan_only.click()
    assert dlg.result() == StartupDialog.DialogCode.Accepted
    assert not dlg.auto_upload and dlg.device_type == 'Desktop'
    dlg._on_confirm_ticket.assert_called_once()


def test_timeout_skips_and_report_contains_exact_reason(gui):
    dialog = KeyboardTestDialog()
    assert dialog._idle.interval() == 300000
    dialog._idle.setInterval(150)
    dialog.open()
    QTest.qWait(85)
    QTest.keyClick(dialog, Qt.Key_A)
    QTest.qWait(90)
    assert dialog.isVisible()
    QTest.qWait(100)
    assert not dialog.isVisible()
    result = dialog.result_data
    assert result['status'] == 'skipped' and result['summary'] == NO_INPUT
    html = ReportFormatter().format_diagnostic_note({'AdvancedHealth': {'keyboard_test': result}})
    assert NO_INPUT in html
    assert 'Keyboard Test: Skipped' not in ReportFormatter()._get_critical_issues_list({'AdvancedHealth': {'keyboard_test': result}})


@pytest.mark.parametrize('gpu', [
    'NVIDIA GeForce RTX 3090', 'RTX3090', 'GTX1080', 'AMD Radeon RX7900 XT',
    'Intel(R) Arc(TM) A770', 'Intel UHD Graphics, NVIDIA GeForce RTX 3060',
])
def test_gpu_detection_without_cpu(gpu):
    assert MainWindow._dedicated_gpu_names({'GPU': gpu})


@pytest.mark.parametrize('gpu', [
    'Unknown', 'Intel UHD Graphics', 'AMD Radeon Graphics', 'Intel Arc Graphics',
    'Microsoft Basic Display Adapter', 'Remote Display NVIDIA RTX 3090',
])
def test_gpu_ignored(gpu):
    assert not MainWindow._dedicated_gpu_names({'GPU': gpu})


def test_gpu_early_acknowledgement_survives_first_scan(scan_window):
    w = scan_window
    w.show()
    gpu = {'GPU': 'RTX3090'}
    w._inventory = Mock()
    w._inventory.snapshot.return_value = (gpu, False)
    w._inventory.progress.return_value = (1, "Laptop", False)
    w._inventory.take.return_value = gpu
    setup = StartupDialog(w)
    setup.open()
    w._refresh_inventory()
    assert w._gpu_banner.isVisible() and setup._gpu_action.isVisible()
    setup._gpu_action.click()
    assert setup.isVisible() and not w._gpu_banner.isVisible()
    setup.reject()
    w._start_spec_collection()
    w._on_specs_collected(gpu)
    assert not w._gpu_banner.isVisible()
    w._keyboard_dialog._skip_btn.click()
    assert not w._gpu_banner.isVisible()
    w._start_spec_collection()
    w._on_specs_collected(gpu)
    assert w._gpu_banner.isVisible()
    w._keyboard_dialog._skip_btn.click()


def test_gpu_acknowledgement_during_keyboard(scan_window):
    w = scan_window
    w.show()
    w._start_spec_collection()
    dialog = w._keyboard_dialog
    w._update_gpu_reminder({'GPU': 'NVIDIA GeForce RTX 3090 - Driver: 123'})
    assert dialog._gpu_action.isVisible()
    assert 'RTX 3090' in w._gpu_detail.text()
    assert 'Driver:' not in w._gpu_detail.text()
    dialog._gpu_action.click()
    assert dialog.isVisible() and w._scan_in_progress and not w._gpu_banner.isVisible()
    w._spec_worker.cancel_scan.assert_not_called()
    w._on_specs_collected({'GPU': 'RTX3090'})
    dialog._skip_btn.click()
    assert not w._gpu_banner.isVisible()
    w._begin_upload.assert_called_once()


def test_gpu_reminder_persists_through_completion(scan_window):
    w = scan_window
    w.show()
    w._device_type = 'Desktop'
    w._start_spec_collection()
    w._on_stress_started()
    w._update_gpu_reminder({'GPU': 'RTX3090'})
    assert w._stress_dialog._gpu_action.isVisible()
    w._on_specs_collected({'GPU': 'RTX3090'})
    assert w._gpu_banner.isVisible() and not w._scan_in_progress
    w._begin_upload.assert_called_once()
    original = dict(w._system_specs)
    w._gpu_ack.click()
    assert not w._gpu_banner.isVisible() and original == w._system_specs


def test_auto_full_report_requires_confirmed_ticket(gui):
    target = {'ticket_number': '101', 'id': '900'}
    assert not auto_upload_enabled(True, '101', {})
    assert not auto_upload_enabled(True, '102', target)
    assert not auto_upload_enabled(False, '101', target)
    window = Mock(_job_quick_upload=False, _auto_upload=True,
                  _job_ticket_id='101', _job_ticket_info=target)
    window._upload_confirmed_results = lambda: MainWindow._upload_confirmed_results(window)
    window._build_specs_with_context.return_value = {'CPU': 'test-cpu'}
    MainWindow._finalize_scan_ready_state(window)
    window._begin_upload.assert_called_once()
    assert window._begin_upload.call_args.args[0] == '101'
    assert window._begin_upload.call_args.kwargs['already_confirmed']


def test_changed_customer_stops_without_writing(gui):
    old = dict(id='100',ticket_number='200',customer_name='A',device='B',target='hash')
    api = Mock()
    api.get_ticket_customer.return_value = {**old, 'customer_name': 'C'}
    worker = UploadWorker(api,'200','html',skip_confirmation=True,confirmed_ticket=old)
    worker.run()
    api.add_diagnostic_note.assert_not_called()


def test_hub_routing_has_no_legacy_fallback(gui,monkeypatch):
    settings.save_settings({'hub_required':True,'api_key':'legacy'})
    monkeypatch.setattr(settings,'get_active_api_key',Mock(side_effect=AssertionError()))
    api = hub.ticket_api(scan_id='fake')
    with pytest.raises(hub.RegistrationError):
        api.get_ticket_customer('100')
    api._request = Mock(side_effect=[
        {'ticket_number':'100','id':'200','target':'fingerprint','customer_name':'Sample','reference':'signed'},
        {'success':True,'noteId':'123'}])
    api.get_ticket_customer('T-100')
    assert api.add_diagnostic_note('200','body')['success']
    assert api._request.call_args.args[0] == {'action':'submit','reference':'signed','scan':'fake','note':'body'}


def test_startup_starts_inventory_before_setup(monkeypatch):
    order = []
    window = Mock()
    window._show_startup_dialog.side_effect = lambda: order.append('dialog')
    monkeypatch.setattr(StartupInventory, 'start', lambda self: order.append('inventory'))
    MainWindow._deferred_startup(window)
    assert order == ['inventory', 'dialog']


def test_fast_start_does_not_wait_or_reuse_late_data():
    from threading import Thread, Event
    entered, release = Event(), Event()
    def blocked(_):
        entered.set()
        release.wait(3)
        return 'late'
    inventory = StartupInventory()
    readers = SimpleNamespace(_get_system_type=lambda _: 'Desktop', _get_os_info=blocked)
    thread = Thread(target=inventory._collect, args=(readers, None))
    thread.start()
    try:
        assert entered.wait(2)
        assert inventory.take() == {'SystemType':'Desktop'}
    finally:
        release.set()
        thread.join(2)
    assert inventory.take() == {}


def test_dismiss_setup_preserves_existing_ticket(gui, monkeypatch):
    from PySide6.QtWidgets import QWidget
    parent = QWidget()
    parent._job_ticket_id = '101'
    parent._maybe_prompt_for_update = Mock()
    parent._setup_update_clicked = Mock()
    parent._show_setup_update = Mock()
    parent._start_spec_collection = Mock()
    monkeypatch.setattr(StartupDialog, 'exec', lambda self: StartupDialog.DialogCode.Rejected)
    MainWindow._show_startup_dialog(parent)
    assert parent._job_ticket_id == '101'
    parent._start_spec_collection.assert_not_called()


def test_compact_setup_enter_starts_local_scan(gui):
    dialog = StartupDialog()
    dialog._name_input.setText('Jo')
    dialog._device_choice.setCurrentText("Laptop")
    dialog.show()
    gui.processEvents()
    assert dialog._name_input.hasFocus()
    dialog._ticket_input.setFocus()
    assert not dialog._advanced.isVisible()
    assert not hasattr(dialog, '_radio_initial')
    QTest.keyClick(dialog._ticket_input, Qt.Key_Return)
    assert dialog.result() == StartupDialog.DialogCode.Accepted
    assert not dialog.ticket_id and not dialog.ticket_info
    assert not dialog.skip_categories


def test_more_options_preserve_selections_and_manual_ticket(gui):
    dialog = StartupDialog()
    dialog._name_input.setText('Jo')
    dialog._device_choice.setCurrentText("Laptop")
    dialog.show()
    dialog._ticket_input.setText('T-101')
    dialog._more.click()
    assert dialog._advanced.isVisible()
    dialog._notes_input.setPlainText('Fan noise')
    dialog._category_checks['cpu'].setChecked(False)
    dialog._more.click()
    dialog._scan_only.click()
    assert dialog.ticket_id == '101' and not dialog.ticket_info
    assert dialog.tech_notes == 'Fan noise'
    assert dialog.skip_categories == {'cpu'}


def test_overview_still_requires_confirmation(gui):
    dialog = StartupDialog()
    dialog._name_input.setText('Jo')
    dialog._device_choice.setCurrentText("Laptop")
    dialog._more.click()
    dialog._overview.click()
    assert dialog.result() != StartupDialog.DialogCode.Accepted
    dialog._ticket_input.setText('101')
    dialog._on_confirm_ticket = Mock()
    dialog._overview.click()
    dialog._on_confirm_ticket.assert_called_once()
    assert dialog.result() != StartupDialog.DialogCode.Accepted


@pytest.mark.parametrize('kind', ['Laptop', 'Desktop', 'Mini PC', 'All-in-One'])
def test_device_preselected_and_override_respected(gui, kind):
    from PySide6.QtWidgets import QWidget
    parent = QWidget()
    parent._inventory = Mock()
    parent._inventory.progress.return_value = (1, kind, True)
    dialog = StartupDialog(parent)
    dialog._name_input.setText('Jo')
    assert dialog._device_choice.currentText() == kind
    assert dialog._scan_only.isEnabled()
    assert not dialog._start_btn.isEnabled()
    assert device_policy('Unknown', kind)[0] == kind
    dialog._scan_only.click()
    assert dialog.device_type == kind


@pytest.mark.parametrize('kind', [None, 'Unknown', 'Unknown (chassis type 1)', 'Laptop (detected by battery)'])
def test_uncertain_device_blocks_scan_and_lookup(gui, kind):
    from PySide6.QtWidgets import QWidget
    parent = QWidget()
    parent._inventory = Mock()
    parent._inventory.progress.return_value = (3, kind, True)
    dialog = StartupDialog(parent)
    dialog._name_input.setText('Jo')
    assert not dialog._start_btn.isEnabled()
    assert 'required' in dialog._device_label.text()
    dialog._ticket_input.setText('101')
    dialog._on_confirm_ticket = Mock()
    dialog._start_btn.click()
    dialog._overview.click()
    dialog._scan_only.click()
    dialog._on_confirm_ticket.assert_not_called()
    dialog._device_choice.setCurrentText('Mini PC')
    assert dialog._start_btn.isEnabled()
    dialog._start_btn.click()
    dialog._on_confirm_ticket.assert_called_once()


def test_late_detection_preserves_manual_choice(gui):
    from PySide6.QtWidgets import QWidget
    parent = QWidget()
    parent._inventory = Mock()
    parent._inventory.progress.return_value = (0, None, False)
    dialog = StartupDialog(parent)
    dialog._device_choice.setCurrentText('Desktop')
    parent._inventory.progress.return_value = (1, 'Laptop', True)
    QTest.qWait(320)
    assert parent._inventory.progress.call_count >= 2
    assert dialog._device_choice.currentText() == 'Desktop'


@pytest.mark.parametrize('space', [40, 800])
def test_more_options_grows_only_downward(gui, monkeypatch, space):
    from PySide6.QtCore import QRect
    dialog = StartupDialog()
    dialog.move(20, 50)
    dialog.show()
    gui.processEvents()
    compact = dialog.frameGeometry()
    bounds = QRect(0, 0, 1024, compact.bottom() + 1 + space)
    monkeypatch.setattr(dialog, '_available_geometry_for_current_display', lambda: bounds)
    for _ in range(2):
        assert dialog._more.arrowType() == Qt.RightArrow
        dialog._more.click()
        assert dialog._more.arrowType() == Qt.DownArrow
        gui.processEvents()
        expanded = dialog.frameGeometry()
        assert expanded.topLeft() == compact.topLeft()
        assert expanded.width() == compact.width()
        assert compact.bottom() < expanded.bottom() < bounds.bottom()
        assert (dialog._setup_scroll.verticalScrollBar().maximum() > 0) == (space == 40)
        assert dialog._start_btn.isVisible() and dialog._scan_only.isVisible()
        dialog._more.click()
        gui.processEvents()
        assert dialog.frameGeometry() == compact


def test_scan_only_ignores_saved_upload_and_ticket(gui, monkeypatch):
    settings.save_settings({'auto_upload': True})
    api = Mock()
    monkeypatch.setattr(hub, 'ticket_api', api)
    dialog = StartupDialog()
    dialog._name_input.setText('Jo')
    dialog._device_choice.setCurrentText('Laptop')
    dialog._ticket_input.setText('101')
    dialog._scan_only.click()
    assert dialog.result() == StartupDialog.DialogCode.Accepted
    assert not dialog.auto_upload and not dialog.quick_upload_requested
    assert dialog.ticket_id == '101' and not dialog.ticket_info
    api.assert_not_called()
    window = Mock(_job_quick_upload=False, _auto_upload=dialog.auto_upload,
                  _job_ticket_id=dialog.ticket_id, _job_ticket_info=dialog.ticket_info)
    window._build_specs_with_context.return_value = {}
    MainWindow._finalize_scan_ready_state(window)
    window._begin_upload.assert_not_called()


@pytest.mark.parametrize('overview', [True, False])
def test_upload_actions_require_confirmation(gui, monkeypatch, overview):
    from PySide6.QtWidgets import QMessageBox
    settings.save_settings({'auto_upload': False})
    api = Mock()
    info = dict(id='900', ticket_number='101', customer_name='Example')
    api.get_ticket_customer.return_value = info
    monkeypatch.setattr(hub, 'ticket_api', lambda: api)
    box = Mock()
    monkeypatch.setattr('dialogs._make_msgbox', lambda *args: box)
    dialog = StartupDialog()
    dialog._name_input.setText('Jo')
    dialog._device_choice.setCurrentText('Desktop')
    if overview:
        dialog._more.click()
    button = dialog._overview if overview else dialog._start_btn
    button.click()
    assert dialog.result() != StartupDialog.DialogCode.Accepted
    api.get_ticket_customer.assert_not_called()
    dialog._ticket_input.setText('101')
    box.exec.return_value = QMessageBox.No.value
    button.click()
    assert dialog.result() != StartupDialog.DialogCode.Accepted
    assert not dialog.ticket_info
    box.exec.return_value = QMessageBox.Yes.value
    button.click()
    if not overview:
        assert not dialog.result()
        button.click()
    assert api.get_ticket_customer.call_count == 2  # Declined once, confirmed once.
    assert dialog.result() == StartupDialog.DialogCode.Accepted
    assert dialog.ticket_info == info
    assert dialog.auto_upload == (not overview)
    assert dialog.quick_upload_requested == overview
    assert bool(dialog.skip_categories) == overview


def test_scan_actions_follow_ticket_and_device_changes(gui):
    dialog = StartupDialog()
    dialog._name_input.setText('Jo')
    dialog._device_choice.setCurrentText("Laptop")
    for ticket, ready in [("", False), ("  ", False), ("T-", False), ("ABC", False),
                          ("101", True), ("", False), (" T-101 ", True)]:
        dialog._ticket_input.setText(ticket)
        assert dialog._scan_only.isEnabled()
        assert dialog._start_btn.isEnabled() == ready
        assert dialog._overview.isEnabled() == ready
    dialog._device_choice.setCurrentIndex(-1)
    assert not dialog._scan_only.isEnabled() and not dialog._start_btn.isEnabled()
    dialog._device_choice.setCurrentText("Desktop")
    assert dialog._scan_only.isEnabled() and dialog._start_btn.isEnabled()
    dialog._ticket_input.clear()
    assert dialog._scan_only.isDefault() and not dialog._start_btn.isEnabled()


@pytest.fixture
def scan_window(gui, monkeypatch):
    monkeypatch.setattr(MainWindow, '_deferred_startup', lambda self: None)
    monkeypatch.setattr(MainWindow, '_start_lhm', lambda self: None)
    monkeypatch.setattr('AutoSpecUploaderGUI.SpecCollectorWorker', Mock())
    window = MainWindow()
    window._device_type = 'Laptop'
    window._job_ticket_id = '101'
    window._job_ticket_info = dict(ticket_number='101', id='900')
    window._auto_upload = True
    window._begin_upload = Mock()
    return window


@pytest.mark.parametrize('keyboard_first', [True, False])
def test_keyboard_and_worker_join_once(scan_window, keyboard_first):
    window = scan_window
    window._start_spec_collection()
    window._spec_worker.start.assert_called_once()
    dialog = window._keyboard_dialog
    assert dialog.isVisible()
    specs = {'CPU':'Example', 'AdvancedHealth':{'other':'kept'}}
    def timeout():
        dialog._idle.timeout.emit()
    def finish_scan():
        window._on_specs_collected(specs)
    first, last = (timeout, finish_scan) if keyboard_first else (finish_scan, timeout)
    first()
    assert window._scan_in_progress
    window._begin_upload.assert_not_called()
    last()
    assert not window._scan_in_progress
    assert window._system_specs['AdvancedHealth']['other'] == 'kept'
    assert window._system_specs['AdvancedHealth']['keyboard_test']['summary'] == NO_INPUT
    window._finish_when_ready()
    window._begin_upload.assert_called_once()
    assert NO_INPUT in window._begin_upload.call_args.args[1]


def test_stress_does_not_cover_keyboard_and_can_be_stopped(scan_window):
    window = scan_window
    window._start_spec_collection()
    dialog = window._keyboard_dialog
    window._on_stress_started()
    window._on_stress_temp(65)
    assert dialog.isVisible() and not window._stress_dialog.isVisible()
    assert '65°C' in dialog._scan_status.text()
    dialog._cancel_stress.click()
    window._spec_worker.cancel_stress_test.assert_called_once()
    dialog._skip_btn.click()
    assert window._stress_dialog.isVisible()
    window._on_stress_finished()
    window._on_specs_collected({'CPU':'Example'})
    assert window._system_specs['KeyboardTest']['summary'] == 'Test skipped'
    window._begin_upload.assert_called_once()


def test_worker_error_closes_keyboard_without_upload(scan_window):
    window = scan_window
    window._start_spec_collection()
    dialog = window._keyboard_dialog
    window._on_specs_error('simulated failure')
    assert not dialog.isVisible() and not dialog._idle.isActive()
    assert not window._scan_in_progress
    window._on_specs_collected({'CPU':'stale result'})
    window._begin_upload.assert_not_called()


@pytest.mark.parametrize('kind,skip,quick', [
    ('Desktop', False, False), ('Mini PC', False, False),
    ('Laptop', True, False), ('Laptop', False, True)])
def test_keyboard_not_started_for_excluded_jobs(scan_window, kind, skip, quick):
    window = scan_window
    window._device_type = kind
    window._job_quick_upload = quick
    if quick:
        window._job_upload_scope = 'overview'
    if skip:
        window._job_skip_cats.add('keyboard')
    window._start_spec_collection()
    assert window._keyboard_dialog is None
    window._quick_upload_system_overview = Mock()
    window._on_specs_collected({'CPU':'Example'})
    assert not window._scan_in_progress
    assert window._quick_upload_system_overview.called == quick


def test_usb_trial_disables_dependency_installs_and_update_polling(gui, tmp_path):
    from diagnostics.advanced_health import _can_auto_install_vendor_deps
    assert not settings.is_usb_trial()
    (tmp_path / 'USB-TEST.txt').touch()
    assert not settings.is_usb_trial()
    (tmp_path / 'python').mkdir()
    (tmp_path / 'python/python312._pth').touch()
    assert settings.is_usb_trial() and not settings.is_configured()
    assert not _can_auto_install_vendor_deps()
    window = Mock()
    MainWindow._deferred_startup(window)
    window._start_startup_update_check.assert_not_called()
    window._show_startup_dialog.assert_called_once()


def test_registration_prompt_readable_and_cancel_keeps_code_private(gui, monkeypatch):
    from PySide6.QtWidgets import QLineEdit, QLabel, QInputDialog, QWidget
    from PySide6.QtGui import QPalette
    from dialogs import _registration_code
    parent = QWidget()
    parent.setStyleSheet('background-color:#111827;color:#111827;')
    def inspect(prompt):
        prompt.ensurePolished()
        label = prompt.findChild(QLabel)
        field = prompt.findChild(QLineEdit)
        assert label.palette().color(QPalette.WindowText).lightness() > 200
        assert field.palette().color(QPalette.Text).lightness() > 200
        assert field.palette().color(QPalette.Base).lightness() < 80
        assert field.echoMode() == QLineEdit.Password
        prompt.setTextValue('test-only')
        return prompt.DialogCode.Rejected
    monkeypatch.setattr(QInputDialog, 'exec', inspect)
    assert _registration_code(parent) is None
    assert parent.findChild(QInputDialog).textValue() == ''


def test_keyboard_completion_matches_scan_actions(gui):
    setup = StartupDialog()
    keyboard = KeyboardTestDialog()
    complete = keyboard._complete_btn
    assert complete.styleSheet() == setup._scan_only.styleSheet() == setup._start_btn.styleSheet()
    assert complete.height() == setup._scan_only.height()
    assert complete.focusPolicy() == Qt.NoFocus


@pytest.mark.parametrize('skip', ['network', 'internet_speed'])
def test_speed_follows_network_and_can_be_skipped_separately(gui, skip):
    d = StartupDialog()
    d._name_input.setText('Jo')
    d._device_choice.setCurrentText('Desktop')
    meter = d._category_checks['internet_speed']
    assert meter.isEnabled() and meter.isChecked()
    d._category_checks[skip].setChecked(False)
    assert meter.isEnabled() == (skip != 'network')
    d._scan_only.click()
    assert 'internet_speed' in d.skip_categories
    assert ('network' in d.skip_categories) == (skip == 'network')


def test_live_setup_preview_before_scan(gui, monkeypatch):
    import AutoSpecUploaderGUI as ui
    from PySide6.QtWidgets import QLabel

    monkeypatch.setattr(ui, 'is_usb_trial', lambda: True)
    monkeypatch.setattr(MainWindow, '_ensure_wifi', lambda self: None)
    monkeypatch.setattr(MainWindow, '_maybe_prompt_for_update', lambda self: None)
    monkeypatch.setattr(StartupInventory, 'start', lambda self: None)
    window = MainWindow()
    window.show()
    observations = []

    def collect():
        inventory = window._inventory
        if not inventory or not window._startup_dialog_open:
            QTimer.singleShot(20, collect)
            return
        fixture = dict(SystemType='Laptop', OS='Windows 11 Pro', CPU='Fixture CPU',
                       LaptopModel='Model X', SerialNumber='ABC', RAM='16 GB',
                       GPU='Graphics', Motherboard='Board', BIOSPair=('Firmware', ['Date: 2026']),
                       Storage='Drive C: 500 GB total')
        readers = SimpleNamespace(**{name: lambda _, k=key: fixture.get(k) for key, name in FIELDS})
        inventory._collect(readers, object())
        inventory._done.set()
        QTimer.singleShot(400, check)

    def check():
        panel = window._info_panel
        observations.append((isinstance(gui.activeModalWidget(), StartupDialog),
                             panel._sec_overview._static_rows['model'].value.text(),
                             panel._sec_cpu._static_rows['cpu'].value.text(),
                             panel._sec_mobo._static_rows['bios'].value.text(),
                             panel._sec_overview._static_rows['health'].value.text(),
                             any('500 GB' in label.text() for label in panel.findChildren(QLabel)),
                             panel._action_btn.isEnabled()))
        window.findChild(StartupDialog).reject()

    QTimer.singleShot(30, collect)
    QTest.qWait(750)
    assert observations == [(True, 'Model X', 'Fixture CPU', 'Firmware', 'On scan', True, False)]
    assert not window._system_specs and not window._scan_in_progress
    assert not window._inventory_timer.isActive()
    assert window._inventory.take()['BIOSPair'][0] == 'Firmware'
    window.close()


def test_registered_settings_keeps_usb_hub_only(gui, monkeypatch):
    from dialogs import SettingsDialog
    hub.device_file().write_text('invalid')
    dialog = SettingsDialog(settings.load_settings())
    assert all(widget.isHidden() for widget in dialog._legacy_widgets)
    assert dialog._api_title.text() == 'Staff Hub'
    dialog._api_key_input.setText('legacy')
    dialog._on_save()
    hub.device_file().unlink()
    assert settings.load_settings()['hub_required']
    assert not settings.load_settings()['api_key']
    assert isinstance(hub.ticket_api(), hub.StaffHubTickets)


def choose_cancel(window):
    box = window._cancel_prompt
    next(button for button in box.buttons() if button.text() == 'Cancel Scan').click()
    QApplication.processEvents()


def test_escape_keeps_keyboard_input_and_continues(scan_window):
    window = scan_window
    window._start_spec_collection()
    keyboard = window._keyboard_dialog
    QTest.keyClick(keyboard, Qt.Key_Escape)
    prompt = window._cancel_prompt
    assert prompt.isVisible() and prompt.defaultButton().text() == 'Keep Testing'
    assert keyboard._required_counts['Esc'] == 1 and not keyboard._idle.isActive()
    window._on_specs_collected({'CPU': 'Example'})
    window._begin_upload.assert_not_called()
    QTest.keyClick(prompt, Qt.Key_Escape)
    assert window._cancel_prompt is None and keyboard._idle.isActive()
    keyboard._skip_btn.click()
    window._begin_upload.assert_called_once()


@pytest.mark.parametrize('confirm', [True, False])
def test_escape_holds_upload_when_collector_finishes_in_prompt(scan_window, confirm):
    window = scan_window
    window._device_type = 'Desktop'
    window._start_spec_collection()
    window._spec_worker.isRunning.return_value = False
    QTest.keyClick(window, Qt.Key_Escape)
    window._on_specs_collected({'CPU':'Example'})
    window._begin_upload.assert_not_called()
    if confirm:
        choose_cancel(window)
        assert not window._system_specs and not window._scan_in_progress
        assert window._info_panel._job_btn.isEnabled()
        window._begin_upload.assert_not_called()
    else:
        window._cancel_prompt.defaultButton().click()
        window._begin_upload.assert_called_once()


@pytest.mark.parametrize('keyboard', [True, False])
def test_escape_during_stress_waits_for_shutdown_then_allows_restart(scan_window, keyboard):
    window = scan_window
    window._device_type = 'Laptop' if keyboard else 'Desktop'
    window._start_spec_collection()
    window._on_stress_started()
    worker = window._spec_worker
    worker.isRunning.return_value = True
    target = window._keyboard_dialog if keyboard else window._stress_dialog
    QTest.keyClick(target, Qt.Key_Escape)
    choose_cancel(window)
    worker.cancel_scan.assert_called_once()
    assert window._scan_in_progress and not window._info_panel._job_btn.isEnabled()
    assert window._keyboard_dialog is None and window._stress_dialog is None
    window._on_specs_collected({'CPU':'late'})
    window._on_specs_error('late')
    worker.isRunning.return_value = False
    QTest.qWait(140)
    assert window._info_panel._job_btn.isEnabled() and not window._system_specs
    assert not window._scan_in_progress
    window._begin_upload.assert_not_called()
    window._device_type = 'Desktop'
    window._start_spec_collection()
    window._on_specs_collected({'CPU':'fresh'})
    assert window._system_specs['CPU'] == 'fresh'


def test_registration_title_cache_and_replacement(gui, monkeypatch):
    import json
    token = 'a' * 43
    monkeypatch.setattr(hub, '_drive_id', lambda: 'drive')
    hub.device_file().write_text(json.dumps(dict(credential=token, drive_v1='drive')))
    monkeypatch.setattr(MainWindow, '_deferred_startup', lambda self: None)
    window = MainWindow()
    monkeypatch.setattr(hub, '_post', lambda **kw: {'label':'USB-01'})
    hub.request_missing_label(window.registration_name_ready.emit)
    for _ in range(50):
        QTest.qWait(10)
        if 'USB-01' in window.windowTitle():
            break
    expected = 'PCAutoSpec - USB-01 - v' + settings.APP_VERSION
    assert window.windowTitle() == window._title_label.text() == expected
    assert MainWindow().windowTitle() == expected
    assert token not in hub._label_path().read_text()
    hub.device_file().write_text(json.dumps(dict(credential='b'*43, drive_v1='drive')))
    window._accept_registration_name(hub._identity(token), 'USB-01')
    assert not hub.cached_label() and 'USB-01' not in MainWindow().windowTitle()


def test_cancel_during_early_collection_releases_com_and_suppresses_result(monkeypatch):
    import sys
    from workers import SpecCollectorWorker
    worker = SpecCollectorWorker()
    fake_com = Mock()
    monkeypatch.setitem(sys.modules, 'pythoncom', fake_com)
    def collect(**kw):
        worker.cancel_scan()
        kw['checkpoint']()
        pytest.fail('Should stop at checkpoint')
    monkeypatch.setattr('system_specs.get_system_specs', collect)
    result = Mock()
    worker.finished.connect(result)
    worker.error.connect(result)
    worker.run()
    fake_com.CoUninitialize.assert_called_once()
    result.assert_not_called()


def test_cancel_before_worker_start_does_no_collection(monkeypatch):
    import sys
    from workers import SpecCollectorWorker
    fake_com = Mock()
    monkeypatch.setitem(sys.modules, 'pythoncom', fake_com)
    worker = SpecCollectorWorker()
    worker.cancel_scan()
    worker.run()
    fake_com.CoInitialize.assert_not_called()


def test_running_collector_cancel_and_keyboard_close(gui, monkeypatch):
    import sys
    from threading import Event
    com = Mock()
    entered, release = Event(), Event()
    def collect(**kw):
        entered.set()
        release.wait(3)
        kw['checkpoint']()
        return {'CPU':'Late'}
    monkeypatch.setitem(sys.modules, 'pythoncom', com)
    monkeypatch.setattr('system_specs.get_system_specs', collect)
    monkeypatch.setattr(MainWindow, '_deferred_startup', lambda self: None)
    monkeypatch.setattr(MainWindow, '_start_lhm', lambda self: None)
    window = MainWindow()
    window._device_type = 'Laptop'
    window._job_ticket_id = '101'
    window._job_ticket_info = dict(ticket_number='101', id='900')
    window._auto_upload = True
    window._begin_upload = Mock()
    window._start_spec_collection()
    try:
        assert entered.wait(2)
        QTest.keyClick(window._keyboard_dialog, Qt.Key_Escape)
        assert QApplication.activeModalWidget() is window._cancel_prompt
        choose_cancel(window)
        assert window._cancelling and window._spec_worker.isRunning()
    finally:
        release.set()
        assert window._spec_worker.wait(3000)
    QTest.qWait(150)
    assert not window._scan_in_progress
    assert window._keyboard_dialog is None
    com.CoUninitialize.assert_called_once()
    window._begin_upload.assert_not_called()


@pytest.mark.parametrize("names", [[], [{"name": "Jo"}, {"name": "Pat"}]])
def test_job_never_defaults_technician(gui, names):
    settings.save_settings(dict(technicians=names, last_tech_name="Jo"))
    d = StartupDialog(prefill_tech_name="Pat")
    d._device_choice.setCurrentText("Desktop")
    d._on_confirm_ticket = Mock()
    d.show()
    gui.processEvents()
    assert not d._scan_only.isEnabled()
    d._ticket_input.setText("101")
    QTest.keyClick(d._ticket_input, Qt.Key_Return)
    assert not d._start_btn.isEnabled() and not d._overview.isEnabled()
    d._on_start(upload=True)
    d._on_start(upload=False)
    assert not d.result()
    d._on_confirm_ticket.assert_not_called()
    if names:
        assert d._name_combo.currentIndex() == -1
        d._name_combo.setCurrentIndex(0)
    else:
        d._name_input.setText("   ")
        assert not d._scan_only.isEnabled()
        d._name_input.setText("Jo")
    assert d._start_btn.isEnabled() and d._overview.isEnabled()
    d._scan_only.click()
    assert d.tech_name == "Jo" and d.result()


@pytest.mark.parametrize("rows", [None, {}, {"u1": "Jo", "u2": "Pat"}])
def test_hub_tech_required_before_confirmation(gui, monkeypatch, rows):
    monkeypatch.setattr(settings, "uses_staff_hub", lambda: True)
    monkeypatch.setattr(hub, "_credential", lambda: "fake")
    monkeypatch.setattr("dialogs.HubTechnicians._load", lambda self: None)
    d = StartupDialog(prefill_tech_name="Jo")
    d._device_choice.setCurrentText("Laptop")
    d._ticket_input.setText("101")
    d._on_confirm_ticket = Mock(side_effect=lambda: d.ticket_info.update(id="123"))
    assert not d._start_btn.isEnabled()
    d._name_input._loaded(hub._identity("fake"), rows)
    d._on_start(upload=True)
    d._on_confirm_ticket.assert_not_called()
    assert not d._scan_only.isEnabled() and not d.result()
    if rows:
        d._name_input.setCurrentIndex(2)
        d._start_btn.click()
        d._on_confirm_ticket.assert_called_once()
        assert not d.result()
        d._start_btn.click()
        assert d.result() and d.tech_name == "Pat" and d.tech_id == "u2"
    else:
        d._name_input.setEditText("Jo")
        assert not d._start_btn.isEnabled()
        d._scan_only.click()
        assert d.result() and d.tech_name == "Jo" and not d.auto_upload


def test_async_roster_and_confirmed_ticket(gui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(settings, "uses_staff_hub", lambda: True)
    monkeypatch.setattr(hub, "_credential", lambda: "fake")
    monkeypatch.setattr(hub, "_post", lambda **kw: {"technicians": [
        {"id": "u1", "displayName": "Jo"}, {"id": "u2", "displayName": "Pat"}]})
    api = Mock()
    api.get_ticket_customer.return_value = dict(id="900", ticket_number="101", customer_name="Example")
    monkeypatch.setattr(hub, "ticket_api", lambda: api)
    box = Mock()
    box.exec.return_value = int(QMessageBox.StandardButton.Yes)
    monkeypatch.setattr("dialogs._make_msgbox", lambda *args: box)
    d = StartupDialog()
    d.show()
    d._device_choice.setCurrentText("Desktop")
    d._ticket_input.setText("101")
    for _ in range(100):
        if d._name_input.isEnabled():
            break
        QTest.qWait(10)
    assert d._name_input.currentText() == "Choose technician"
    QTest.keyClick(d._ticket_input, Qt.Key_Return)
    api.get_ticket_customer.assert_not_called()
    assert not d.result()
    d._name_input.setCurrentIndex(2)
    QTest.keyClick(d._ticket_input, Qt.Key_Return)
    api.get_ticket_customer.assert_called_once_with("101")
    assert not d.result() and d.ticket_info
    assert d._scan_only.isEnabled() and d._start_btn.isEnabled()
    assert d._start_btn.text() == "Scan && Upload"
    QTest.keyClick(d._ticket_input, Qt.Key_Return)
    assert not d.result()
    d._start_btn.click()
    api.get_ticket_customer.assert_called_once_with("101")
    assert d.result() and d.auto_upload and d.tech_name == "Pat"


@pytest.mark.parametrize('mode', ['reuse', 'rescan', 'decline', 'duplicate'])
def test_ticket_after_complete_scan(scan_window, monkeypatch, mode):
    from PySide6.QtWidgets import QMessageBox
    window = scan_window
    window._auto_upload = False
    window._job_ticket_id = ''
    window._job_ticket_info = {}
    window._job_tech_notes = 'Fan noise'
    window._job_skip_cats.add('network')
    window._start_spec_collection()
    window._keyboard_dialog._idle.timeout.emit()
    window._on_specs_collected({'CPU': 'Example'})
    original = window._scan_id
    assert window._completed_scan_at
    window._begin_upload.assert_not_called()
    if mode == 'duplicate':
        window._uploaded_ticket = '102'
        window._begin_upload = MainWindow._begin_upload.__get__(window)
        monkeypatch.setattr('AutoSpecUploaderGUI.ticket_api', Mock(side_effect=AssertionError()))
    api = Mock()
    api.get_ticket_customer.return_value = dict(id='987', ticket_number='102', customer_name='Test')
    monkeypatch.setattr(hub, 'ticket_api', lambda: api)
    box = Mock()
    box.exec.return_value = int(QMessageBox.No if mode == 'decline' else QMessageBox.Yes)
    monkeypatch.setattr('dialogs._make_msgbox', lambda *args: box)
    inventory = Mock()
    monkeypatch.setattr('inventory_prefetch.StartupInventory', inventory)
    def enter(d):
        assert d.reuse_results and not d._device_choice.isEnabled()
        assert d._notes_input.toPlainText() == 'Fan noise'
        assert d._start_btn.text() == 'Upload Existing Results'
        d._ticket_input.setText('102')
        assert not d._start_btn.isEnabled()
        d._name_input.setText('Jo')
        assert d._start_btn.isEnabled() and not d._scan_only.isEnabled()
        if mode == 'rescan':
            d._rescan.click()
            assert d._scan_only.isEnabled() and d._device_choice.isEnabled()
        d._start_btn.click()
        if mode == 'rescan':
            assert not d.result()
            d._start_btn.click()
        return d.result()
    monkeypatch.setattr(StartupDialog, 'exec', enter)
    window._open_job_setup()
    inventory.assert_not_called()
    api.get_ticket_customer.assert_called_once_with('102')
    if mode == 'rescan':
        assert window._scan_id != original and not window._completed_scan_at
        assert window._keyboard_dialog.isVisible()
        window._on_specs_error('stop test')
        return
    assert window._scan_id == original and not window._scan_in_progress
    window._spec_worker.start.assert_called_once()
    assert 'network' in window._job_skip_cats
    if mode == 'decline':
        assert not window._job_ticket_id
        window._begin_upload.assert_not_called()
    elif mode == 'duplicate':
        assert 'Already uploaded' in window._status_bar.currentMessage()
    else:
        window._begin_upload.assert_called_once()
        call = window._begin_upload.call_args
        assert call.args[0] == '102' and call.kwargs['already_confirmed']
        assert NO_INPUT in call.args[1] and 'Jo' in call.args[1]


def test_gpu_first_seen_in_worker(scan_window):
    from workers import SpecCollectorWorker
    window = scan_window
    window.show()
    worker = SpecCollectorWorker()
    window._spec_worker = worker
    window._scan_in_progress = True
    worker.spec_update.connect(window._on_partial_specs)
    worker.log_message.connect(window._on_log_message)
    worker.spec_update.emit({'GPU': 'Intel UHD Graphics'})
    assert window._gpu_banner.isHidden()
    worker.log_message.emit('  Dedicated GPU detected (NVIDIA GeForce RTX 3090) — running stress test...\n')
    assert window._gpu_banner.isVisible() and '3090' in window._gpu_detail.text()
    window._gpu_ack.click()
    worker.spec_update.emit({'GPU': 'NVIDIA GeForce RTX 3090'})
    assert window._gpu_banner.isHidden()
    window._scan_in_progress = False


def test_gpu_partial_before_completion(scan_window):
    from workers import SpecCollectorWorker
    window = scan_window
    window.show()
    worker = SpecCollectorWorker()
    window._spec_worker = worker
    window._scan_in_progress = True
    worker.spec_update.connect(window._on_partial_specs)
    worker.spec_update.emit({'GPU': 'RTX3090'})
    assert window._gpu_banner.isVisible()
    assert window._scan_in_progress and not window._specs_ready
    window._scan_in_progress = False


def test_vram_opt_in(gui):
    dlg = StartupDialog()
    assert not dlg._vram.isChecked()
    dlg._vram.click()
    dlg._category_checks['gpu'].setChecked(False)
    assert not dlg._vram.isEnabled()
    dlg._category_checks['gpu'].setChecked(True)
    dlg._name_input.setText('Jo')
    dlg._device_choice.setCurrentText('Desktop')
    dlg._scan_only.click()
    assert dlg.vram_requested


def test_vram_defers_upload_and_can_stop(scan_window, monkeypatch):
    import workers
    w = scan_window
    monkeypatch.setattr(workers.VramWorker, 'start', lambda self: None)
    w._vram_requested = True
    w._start_spec_collection()
    w._on_specs_collected({'GPU': 'NVIDIA GeForce RTX 3090'})
    assert w._vram_worker is None
    w._keyboard_dialog._idle.timeout.emit()
    worker = w._vram_worker
    w._finish_when_ready()
    w._begin_upload.assert_not_called()
    w._stop_vram.click()
    assert worker.stop.is_set()
    worker.outcome = dict(status='Stopped', reason='Stopped by technician', peak_c=64)
    worker.finished.emit()
    w._begin_upload.assert_called_once()
    assert 'Stopped by technician' in w._begin_upload.call_args.args[1]
    assert not w._scan_in_progress


def test_confirm_change_ticket_then_scan_only(gui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    api = Mock()
    api.get_ticket_customer.side_effect = lambda number: dict(ticket_number=number, id='id' + number)
    monkeypatch.setattr(hub, 'ticket_api', lambda: api)
    box = Mock()
    box.exec.return_value = QMessageBox.Yes.value
    monkeypatch.setattr('dialogs._make_msgbox', lambda *args: box)
    d = StartupDialog()
    d._name_input.setText('Jo')
    d._device_choice.setCurrentText('Desktop')
    for number in ('101', '102'):
        d._ticket_input.setText(number)
        assert not d.ticket_info and not d.ticket_id
        assert d._start_btn.text() == 'Confirm Ticket'
        d._start_btn.click()
        assert not d.result() and d.ticket_id == number
        assert d._start_btn.text() == 'Scan && Upload'
    d._scan_only.click()
    assert d.result() and not d.auto_upload and not d.quick_upload_requested
    assert d.ticket_info['id'] == 'id102' and d.ticket_id == '102'
    assert api.get_ticket_customer.call_count == 2


def test_gpu_results_survive_live_updates_and_clear_on_rescan(scan_window, monkeypatch):
    import workers
    w = scan_window
    monkeypatch.setattr(workers.VramWorker, 'start', lambda self: None)
    w._device_type = 'Desktop'
    w._vram_requested = True
    w._start_spec_collection()
    w._on_specs_collected({'GPU': 'NVIDIA GeForce RTX 3090 (24.0 GB VRAM)'})
    worker = w._vram_worker

    def rows():
        return [(row.label.text(), row.value.text()) for row in w._info_panel._sec_gpu._dynamic_widgets
                if hasattr(row, 'value')]

    assert ('GPU stress test:', 'Running') in rows()
    worker.core = dict(status='Passed', elapsed=21, peak_c=52, peak_load=49, reason='verified')
    worker.core_completed.emit(worker.core)
    assert ('GPU stress test:', 'Passed') in rows() and ('VRAM test:', 'Running') in rows()
    assert not any(label == 'Memory errors:' for label, _ in rows())
    worker.outcome = dict(status='Passed', elapsed=321, peak_c=61, peak_load=98,
                          limit_mib=17253, reason='verified')
    worker.finished.emit()
    w._info_panel.update_gpu_metrics({'temperature': 44, 'utilization': 1})
    assert ('VRAM test:', 'Passed') in rows()
    assert ('Duration:', '5m 21s') in rows()
    assert ('Memory limit:', '16.85 GiB (retry)') in rows()
    assert ('Memory errors:', '0 detected') in rows()
    assert [v for k, v in rows() if k == 'Peak GPU load:'] == ['49%', '98%']
    assert [v for k, v in rows() if k == 'Peak GPU core temp:'] == ['52°C', '61°C']
    w._start_spec_collection()
    assert not any(label in ('GPU stress test:', 'VRAM test:') for label, _ in rows())
    w._on_specs_error('end test')


@pytest.mark.parametrize('status', ['Failed', 'Stopped', 'Incomplete', 'Unavailable'])
def test_gpu_panel_never_reports_clean_memory_without_a_pass(gui, status):
    from panels import SystemInfoPanel
    panel = SystemInfoPanel()
    panel._update_gpu(dict(GPU='RTX 3090', VRAMTest=dict(status=status, reason='test')))
    values = [row.value.text() for row in panel._sec_gpu._dynamic_widgets if hasattr(row, 'value')]
    assert status in values and '0 detected' not in values
    assert ('Detected' in values) == (status == 'Failed')


def test_low_core_load_visible_with_independent_vram_pass(gui):
    from panels import SystemInfoPanel
    panel = SystemInfoPanel()
    panel._update_gpu(dict(GPU='RTX 3090', GPUCoreTest=dict(status='Low load', peak_load=98,
                           average_load=26, reason='Below target'), VRAMTest=dict(status='Passed')))
    rows = {row.label.text(): row.value.text() for row in panel._sec_gpu._dynamic_widgets
            if hasattr(row, 'value')}
    assert rows['GPU stress test:'] == 'Low load'
    assert rows['Peak GPU load:'] == '98%' and rows['Average GPU load:'] == '26%'
    assert rows['VRAM test:'] == 'Passed'


def test_startup_update_runs_after_wifi(monkeypatch):
    order = []
    window = Mock()
    window._ensure_wifi.side_effect = lambda: order.append('wifi')
    window._start_startup_update_check.side_effect = lambda: order.append('check')
    window._show_startup_dialog.side_effect = lambda: order.append('setup')
    monkeypatch.setattr(StartupInventory, 'start', lambda self: None)
    monkeypatch.setattr('AutoSpecUploaderGUI.updates_enabled', lambda: True)
    MainWindow._deferred_startup(window)
    assert order == ['wifi', 'check', 'setup']


def test_startup_retry_limit_and_recovery(scan_window, monkeypatch):
    window = scan_window
    monkeypatch.setattr('AutoSpecUploaderGUI.updates_enabled', lambda: True)
    worker = Mock()
    monkeypatch.setattr('AutoSpecUploaderGUI.UpdateCheckWorker', worker)
    window._on_startup_update_check_finished({'check_failed': True})
    assert window._update_retry.isActive() and window._update_retry.interval() == 15000
    window._update_retry.stop()
    window._update_retry.timeout.emit()
    worker.return_value.start.assert_called_once()
    window._on_startup_update_check_error('timeout')
    assert window._update_retry.isActive() and window._update_retry.interval() == 60000
    window._update_retry.stop()
    window._on_startup_update_check_error('offline')
    assert not window._update_retry.isActive()


def test_setup_update_download_and_install_later(scan_window, monkeypatch):
    w = scan_window
    download = Mock()
    monkeypatch.setattr('AutoSpecUploaderGUI.UpdateDownloadWorker', download)
    box = Mock()
    from PySide6.QtWidgets import QMessageBox
    box.return_value.exec.return_value = QMessageBox.No.value
    monkeypatch.setattr('AutoSpecUploaderGUI._make_msgbox', box)
    def interaction(dlg):
        assert dlg.update_action.isHidden()
        w._on_startup_update_check_finished(dict(available=True, latest_version='next', download_url='url'))
        assert not dlg.update_action.isHidden() and 'next' in dlg.update_action.text()
        box.assert_not_called()
        dlg._ticket_input.setText('123')
        dlg.update_action.click()
        assert not dlg.update_action.isEnabled()
        download.return_value.start.assert_called_once()
        w._on_startup_update_download_error('network')
        assert dlg.update_action.isEnabled() and 'Retry' in dlg.update_action.text()
        dlg.update_action.click()
        w._on_startup_update_download_finished(dict(package_path='package', package_kind='portable'))
        assert 'Install' in dlg.update_action.text()
        box.assert_not_called()
        w._scan_in_progress = True
        dlg.update_action.click()
        box.assert_not_called()
        w._scan_in_progress = False
        dlg.update_action.click()
        box.assert_called_once()
        assert dlg._ticket_input.text() == '123'
        return StartupDialog.DialogCode.Rejected
    monkeypatch.setattr(StartupDialog, 'exec', interaction)
    w._show_startup_dialog()
    box.assert_called_once()
    assert w._setup_window is None


def test_copied_drive_startup_requires_fresh_registration(gui, monkeypatch):
    from AutoSpecUploaderGUI import _verify_startup_drive
    import json
    monkeypatch.setattr(hub, '_drive_id', lambda: 'new')
    hub.device_file().write_text(json.dumps(dict(credential='a'*43, drive_v1='old')))
    prompt = Mock(side_effect=[None, '-'.join(['abcd'] * 8)])
    monkeypatch.setattr('dialogs._registration_code', prompt)
    monkeypatch.setattr('dialogs._registration_message', Mock())
    enroll = Mock(return_value={'credential':'b'*43, 'label':'USB-03'})
    monkeypatch.setattr(hub, '_post', enroll)
    assert not _verify_startup_drive()
    enroll.assert_not_called()
    assert _verify_startup_drive()
    assert _verify_startup_drive()
    assert prompt.call_count == 2
    enroll.assert_called_once_with(code='-'.join(['abcd'] * 8))
    assert hub.cached_label() == 'USB-03'
