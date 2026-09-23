import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import Qt, QRect, QEvent, QPoint
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QScrollArea

import dialogs
from report_formatter import ReportFormatter
from theme import build_stylesheet


@pytest.fixture(scope='module')
def app():
    application = QApplication.instance() or QApplication([])
    application.setStyleSheet(build_stylesheet())
    return application


@pytest.mark.parametrize('key,scan,vk,native,want', [
    (Qt.Key_Control, 0xE01D, 0x11, 0, 'RCtrl'),
    (Qt.Key_Alt, 0xE038, 0x12, 0, 'RAlt'),
    (Qt.Key_Control, 29, 0x11, 0x01000000, 'RCtrl'),
    (Qt.Key_Alt, 56, 0x12, 0x01000000, 'RAlt'),
    (Qt.Key_Control, 29, 0, 0x01000000, 'RCtrl'),
    (Qt.Key_Alt, 56, 0, 0x01000000, 'RAlt'),
    (Qt.Key_Control, 29, 0x11, 0, 'LCtrl'),
    (Qt.Key_Alt, 56, 0x12, 0, 'LAlt'),
    (Qt.Key_AltGr, 0, 0x12, 0, 'RAlt'),
    (Qt.Key_Control, 285, 0x11, 0, 'RCtrl'),
    (Qt.Key_Alt, 3640, 0x12, 0, 'RAlt'),
    (Qt.Key_Control, 0, 0xA3, 0, 'RCtrl'),
    (Qt.Key_Shift, 54, 0x10, 0, 'RShift'),
    (Qt.Key_Meta, 0xE05C, 0, 0, 'RWin'),
])
def test_native_key_events_distinguish_sides(app, key, scan, vk, native, want):
    dialog = dialogs.KeyboardTestDialog()
    event = QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier, scan, vk, native)
    assert dialog._event_to_token(event) == want
    dialog.close()


@pytest.mark.parametrize('size', [(1024, 600), (1093, 614), (1366, 728), (800, 560)])
@pytest.mark.parametrize('kind', ['keyboard', 'report'])
def test_dialog_and_actions_fit_available_display(app, monkeypatch, size, kind):
    available = QRect(100, 50, *size)
    monkeypatch.setattr(dialogs, 'load_settings', lambda: {})
    cls = dialogs.KeyboardTestDialog if kind == 'keyboard' else dialogs.ReportPreviewDialog
    monkeypatch.setattr(cls, '_available_geometry', lambda self: available, raising=False)
    if kind == 'keyboard':
        dialog = cls()
        actions = [dialog._complete_btn, dialog._skip_btn]
    else:
        dialog = cls({}, ReportFormatter(), issues=['Example finding'] * 15)
        actions = [dialog._upload_btn, dialog._copy_btn]
    dialog.show()
    app.processEvents()
    assert available.contains(dialog.frameGeometry())
    for button in actions:
        assert button.isVisible()
        rect = QRect(button.mapTo(dialog, QPoint(0, 0)), button.size())
        assert dialog.rect().contains(rect)
    scrolls = dialog.findChildren(QScrollArea)
    assert scrolls, 'Overflow content needs a scrollable container'
    assert any(s.verticalScrollBar().maximum() > 0 for s in scrolls)
    dialog.close()


def test_left_and_right_modifiers_register_independently(app):
    dialog = dialogs.KeyboardTestDialog()
    for key, scan, vk in [(Qt.Key_Control, 29, 0x11),
                          (Qt.Key_Control, 0xE01D, 0x11),
                          (Qt.Key_Alt, 56, 0x12),
                          (Qt.Key_Alt, 0xE038, 0x12)]:
        QApplication.sendEvent(dialog, QKeyEvent(QEvent.KeyPress, key,
                              Qt.NoModifier, scan, vk, 0))
    for token in ('LCtrl', 'RCtrl', 'LAlt', 'RAlt'):
        assert dialog._required_counts[token] == 1
    assert not dialog._duplicate_keys
    dialog.close()


def test_refit_after_display_work_area_changes(app, monkeypatch):
    area = QRect(0, 0, 1920, 1040)
    monkeypatch.setattr(dialogs.KeyboardTestDialog, '_available_geometry', lambda self: area)
    dialog = dialogs.KeyboardTestDialog()
    dialog.show()
    app.processEvents()
    area = QRect(-1024, 0, 1024, 600)
    dialog._fit_to_screen()
    app.processEvents()
    assert area.contains(dialog.frameGeometry())
    assert dialog._complete_btn.isVisible()
    dialog.close()


def test_storage_warning_visible_without_critical_banner(app, monkeypatch):
    from PySide6.QtWidgets import QLabel
    monkeypatch.setattr(dialogs, 'load_settings', lambda: {})
    specs = {'StorageHealth': [dict(model='Test SSD', status='Good', temperature=57,
                                    percentage_used=16)]}
    formatter = ReportFormatter()
    for dialog in (dialogs.ReportPreviewDialog(specs, formatter),
                   dialogs.ScanSummaryDialog([], specs)):
        text = ' '.join(label.text() for label in dialog.findChildren(QLabel))
        assert '57°C' in text
        assert 'CRITICAL ISSUES' not in text and 'Critical Issues Found' not in text
        assert 'All Clear' not in text
        dialog.close()


def test_packaged_icon_loads_at_windows_sizes(app):
    from PySide6.QtGui import QIcon
    from settings import get_assets_dir
    from pathlib import Path
    icon = QIcon(str(Path(get_assets_dir()) / 'icon.ico'))
    assert not icon.isNull()
    for size in (16, 24, 32, 48, 64, 128, 256):
        assert not icon.pixmap(size, size).isNull()


def test_mixed_summary_keeps_warning_under_separate_heading(app):
    from PySide6.QtWidgets import QLabel
    specs = {'StorageHealth': [dict(model='Test SSD', status='Good', temperature=57)]}
    dialog = dialogs.ScanSummaryDialog(['Real critical fault'], specs)
    labels = [label.text() for label in dialog.findChildren(QLabel)]
    assert '⚠ Scan Findings' in labels
    assert labels.index('Critical Issues') < labels.index('• Real critical fault')
    warning_heading = labels.index('Storage Warnings — review, not critical')
    assert warning_heading > labels.index('• Real critical fault')
    assert '57°C' in labels[warning_heading + 1]
    dialog.close()
