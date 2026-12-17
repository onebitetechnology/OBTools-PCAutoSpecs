"""
PC AutoSpec — Automated PC diagnostics for RepairDesk repair shops.
PySide6 GUI: MainWindow, entry point, wiring.

Version 1.0
"""

import sys
import os
import tempfile
import time

# ── Vendor path injection ──────────────────────────────────────────────
# Adds the USB's vendor/ folder to sys.path so bundled packages (wmi, etc.)
# are available without requiring pip install on the customer's machine.
def _inject_vendor_path():
    if getattr(sys, 'frozen', False):
        # Frozen exe: vendor/ sits next to the exe
        base = os.path.dirname(sys.executable)
    else:
        # Source mode: vendor/ sits at project root (one level above src/)
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    vendor = os.path.join(base, 'vendor')
    if os.path.isdir(vendor) and vendor not in sys.path:
        sys.path.insert(0, vendor)

_inject_vendor_path()
# ──────────────────────────────────────────────────────────────────────
import logging
from pathlib import Path
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, QLockFile, QEvent, Signal
from PySide6.QtGui import QPalette, QColor
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QSplitter, QStatusBar, QFrame, QMessageBox,
)

from theme import COLORS, build_stylesheet
from settings import (
    APP_NAME, APP_VERSION, load_settings, is_configured, is_first_run_setup_complete, is_usb_trial, updates_enabled,
    get_app_dir, get_assets_dir, get_lhm_path,
    DEFAULT_UPLOAD_SCOPE, UPLOAD_SCOPE_OVERVIEW, UPLOAD_SCOPE_FULL,
)
from log_safety import install_credential_filter
import hub_registration
from hub_registration import ticket_api
from scan_policy import auto_upload_enabled, device_policy
from uuid import uuid4
from report_formatter import ReportFormatter
from panels import SystemInfoPanel, ActivityLogPanel
from dialogs import (
    SettingsDialog, ReportPreviewDialog, WelcomeDialog, StressTestDialog,
    KeyboardTestDialog,
    ScanSummaryDialog, StartupDialog, _make_msgbox,
)
from updater import launch_pending_update
from workers import (
    VramWorker,
    SpecCollectorWorker, UploadWorker, GpuMonitorWorker,
    UpdateCheckWorker, UpdateDownloadWorker,
)
from system_specs import start_drive_extended_test, get_drive_extended_test_status


_APP_INSTANCE_LOCK = None


# ─── Logging ──────────────────────────────────────────────────────────

def _get_safe_windows_workdir():
    """Return a local Windows directory safe for detached helper processes."""
    candidates = [
        os.environ.get('SYSTEMROOT'),
        os.environ.get('WINDIR'),
        tempfile.gettempdir(),
        r'C:\Windows',
    ]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            return candidate
    return None

from log_integrity import warn_previous_log, finalize_log

def setup_logging():
    """Set up file + console logging. Logs save to a logs/ folder next to the exe on the USB."""
    log_dir = Path(get_app_dir()) / 'logs'
    log_dir.mkdir(parents=True, exist_ok=True)

    log_file = log_dir / (
        f"AutoSpecUploader_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{os.getpid()}.log")

    detailed = logging.Formatter(
        '%(asctime)s | %(levelname)-8s | '
        '[%(name)s:%(funcName)s:%(lineno)d] | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S')
    console = logging.Formatter(
        '%(asctime)s - %(levelname)s - %(message)s',
        datefmt='%H:%M:%S')

    fh = logging.FileHandler(log_file, encoding='utf-8')
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(detailed)

    ch = logging.StreamHandler(sys.stderr)
    ch.setLevel(logging.INFO)
    ch.setFormatter(console)

    install_credential_filter(fh, ch)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.handlers.clear()
    root.addHandler(fh)
    root.addHandler(ch)

    # Suppress urllib3 connection logs — they contain full URLs including API keys
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)

    logging.info(f"Logging initialized - Log file: {log_file}")
    warn_previous_log(log_file)
    return log_file


def check_admin_privileges():
    if sys.platform != 'win32':
        return True
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def acquire_single_instance_lock():
    """Prevent multiple copies of the app from running at the same time."""
    global _APP_INSTANCE_LOCK

    lock_root = Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir())
    lock_root.mkdir(parents=True, exist_ok=True)
    lock_path = lock_root / "PCAutoSpec.lock"

    lock = QLockFile(str(lock_path))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        return None

    _APP_INSTANCE_LOCK = lock
    return lock


# ─── Main Window ──────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    """Top-level application window."""

    registration_name_ready = Signal(str, str)
    gpu_reminder_changed = Signal(str)

    def __init__(self, log_file=None):
        super().__init__()
        logging.info("Initializing AutoSpecUploaderGUI")

        self._log_file = log_file
        logging.debug("__init__: loading settings")
        self._settings = load_settings()
        logging.debug("__init__: init API")
        self._upload_active = False
        self._auto_upload = False
        self._device_type = "Auto"
        self._system_specs = {}
        self._completed_scan_at = None
        self._save_password = None
        self._saved_scan = None
        self._delivery_uncertain = False
        self._offline_scan = False
        self._gpu_worker = None
        from pawnio_session import PawnSession
        self._pawn_session = PawnSession()
        self._inventory = None
        self._inventory_timer = QTimer(self)
        self._inventory_timer.timeout.connect(self._refresh_inventory)
        self._inventory_count = -1
        self._lhm_process = None  # LibreHardwareMonitor subprocess
        self._lhm_launched = False
        self._lhm_wait_timer = None
        self._lhm_wait_deadline = None
        self._lhm_warning_deadline = None
        self._lhm_warning_shown = False
        self._lhm_retry_count = 0
        self._lhm_last_launch_attempt = 0.0
        self._scan_in_progress = False
        self._cancel_prompt = None
        self._cancelling = False
        self._keyboard_dialog = None
        self._stress_dialog = None
        self._keyboard_result = None
        self._specs_ready = False
        self._startup_update_check_worker = None
        self._startup_update_download_worker = None
        self._setup_window = None
        self._update_retry = QTimer(self)
        self._update_retry.setSingleShot(True)
        self._update_retry.timeout.connect(self._start_startup_update_check)
        self._update_retries = iter((15000, 60000))
        self._startup_update_info = None
        self._startup_update_prompt_shown = False
        self._startup_dialog_open = False
        self._vram_worker = None
        self._vram_requested = False
        self._gpu_reminder = ""
        self._gpu_acknowledged = False

        # Job context — set by StartupDialog, carried into scan + report
        self._job_tech_name     = ''
        self._job_ticket_id     = ''
        self._job_ticket_info   = {}
        self._job_upload_scope  = DEFAULT_UPLOAD_SCOPE
        self._job_tech_notes    = ''
        self._job_skip_cats     = set()   # category keys to skip
        self._job_quick_upload  = False

        self.registration_name_ready.connect(self._accept_registration_name)
        self.resize(1500, 900)
        self.setMinimumSize(1300, 750)

        assets = Path(get_assets_dir())
        self.setWindowIcon(_app_icon())

        # ── Central widget ────────────────────────────────────────
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # ── Header bar ────────────────────────────────────────────
        header = QFrame()
        header.setObjectName("header")
        header.setFixedHeight(64)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(25, 8, 25, 8)
        h_layout.setSpacing(0)

        # Logo
        logo_label = QLabel()
        logo_path = assets / 'bw-logo.jpg'
        if logo_path.exists():
            from PySide6.QtGui import QPixmap
            pixmap = QPixmap(str(logo_path))
            logo_label.setPixmap(
                pixmap.scaledToHeight(48, Qt.SmoothTransformation))
        logo_label.setContentsMargins(0, 0, 12, 0)
        h_layout.addWidget(logo_label)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self._title_label = title_lbl = QLabel()
        title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._show_registration_name(hub_registration.cached_label())
        title_lbl.setStyleSheet(
            f"color: {COLORS['header_text']}; font-size: 15px; "
            f"font-weight: bold;")
        title_col.addWidget(title_lbl)

        subtitle = QLabel("Automated PC diagnostics and RepairDesk upload")
        subtitle.setStyleSheet(
            f"color: {COLORS['text_secondary']}; font-size: 11px;")
        subtitle.setTextFormat(Qt.TextFormat.PlainText)
        self._subtitle = subtitle
        title_col.addWidget(subtitle)
        h_layout.addLayout(title_col)

        h_layout.addStretch()

        self._hub_status = QLabel()
        self._hub_status.setStyleSheet(f"color: {COLORS['warning']};")
        h_layout.addWidget(self._hub_status)
        self._save_btn = QPushButton("Save Report")
        self._save_btn.setToolTip("Save an encrypted copy beside PCAutoSpec for upload on another PC.")
        self._save_btn.clicked.connect(lambda: self._save_current())
        self._save_btn.setEnabled(False)
        self._saved_btn = QPushButton("Saved Reports")
        self._saved_btn.clicked.connect(self._browse_saved)
        for action in (self._save_btn, self._saved_btn):
            action.setObjectName("secondary")
            h_layout.addWidget(action)
        settings_btn = QPushButton("\u2699  Settings")
        settings_btn.setObjectName("secondary")
        settings_btn.setFixedHeight(40)
        settings_btn.setCursor(Qt.PointingHandCursor)
        settings_btn.setToolTip("Settings")
        settings_btn.clicked.connect(self._open_settings)
        h_layout.addWidget(settings_btn)

        root_layout.addWidget(header)

        # A permanent row in the window, never a separate timed popup.
        self._gpu_banner = QFrame()
        self._gpu_banner.setObjectName("gpuBanner")
        self._gpu_banner.setStyleSheet("""
            QFrame#gpuBanner { background: #422712; border-bottom: 1px solid #bd6a22; }
            QLabel { background: transparent; border: none; color: #ffdfba; }
            QPushButton { background: #ffb25c; color: #291605; border: none;
                          border-radius: 5px; font-weight: bold; padding: 8px 16px; }
            QPushButton:hover { background: #ffcb8d; }
        """)
        row = QHBoxLayout(self._gpu_banner)
        row.setContentsMargins(22, 10, 22, 10)
        row.setSpacing(18)
        title = QLabel("GPU stress test required")
        title.setStyleSheet("color: #ffb25c; font-size: 15px; font-weight: bold;")
        row.addWidget(title)
        self._gpu_detail = QLabel()
        self._gpu_detail.setTextFormat(Qt.PlainText)
        self._gpu_detail.setWordWrap(True)
        row.addWidget(self._gpu_detail, 1)
        self._gpu_ack = QPushButton("Acknowledge")
        self._gpu_ack.setCursor(Qt.PointingHandCursor)
        self._gpu_ack.setToolTip("Dismiss the reminder without marking the test as passed.")
        self._gpu_ack.clicked.connect(self._acknowledge_gpu)
        row.addWidget(self._gpu_ack)
        self._gpu_banner.hide()
        root_layout.addWidget(self._gpu_banner)

        # ── Content area (splitter) ───────────────────────────────
        content = QWidget()
        content.setStyleSheet(f"background-color: {COLORS['bg_panel']};")
        c_layout = QHBoxLayout(content)
        c_layout.setContentsMargins(20, 20, 20, 20)
        c_layout.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(1)

        self._info_panel = SystemInfoPanel()
        self._log_panel = ActivityLogPanel()

        splitter.addWidget(self._info_panel)
        splitter.addWidget(self._log_panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([800, 640])

        c_layout.addWidget(splitter)
        root_layout.addWidget(content, 1)

        # ── Status bar ────────────────────────────────────────────
        self._status_bar = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._status_bar.showMessage("Ready")
        self._stop_vram = QPushButton("Stop GPU tests")
        self._stop_vram.clicked.connect(self._stop_vram_test)
        self._status_bar.addPermanentWidget(self._stop_vram)
        self._stop_vram.hide()
        self._cancel_hint = QPushButton("Cancel scan  (Esc)")
        self._cancel_hint.setObjectName("secondary")
        self._cancel_hint.clicked.connect(self._ask_cancel_scan)
        self._status_bar.addPermanentWidget(self._cancel_hint)
        self._cancel_hint.hide()

        # ── Signal wiring ─────────────────────────────────────────
        self._info_panel.preview_requested.connect(self._on_preview)
        self._info_panel.job_setup_requested.connect(self._open_job_setup)
        self._info_panel.drive_extended_test_requested.connect(self._on_drive_extended_test_requested)


        # ── Defer all startup work until after event loop begins ────
        QTimer.singleShot(100, self._deferred_startup)

    # ── Deferred Startup ─────────────────────────────────────────

    def _show_registration_name(self, label):
        title = ' - '.join(part for part in ('PCAutoSpec', label, f'v{APP_VERSION}') if part)
        self.setWindowTitle(title)
        self._title_label.setText(title)
        self._title_label.setToolTip(title)

    def _accept_registration_name(self, identity, label):
        if hub_registration.accept_label(identity, label):
            self._show_registration_name(label)

    def _deferred_startup(self):
        """
        Run after the event loop starts and window is visible.
        Keeps __init__ clean so Qt doesn't crash on pre-show widget calls.
        """
        try:
            from inventory_prefetch import StartupInventory
            self._inventory = StartupInventory()
            self._inventory.start()
            self._inventory_timer.start(200)
            if not hub_registration.cached_label():
                hub_registration.request_missing_label(self.registration_name_ready.emit)
            try:
                self._ensure_wifi()
            except Exception as exc:
                logging.warning("Startup Wi-Fi setup unavailable (%s)", type(exc).__name__)
            if updates_enabled():
                self._start_startup_update_check()
            self._show_startup_dialog()

        except Exception as e:
            logging.error(f"Deferred startup error: {e}", exc_info=True)
            self._show_startup_dialog()

    def _refresh_inventory(self):
        # Qt runs this timer even in the modal Job Setup event loop. Never
        # replace a finished report with partial data when setting up a new job.
        if self._inventory is None or self._scan_in_progress or self._system_specs:
            self._inventory_timer.stop()
            return
        values, done = self._inventory.snapshot()
        if done:
            self._inventory_timer.stop()
            logging.info("Startup inventory completed with %d details", len(values))
        if done or len(values) != self._inventory_count:
            self._update_gpu_reminder(values)
            self._info_panel.show_inventory(values, done)
            self._inventory_count = len(values)

    # ── WiFi Auto-Connect ─────────────────────────────────────────

    def _ensure_wifi(self):
        """Connect to shop WiFi if no internet is available."""
        from config import load_settings
        from wifi_connect import ensure_internet
        s = load_settings()
        if not s.get('wifi_auto_connect', True):
            return
        ssid = s.get('wifi_ssid', '').strip()
        password = s.get('wifi_password', '').strip()
        if not ssid:
            return

        def _log(msg):
            logging.info(msg)

        result = ensure_internet(ssid, password, log_callback=_log)
        if not result['connected']:
            logging.warning(f"WiFi auto-connect failed: {result['message']}")

    # ── LibreHardwareMonitor ──────────────────────────────────────

    def _write_lhm_config(self):
        """
        Ensure LHM config at %AppData%/LibreHardwareMonitor/LibreHardwareMonitor.config
        has the web server enabled on port 8085.
        Only modifies web server keys — leaves all other LHM settings untouched.
        """
        try:
            import xml.etree.ElementTree as ET
            appdata = os.environ.get('APPDATA', '')
            if not appdata:
                return
            lhm_dir = os.path.join(appdata, 'LibreHardwareMonitor')
            os.makedirs(lhm_dir, exist_ok=True)
            config_path = os.path.join(lhm_dir, 'LibreHardwareMonitor.config')

            # Load existing config or create minimal one
            if os.path.isfile(config_path):
                try:
                    tree = ET.parse(config_path)
                    root = tree.getroot()
                except ET.ParseError:
                    # Corrupted config — start fresh
                    root = ET.fromstring('<configuration><appSettings></appSettings></configuration>')
                    tree = ET.ElementTree(root)
            else:
                root = ET.fromstring('<configuration><appSettings></appSettings></configuration>')
                tree = ET.ElementTree(root)

            app_settings = root.find('appSettings')
            if app_settings is None:
                app_settings = ET.SubElement(root, 'appSettings')

            # Only patch the web server keys
            web_keys = {
                'webServerActive': 'true',
                'webServerPort': '8085',
                'webServerListenerPrefix': 'http://localhost:8085/',
            }
            for key, value in web_keys.items():
                elem = app_settings.find(f".//add[@key='{key}']")
                if elem is not None:
                    elem.set('value', value)
                else:
                    ET.SubElement(app_settings, 'add', key=key, value=value)

            tree.write(config_path, encoding='utf-8', xml_declaration=True)
            logging.info(f"LHM config patched (web server enabled) at: {config_path}")
        except Exception as e:
            logging.warning(f"Could not patch LHM config: {e}")

    def _start_lhm(self, show_window=False):
        """Launch LibreHardwareMonitor silently for CPU temperature reading."""
        lhm_path = get_lhm_path()
        if not os.path.isfile(lhm_path):
            self._log_panel.append(
                "  ⚠ LibreHardwareMonitor.exe not found in assets — "
                "CPU temperature unavailable\n", 'warning')
            logging.warning(f"LHM not found at: {lhm_path}")
            return

        # If LHM is already serving data or already running, reuse it.
        if self._is_lhm_web_server_available():
            logging.info("LibreHardwareMonitor web server already available — reusing existing instance")
            self._lhm_process = None
            self._lhm_launched = False
            return

        running_count = self._count_running_lhm_processes()
        if running_count is None or running_count > 0:
            logging.info(
                f"LibreHardwareMonitor already running ({running_count} instance(s)) — "
                "reusing existing process"
            )
            self._lhm_process = None
            self._lhm_launched = False
            return

        if not self._pawn_session.prepare(lhm_path):
            self._log_panel.append("  PawnIO not available. Continuing without hardware temperature sensors.\n", 'warning')
            return

        # Write config first so web server is enabled when LHM launches
        self._write_lhm_config()
        try:
            import subprocess
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 1 if show_window else 2  # normal if retrying after installer prompt
            self._lhm_process = subprocess.Popen(
                [lhm_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                startupinfo=si,
            )
            logging.info(f"LibreHardwareMonitor launched minimized (PID {self._lhm_process.pid})")
            self._lhm_launched = True
            self._lhm_last_launch_attempt = time.monotonic()
        except Exception as e:
            self._log_panel.append(
                f"  ⚠ Could not launch LibreHardwareMonitor — "
                f"CPU temperature unavailable ({e})\n", 'warning')
            logging.warning(f"Failed to launch LHM: {e}")
            self._lhm_process  = None
            self._lhm_launched = False
            self._lhm_last_launch_attempt = time.monotonic()

    def _is_lhm_web_server_available(self):
        """True when LHM's local web server is already serving sensor data."""
        try:
            import json
            import urllib.request

            req = urllib.request.Request(
                "http://localhost:8085/data.json",
                headers={"User-Agent": "PCAutoSpec"},
            )
            with urllib.request.urlopen(req, timeout=2) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            return bool(data.get('Children'))
        except Exception:
            return False

    def _count_running_lhm_processes(self):
        """Count running LibreHardwareMonitor processes without shelling out."""
        try:
            import psutil

            count = 0
            for proc in psutil.process_iter(['name', 'exe']):
                try:
                    name = (proc.info.get('name') or '').lower()
                    exe = (proc.info.get('exe') or '').lower()
                    if 'librehardwaremonitor' in name or 'librehardwaremonitor' in exe:
                        count += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return count
        except Exception as e:
            logging.debug(f"Could not count running LHM processes: {e}")
            return None

    def _stop_lhm(self):
        """Terminate LibreHardwareMonitor if we launched it."""
        if self._lhm_process:
            try:
                self._lhm_process.terminate()
                self._lhm_process.wait(timeout=3)
                logging.info("LibreHardwareMonitor terminated")
            except Exception as e:
                logging.debug(f"LHM termination issue: {e}")
                try:
                    self._lhm_process.kill()
                    self._lhm_process.wait(timeout=3)
                except Exception:
                    pass
            self._lhm_process = None

    def _eject_usb(self):
        """
        Attempt to safely eject the USB drive the app is running from.
        Uses PowerShell ShellApplication.Namespace().Self.InvokeVerb("Eject")
        — same as right-clicking the drive in Explorer and choosing Eject.
        Only runs if the app is on a removable drive.
        """
        import subprocess
        try:
            app_dir = get_app_dir()
            drive = os.path.splitdrive(app_dir)[0]  # e.g. "E:"
            if not drive:
                logging.info("USB eject: could not determine drive letter — skipping")
                return

            # Check drive type: 2 = Removable (USB), 3 = Fixed (HDD/SSD)
            ps_check = f"""
            $drive = Get-PSDrive -Name '{drive[0]}' -ErrorAction SilentlyContinue
            if ($drive) {{
                $type = (Get-WmiObject Win32_LogicalDisk -Filter "DeviceID='{drive}'").DriveType
                Write-Output $type
            }}
            """
            result = subprocess.run(
                ['powershell', '-NoProfile', '-Command', ps_check],
                capture_output=True, text=True, timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
                cwd=_get_safe_windows_workdir()
            )
            drive_type = result.stdout.strip()
            if drive_type != '2':
                logging.info(f"USB eject: drive {drive} is type {drive_type} (not removable) — skipping")
                return

            # Issue eject via Shell.Application
            ps_eject = f"""
            $shell = New-Object -ComObject Shell.Application
            $drive = $shell.Namespace('{drive}\\')
            if ($drive) {{ $drive.Self.InvokeVerb('Eject') }}
            """
            subprocess.run(
                ['powershell', '-NoProfile', '-Command', ps_eject],
                capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW,
                cwd=_get_safe_windows_workdir()
            )
            logging.info(f"USB eject command issued for drive {drive}")

        except Exception as e:
            logging.warning(f"USB eject failed: {e}")

    def _begin_lhm_sensor_wait(self):
        """Poll for the LHM web server without blocking the UI."""
        if self._is_lhm_web_server_available():
            logging.info("LHM web server already responding — CPU temp available")
            return

        if self._lhm_wait_timer is not None:
            return

        self._lhm_warning_shown = False
        self._lhm_retry_count = 0
        now = time.monotonic()
        self._lhm_warning_deadline = now + 12
        self._lhm_wait_deadline = now + 90
        self._lhm_wait_timer = QTimer(self)
        self._lhm_wait_timer.setInterval(2000)
        self._lhm_wait_timer.timeout.connect(self._poll_lhm_sensor_ready)
        self._lhm_wait_timer.start()
        logging.info("Polling for LHM web server in the background...")
        self._status_bar.showMessage("Starting temperature monitor...")

    def _poll_lhm_sensor_ready(self):
        """Background poll for LHM readiness so startup never gets stuck."""
        import urllib.request
        now = time.monotonic()
        try:
            req = urllib.request.Request(
                "http://localhost:8085/data.json",
                headers={"User-Agent": "PCAutoSpec"})
            with urllib.request.urlopen(req, timeout=2) as resp:
                import json
                data = json.loads(resp.read().decode('utf-8'))
                if data.get('Children'):
                    logging.info("LHM web server responding — CPU temp available")
                    self._finish_lhm_sensor_wait()
                    self._status_bar.showMessage("Temperature monitor ready")
                    return
        except Exception:
            pass

        if (
            self._count_running_lhm_processes() == 0
            and self._lhm_retry_count < 4
            and (now - self._lhm_last_launch_attempt) >= 8
        ):
            self._lhm_retry_count += 1
            logging.info(
                f"LHM still not ready — retrying launch (attempt {self._lhm_retry_count}/4)"
            )
            self._start_lhm(show_window=self._lhm_warning_shown)

        if (
            not self._lhm_warning_shown
            and self._lhm_warning_deadline
            and now >= self._lhm_warning_deadline
        ):
            self._lhm_warning_shown = True
            self._status_bar.showMessage("Waiting for temperature sensors — scan will continue")
            return

        if self._lhm_wait_deadline and now < self._lhm_wait_deadline:
            return

        self._finish_lhm_sensor_wait()
        logging.warning("LHM web server unavailable — CPU temp will be unreliable")
        self._status_bar.showMessage("Temperature monitor unavailable — scan will continue")

    def _finish_lhm_sensor_wait(self):
        """Stop any in-progress LHM readiness polling."""
        if self._lhm_wait_timer is not None:
            self._lhm_wait_timer.stop()
            self._lhm_wait_timer.deleteLater()
            self._lhm_wait_timer = None
        self._lhm_wait_deadline = None
        self._lhm_warning_deadline = None
        self._lhm_retry_count = 0

    def _show_startup_dialog(self):
        """Confirm a ticket for completed results or start a new collection."""
        try:
            self._startup_dialog_open = True
            dlg = StartupDialog(parent=self)
        except Exception as e:
            self._startup_dialog_open = False
            logging.error(f"StartupDialog failed to create: {e}", exc_info=True)
            self._auto_upload = False
            QMessageBox.warning(self, "Job Setup", "Could not open Job Setup. Retry from the main window.")
            return
        try:
            self._setup_window = dlg
            dlg.update_action.clicked.connect(self._setup_update_clicked)
            self._show_setup_update()
            result = dlg.exec()
        finally:
            self._setup_window = None
            self._startup_dialog_open = False
            dlg.deleteLater()

        if result != StartupDialog.DialogCode.Accepted:
            logging.info("Job setup dismissed — not starting a scan")
            self._maybe_prompt_for_update()
            return

        self._job_tech_name   = dlg.tech_name
        self._job_ticket_id   = dlg.ticket_id
        self._job_ticket_info = dlg.ticket_info
        self._job_upload_scope = dlg.upload_scope
        self._job_tech_notes  = dlg.tech_notes
        if dlg.reuse_results:
            # Keep the scan ID, effective skips, device and duplicate-upload guard.
            self._update_header_context()
            self._auto_upload = False
            if (self._completed_scan_at and self._system_specs and
                    auto_upload_enabled(True, self._job_ticket_id, self._job_ticket_info)):
                self._upload_confirmed_results()
            else:
                self._status_bar.showMessage("Unable to verify the scan or ticket. Reopen Job Setup.")
            return
        self._save_password = dlg.save_password
        dlg.save_password = None
        self._offline_scan = dlg._tech_mode == 'hub' and dlg._name_input.local_only
        self._vram_requested = dlg.vram_requested
        self._job_skip_cats   = dlg.skip_categories
        self._job_quick_upload = dlg.quick_upload_requested
        self._auto_upload = dlg.auto_upload
        self._device_type = dlg.device_type

        # Update header subtitle to show tech + ticket if available
        self._update_header_context()

        self._start_spec_collection()

    def _update_header_context(self):
        """Update the subtitle label in the header bar to show current job context."""
        parts = []
        if self._job_tech_name:
            parts.append(f"Tech: {self._job_tech_name}")
        if self._job_ticket_id:
            parts.append(f"Ticket: T-{self._job_ticket_id}")
        self._subtitle.setText("  ·  ".join(parts) or "Automated PC diagnostics and RepairDesk upload")

    def eventFilter(self, watched, event):
        if (event.type() != QEvent.Type.KeyPress or event.key() != Qt.Key_Escape
                or not isinstance(watched, QWidget)):
            return False
        window = watched.window()
        if self._cancel_prompt is not None:
            if window is self._cancel_prompt and not event.isAutoRepeat():
                self._cancel_prompt.defaultButton().click()
            return True
        if window not in (self, self._keyboard_dialog, self._stress_dialog):
            return False
        if not event.isAutoRepeat() and not self._cancelling:
            if self._keyboard_dialog is not None and window is self._keyboard_dialog:
                # Esc is a required test key. Record it once before asking.
                self._keyboard_dialog.keyPressEvent(event)
            self._ask_cancel_scan()
        return True

    def _ask_cancel_scan(self):
        if not self._scan_in_progress or self._cancelling or self._cancel_prompt:
            return
        from dialogs import scan_cancel_prompt
        box, cancel = scan_cancel_prompt(self)
        self._cancel_prompt = box
        if self._keyboard_dialog is not None:
            self._keyboard_dialog._idle.stop()
        box.finished.connect(lambda _: self._cancel_decision(box, box.clickedButton() is cancel))
        box.show()

    def _cancel_decision(self, box, confirmed):
        box.deleteLater()
        if self._cancel_prompt is not box:
            return
        self._cancel_prompt = None
        if not confirmed:
            if self._keyboard_dialog is not None:
                self._keyboard_dialog._idle.start()
                self._keyboard_dialog.setFocus()
            elif self._stress_dialog is not None:
                self._stress_dialog.show()
            self._finish_when_ready()
            return
        self._cancelling = True
        self._auto_upload = self._job_quick_upload = False
        self._vram_requested = False
        self._stop_vram_test()
        self._spec_worker.cancel_scan()
        self._cancel_hint.hide()
        self._finish_lhm_sensor_wait()
        self._on_stress_finished()
        if self._keyboard_dialog is not None:
            self._keyboard_dialog.reject()
        if self._gpu_worker:
            self._gpu_worker.stop()
            self._gpu_worker = None
        self._status_bar.showMessage("Cancelling scan — waiting for the current check to stop…")
        self._info_panel.set_button_text("Stopping scan…")
        QTimer.singleShot(0, self._wait_for_cancel)

    def _wait_for_cancel(self):
        # Never destroy a running QThread or start another scan over its work.
        if self._spec_worker.isRunning() or self._vram_worker is not None:
            QTimer.singleShot(75, self._wait_for_cancel)
            return
        self._end_scan()
        self._cancelling = False
        self._keyboard_result = None
        self._specs_ready = False
        self._system_specs = {}
        self._info_panel.show_scan_skipped("Scan cancelled")
        self._info_panel.set_button_enabled(False)
        self._info_panel.set_button_text("Scan Summary / Upload")
        self._info_panel.set_job_button_enabled(True)
        self._status_bar.showMessage("Scan cancelled — open Job Setup to start again")
        self._log_panel.append("  Scan cancelled. Nothing uploaded.\n", 'warning')

    def _end_scan(self):
        self._scan_in_progress = False
        self._saved_btn.setEnabled(True)
        if self._cancelling or not self._specs_ready:
            self._save_password = None
        QApplication.instance().removeEventFilter(self)
        self._cancel_hint.hide()
        if self._cancel_prompt is not None:
            box, self._cancel_prompt = self._cancel_prompt, None
            box.reject()

    def _start_spec_collection(self):
        logging.info("Starting system specifications collection")
        self._inventory_timer.stop()
        if 'GPUCoreTest' in self._system_specs or 'VRAMTest' in self._system_specs:
            self._system_specs.pop('GPUCoreTest', None)
            self._system_specs.pop('VRAMTest', None)
            self._info_panel.update_from_specs(self._system_specs)
        self._completed_scan_at = None
        self._scan_in_progress = True
        self._keyboard_result = None
        self._specs_ready = False
        self._job_skip_cats.update(device_policy(self._device_type)[1])
        # Acknowledging during the first Job Setup counts for that scan.
        if getattr(self, '_scan_id', None):
            self._gpu_acknowledged = False
            self._set_gpu_reminder("")
        self._saved_scan = None
        self._delivery_uncertain = False
        self._save_btn.setEnabled(False)
        self._saved_btn.setEnabled(False)
        self._scan_id = str(uuid4())
        self._uploaded_ticket = None
        self._info_panel.set_job_button_enabled(False)
        if not self._job_quick_upload and not self._lhm_launched:
            self._start_lhm()
            if self._lhm_launched:
                self._begin_lhm_sensor_wait()
        if self._gpu_worker:
            self._gpu_worker.stop()
            self._gpu_worker = None
        self._info_panel.set_button_enabled(False)
        if self._job_quick_upload and self._job_upload_scope == UPLOAD_SCOPE_OVERVIEW:
            self._info_panel.set_button_text("⏳ Collecting System Details...")
            self._status_bar.showMessage("Collecting system details for quick upload...")
            self._log_panel.append(
                "  Quick upload mode — collecting basic system details...\n",
                'info')
        else:
            self._info_panel.set_button_text("⏳ Scanning...")
        self._info_panel.spinner.start()

        inventory = self._inventory.take() if self._inventory else {}
        self._inventory = None
        if inventory:
            self._update_gpu_reminder(inventory)
            self._log_panel.append(f"  Reusing {len(inventory)} hardware details collected during setup.\n", 'info')
        self._spec_worker = SpecCollectorWorker(
            skip_categories=self._job_skip_cats, device_type=self._device_type, inventory=inventory,
            quick_mode=(self._job_quick_upload and self._job_upload_scope == UPLOAD_SCOPE_OVERVIEW),
        )
        self._spec_worker.progress.connect(
            self._info_panel.spinner.set_phase)
        self._spec_worker.log_message.connect(self._on_log_message)
        self._spec_worker.spec_update.connect(self._on_partial_specs)
        self._spec_worker.finished.connect(self._on_specs_collected)
        self._spec_worker.error.connect(self._on_specs_error)
        self._spec_worker.stress_test_started.connect(self._on_stress_started)
        self._spec_worker.stress_test_temp.connect(self._on_stress_temp)
        self._spec_worker.stress_test_finished.connect(self._on_stress_finished)
        self._cancel_hint.show()
        QApplication.instance().installEventFilter(self)
        self._spec_worker.start()
        if not self._job_quick_upload and 'keyboard' not in self._job_skip_cats:
            self._run_keyboard_test_workflow()

    def _on_partial_specs(self, specs):
        if self._scan_in_progress and not self._cancelling and self.sender() is self._spec_worker:
            self._update_gpu_reminder(specs)
            self._info_panel.update_from_specs(specs)

    def _on_stress_started(self):
        """Show the stress test progress dialog."""
        if self._cancelling or not self._scan_in_progress:
            return
        self._stress_dialog = StressTestDialog(duration_sec=20, ramp_sec=60, parent=self)
        self._stress_dialog.cancel_requested.connect(self._cancel_stress_test)
        # A second modal window would intercept the technician's keystrokes.
        if self._keyboard_dialog is not None:
            self._keyboard_dialog.set_scan_status("CPU stress test running", stress=True)
        elif self._cancel_prompt is None:
            self._stress_dialog.show()

    def _on_stress_temp(self, temp_c: float):
        """Forward live temp sample to the dialog."""
        if hasattr(self, '_stress_dialog') and self._stress_dialog:
            self._stress_dialog.update_temp(temp_c)
            if self._keyboard_dialog is not None:
                self._keyboard_dialog.set_scan_status(f"CPU stress test · {temp_c:.0f}°C", stress=True)

    def _on_stress_finished(self):
        """Close the stress test dialog."""
        if hasattr(self, '_stress_dialog') and self._stress_dialog:
            self._stress_dialog.finish()
            self._stress_dialog.deleteLater()
            self._stress_dialog = None
            if self._keyboard_dialog is not None:
                self._keyboard_dialog.set_scan_status("Diagnostics running")

    def _cancel_stress_test(self):
        """Request cancellation of the active CPU stress test."""
        if hasattr(self, '_stress_dialog') and self._stress_dialog:
            self._stress_dialog.mark_cancelling()

        if hasattr(self, '_spec_worker') and self._spec_worker:
            self._spec_worker.cancel_stress_test()

        self._status_bar.showMessage("Cancelling CPU stress test...")
        self._log_panel.append("  Cancelling CPU stress test...\n", 'warning')

    def _on_log_message(self, msg):
        """Feed log messages to both the activity log and the spinner."""
        self._log_panel.append(msg)
        # Update spinner with primary lines only (not indented sub-details)
        stripped = msg.strip()
        # Older USB collectors expose the secondary nvidia-smi/WMI discovery
        # only through this progress message. Keep it out of the report data.
        if (self._scan_in_progress and not self._cancelling and not self._gpu_reminder
                and self.sender() is self._spec_worker):
            name = stripped.removeprefix("Dedicated GPU detected (")
            if name != stripped and ") — running stress test" in name:
                self._update_gpu_reminder({"GPU": name.partition(") — running stress test")[0]})
        if stripped and not msg.startswith('  '):
            self._info_panel.spinner.set_phase(stripped)

    def _on_specs_collected(self, specs):
        if self._cancelling or not self._scan_in_progress or self._specs_ready:
            return
        self._on_stress_finished()
        self._specs_ready = True
        self._job_skip_cats.update(specs.get('_job_skip_cats', ()))
        self._system_specs = specs
        self._update_gpu_reminder(specs)
        self._info_panel.spinner.stop()
        self._info_panel.update_from_specs(specs)
        self._info_panel.set_button_text("Scan Summary / Upload")
        self._log_panel.append(
            "  \u2713 System specifications collected successfully\n\n",
            'success')
        self._status_bar.showMessage("Scan complete")
        logging.info("System specs collected successfully")

        # Start GPU monitoring if metrics available
        gpu_metrics = specs.get('GPUMetrics', {})
        if gpu_metrics:
            gpu_full = specs.get('GPU', '')
            import re
            m = re.match(r'^(.*?)\s*(?:\(|-).*', gpu_full)
            gpu_name = m.group(1).strip() if m else gpu_full
            self._start_gpu_monitor(gpu_name)

        if self._keyboard_dialog is not None:
            self._status_bar.showMessage("Waiting for keyboard test")
            self._keyboard_dialog.set_scan_status("Other checks complete")
        self._finish_when_ready()

    def _finish_when_ready(self):
        # Both completion signals run on the GUI thread, in either order.
        if (self._cancelling or self._cancel_prompt is not None or not self._scan_in_progress
                or not self._specs_ready or self._keyboard_dialog is not None):
            return
        if self._vram_worker is not None:
            return
        if self._vram_requested:
            self._vram_requested = False
            names = self._dedicated_gpu_names(self._system_specs)
            if len(names) == 1:
                worker = self._vram_worker = VramWorker(names[0], self)
                worker.progress.connect(self._status_bar.showMessage)
                worker.core_completed.connect(self._core_finished)
                worker.finished.connect(self._vram_finished)
                self._info_panel.update_from_specs(dict(self._system_specs, GPUCoreTest={'status': 'Running'}))
                self._stop_vram.show()
                self._info_panel.set_button_text("Testing GPU…")
                worker.start()
                return
            self._record_vram(dict(status="Unavailable", reason="Requires one dedicated GPU"))
        if self._keyboard_result is not None:
            self._apply_keyboard_test_result(self._keyboard_result)
        self._finalize_scan_ready_state()

    def _stop_vram_test(self):
        if self._vram_worker is not None:
            self._vram_worker.stop.set()
            self._stop_vram.hide()

    def _core_finished(self, result):
        if not self._cancelling and self.sender() is self._vram_worker:
            self._info_panel.update_from_specs(dict(self._system_specs, GPUCoreTest=result,
                                                    VRAMTest={'status': 'Running'}))

    def _record_vram(self, result):
        self._system_specs['VRAMTest'] = result
        self._info_panel.update_from_specs(self._system_specs)
        message = f"VRAM test — {result['status']} · {result['reason']}"
        if result.get('peak_c') is not None:
            message += f" · Peak core {result['peak_c']:g}°C"
        logging.info("%s", message)
        self._log_panel.append("  " + message + "\n", 'success' if result['status'] == 'Passed' else 'warning')

    def _vram_finished(self):
        worker, self._vram_worker = self._vram_worker, None
        self._stop_vram.hide()
        worker.deleteLater()
        if not self._cancelling:
            if worker.core:
                self._system_specs['GPUCoreTest'] = worker.core
                core = worker.core
                self._log_panel.append(f"  GPU core — {core['status']} · {core['reason']}\n",
                                       'success' if core['status'] == 'Passed' else 'warning')
            self._record_vram(worker.outcome or dict(status="Incomplete", reason="No verdict"))
            self._info_panel.set_button_text("Scan Summary / Upload")
            self._finish_when_ready()

    def _finalize_scan_ready_state(self):
        self._end_scan()
        if not self._job_quick_upload and self._system_specs:
            self._completed_scan_at = datetime.now().strftime("%H:%M:%S")
            self._scan_time = datetime.now().astimezone().isoformat(timespec='seconds')
            self._save_btn.setEnabled(True)
        self._info_panel.set_job_button_enabled(True)
        self._info_panel.set_button_enabled(True)

        if self._job_quick_upload and self._job_upload_scope == UPLOAD_SCOPE_OVERVIEW and self._job_ticket_id:
            self._quick_upload_system_overview()
            return
        elif auto_upload_enabled(self._auto_upload, self._job_ticket_id, self._job_ticket_info):
            self._upload_confirmed_results()
            return
        else:
            specs_with_context = self._build_specs_with_context()
            try:
                issues = ReportFormatter()._get_critical_issues_list(specs_with_context)
            except Exception as e:
                logging.warning(f"Could not build critical issues summary: {e}")
                issues = []

            # Leave the app in a ready state after a full scan so external
            # machine popups/installers cannot trap PC AutoSpec behind a
            # modal upload dialog. The tech can review/upload when ready.
            self._status_bar.showMessage("Scan complete — click Scan Summary / Upload when ready")
            self._log_panel.append(
                "  Scan complete — review results and upload when ready\n",
                'info'
            )
            if self._save_password:
                password, self._save_password = self._save_password, None
                self._save_current(password)
            elif self._offline_scan:
                self._status_bar.showMessage("Offline scan complete — Save Report before moving the USB")
            if issues or ReportFormatter()._get_storage_warnings_list(specs_with_context):
                QTimer.singleShot(
                    200,
                    lambda: ScanSummaryDialog(issues, specs_with_context, parent=self).exec()
                )
        self._maybe_prompt_for_update()

    @staticmethod
    def _dedicated_gpu_names(specs):
        """Return likely dedicated GPUs from the collected GPU summary string."""
        import re

        gpu_text = str(specs.get('GPU') or '').strip()
        if not gpu_text or gpu_text.lower() in ('unknown', 'test skipped', 'no discrete gpu detected'):
            return []

        ignored_terms = (
            'microsoft basic display', 'remote display',
            'vmware', 'virtualbox', 'parallels', 'citrix', 'displaylink',
            'usb display', 'rdp',
        )
        dedicated_patterns = (
            r'\bnvidia\b', r'\bgeforce\b', r'\b(?:rtx|gtx)(?=\b|\d)', r'\bintel(?:\(r\))? arc(?:\(tm\))? [ab]\d{3}\b',
            r'\bquadro\b', r'\btesla\b', r'\bradeon\s+rx(?=\b|\d)',
            r'\bradeon\s+pro\b', r'\bfirepro\b', r'\bradeon\s+hd\b',
            r'\bradeon\s+r[579]\b',
        )

        dedicated = []
        for raw_name in re.split(r'\s*,\s*', gpu_text):
            name = raw_name.strip()
            if not name:
                continue
            lower_name = name.lower()
            if any(term in lower_name for term in ignored_terms):
                continue
            if any(re.search(pattern, lower_name, re.IGNORECASE) for pattern in dedicated_patterns):
                display_name = re.split(r'\s+-\s+Driver:', name, maxsplit=1)[0].strip()
                if display_name and display_name not in dedicated:
                    dedicated.append(display_name)

        return dedicated

    def _set_gpu_reminder(self, names):
        self._gpu_reminder = names
        self._gpu_detail.setText(
            f"{names}  ·  Optional GPU + VRAM check in Job Setup. "
            "Monitor temperatures before signing off.")
        self._gpu_banner.setVisible(bool(names))
        self.gpu_reminder_changed.emit(names)

    def _update_gpu_reminder(self, specs):
        if self._gpu_acknowledged:
            return
        names = ", ".join(self._dedicated_gpu_names(specs))
        if not names or names == self._gpu_reminder:
            return
        self._set_gpu_reminder(names)
        logging.warning("Dedicated GPU detected, external stress test required: %s", names)
        self._log_panel.append(
            f"  GPU stress test required for {names}. Select GPU + VRAM in Job Setup.\n", 'warning')

    def _acknowledge_gpu(self):
        if not self._gpu_reminder:
            return
        self._gpu_acknowledged = True
        self._set_gpu_reminder("")
        logging.info("GPU reminder acknowledged. No external result recorded.")
        self._log_panel.append(
            "  GPU reminder acknowledged. No external test result recorded.\n", 'info')

    def _run_keyboard_test_workflow(self):
        dlg = KeyboardTestDialog(parent=self)
        self._keyboard_dialog = dlg
        dlg.set_scan_status("Diagnostics running")
        dlg.cancel_stress_requested.connect(self._cancel_stress_test)
        dlg.finished.connect(self._finish_keyboard)
        dlg.open()

    def _finish_keyboard(self, _code):
        dlg = self._keyboard_dialog
        if dlg is None:
            return
        self._keyboard_dialog = None
        dlg.deleteLater()
        if self._cancelling or not self._scan_in_progress:
            return
        # The collector replaces the specs dictionary when it finishes.
        self._keyboard_result = dlg.result_data or {'status': 'skipped', 'summary': 'Test skipped'}
        if self._stress_dialog is not None:
            self._stress_dialog.show()
        if not self._specs_ready:
            self._status_bar.showMessage("Keyboard test closed — diagnostics continuing")
        self._finish_when_ready()

    def rerun_keyboard_test_from_details(self):
        self._log_panel.append("  Re-running Keyboard Test from details view...\n", 'muted')
        dlg = KeyboardTestDialog(parent=self)
        dlg.exec()

        result = dlg.result_data or {'status': 'skipped', 'summary': 'Test skipped'}
        self._apply_keyboard_test_result(result)
        return result

    def _apply_keyboard_test_result(self, result):
        self._system_specs.setdefault('AdvancedDiagnostics', {})
        self._system_specs.setdefault('AdvancedHealth', {})

        status = result.get('status', 'unknown')
        summary = result.get('summary', 'Keyboard test unavailable')
        color_key = (
            'ok' if status == 'ok'
            else 'critical' if status == 'critical'
            else 'warning' if status in ('warning', 'skipped')
            else 'unknown'
        )

        self._system_specs['AdvancedDiagnostics']['KeyboardTest'] = (summary, color_key)
        self._system_specs['AdvancedHealth']['keyboard_test'] = result
        self._system_specs['KeyboardTest'] = result
        self._info_panel.update_from_specs(self._system_specs)

        if status == 'ok':
            self._log_panel.append("  Keyboard Test complete — all required keys registered\n", 'success')
        elif status == 'skipped':
            self._log_panel.append(f"  Keyboard Test: {summary}\n", 'warning')
        else:
            self._log_panel.append(f"  Keyboard Test result: {summary}\n", 'warning')

    def _on_drive_extended_test_requested(self, drive_info):
        if not drive_info:
            return

        model = drive_info.get('model', 'Unknown Drive')
        current = get_drive_extended_test_status(drive_info)

        if current.get('status') == 'unsupported':
            QMessageBox.information(
                self,
                "Extended Drive Test",
                f"{model}\n\n{current.get('summary', 'Extended drive testing is not supported for this drive.')}",
            )
            return

        action = None
        if current.get('status') == 'in_progress':
            action = 'refresh'
        else:
            box = _make_msgbox(
                self,
                "Extended Drive Test",
                f"{model}\n\n"
                "This starts the drive's built-in SMART extended self-test.\n"
                "It is non-destructive, but it can take a long time on HDDs.\n\n"
                "Do you want to start it now?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            yes_btn = box.button(QMessageBox.StandardButton.Yes)
            no_btn = box.button(QMessageBox.StandardButton.No)
            if yes_btn:
                yes_btn.setText("Start Test")
            if no_btn:
                no_btn.setText("Cancel")
            if box.exec() == int(QMessageBox.StandardButton.Yes):
                action = 'start'
            else:
                action = 'refresh'

        result = start_drive_extended_test(drive_info) if action == 'start' else get_drive_extended_test_status(drive_info)
        self._store_drive_extended_test_result(drive_info, result)

        QMessageBox.information(
            self,
            "Extended Drive Test",
            f"{model}\n\n{result.get('summary', 'Status unavailable')}",
        )

    def _store_drive_extended_test_result(self, drive_info, result):
        disk_index = drive_info.get('disk_index')
        if disk_index is None:
            return
        self._system_specs.setdefault('DriveExtendedTests', {})
        self._system_specs['DriveExtendedTests'][str(disk_index)] = result
        self._info_panel.update_from_specs(self._system_specs)

    def _on_specs_error(self, error_msg):
        if self._cancelling or not self._scan_in_progress:
            return
        self._end_scan()
        self._on_stress_finished()
        if self._keyboard_dialog is not None:
            self._keyboard_dialog.reject()
        self._keyboard_result = None
        self._info_panel.set_job_button_enabled(True)
        self._info_panel.spinner.stop()
        self._info_panel.set_button_enabled(False)
        self._info_panel.set_button_text("Scan Summary / Upload")
        self._log_panel.append(
            f"  \u2717 Error collecting specs: {error_msg}\n\n", 'error')
        self._status_bar.showMessage("Error collecting specs — use Job Setup to retry")
        if self._job_quick_upload:
            QMessageBox.critical(
                self,
                "Quick Upload Failed",
                f"System details could not be collected for quick upload.\n\n{error_msg}",
            )
        self._maybe_prompt_for_update()

    # ── GPU monitoring ────────────────────────────────────────────

    def _start_gpu_monitor(self, gpu_name):
        self._gpu_worker = GpuMonitorWorker(gpu_name)
        self._gpu_worker.metrics_updated.connect(
            self._info_panel.update_gpu_metrics)
        self._gpu_worker.start()
        logging.info("GPU monitoring thread started")

    # ── Preview / Upload ──────────────────────────────────────────

    def _build_specs_with_context(self):
        specs_with_context = dict(self._system_specs)
        specs_with_context['_job_tech_name'] = self._job_tech_name
        specs_with_context['_job_ticket_id'] = self._job_ticket_id
        specs_with_context['_job_tech_notes'] = self._job_tech_notes
        specs_with_context['_job_skip_cats'] = self._job_skip_cats
        return specs_with_context

    def _upload_confirmed_results(self):
        try:
            note = ReportFormatter().format_diagnostic_note(
                self._build_specs_with_context(), upload_mode=UPLOAD_SCOPE_FULL)
            self._begin_upload(self._job_ticket_id, note, already_confirmed=True)
        except Exception:
            self._status_bar.showMessage("Automatic upload unavailable — review the scan to retry")
            self._log_panel.append("  Automatic upload could not start. Review the report.\n", 'error')

    def _browse_saved(self):
        from dialogs import SavedReportsDialog
        if self._upload_active or self._scan_in_progress:
            return
        dlg = SavedReportsDialog(self)
        dlg.exec()
        dlg.deleteLater()

    def _save_current(self, password=None):
        from dialogs import report_passphrase
        if (not self._completed_scan_at or self._scan_in_progress or self._upload_active
                or self._uploaded_ticket or self._saved_scan == self._scan_id):
            return
        password = password or report_passphrase(self, creating=True)
        if not password:
            return
        try:
            context = self._build_specs_with_context()
            context['_job_tech_name'] = ''
            note = ReportFormatter().format_diagnostic_note(context, upload_mode=UPLOAD_SCOPE_FULL)
            path = hub_registration.save_report(self._scan_id, password, note, self._job_tech_name,
                    self._job_ticket_id, self._job_tech_notes, self._delivery_uncertain, self._scan_time)
        except Exception as exc:
            logging.warning("Report save failed (%s)", type(exc).__name__)
            QMessageBox.warning(self, "Report not saved",
                                "Keep the app open. Check the drive, available space and passphrase, then try again.")
            return
        self._saved_scan = self._scan_id
        self._save_btn.setEnabled(False)
        self._status_bar.showMessage(f"Encrypted report saved in {path.parent} · Open Saved Reports to upload")
        self._log_panel.append("  Encrypted report saved. Use Saved Reports on this drive to upload.\n", 'success')

    def _begin_upload(self, ticket_id, note_html, already_confirmed=False):
        if self._saved_scan and self._saved_scan == self._scan_id:
            self._status_bar.showMessage("This scan was saved. Upload it through Saved Reports.")
            self._browse_saved()
            return
        if self._upload_active:
            return
        if self._uploaded_ticket == ticket_id:
            self._status_bar.showMessage("Already uploaded — edit the existing note in RepairDesk")
            return
        confirmed = self._job_ticket_info if already_confirmed else None
        self._api = ticket_api(self._job_tech_name, self._scan_id, bool((confirmed or {}).get('target')))
        self._upload_active = True
        self._save_btn.setEnabled(False)
        self._saved_btn.setEnabled(False)
        self._info_panel.set_job_button_enabled(False)

        self._current_ticket_id = ticket_id
        self._info_panel.set_button_enabled(False)
        self._status_bar.showMessage("Uploading...")
        self._log_panel.append("\n")
        self._log_panel.append("  Uploading to RepairDesk...\n")

        self._upload_worker = UploadWorker(
            self._api, ticket_id, note_html,
            skip_confirmation=already_confirmed, confirmed_ticket=confirmed)
        self._upload_worker.progress.connect(self._on_upload_progress)
        self._upload_worker.finished.connect(self._on_upload_finished)
        self._upload_worker.confirm_customer.connect(self._on_confirm_customer)
        self._upload_worker.start()

    def _quick_upload_system_overview(self):
        if not self._job_ticket_id:
            logging.warning("Quick upload requested without a confirmed ticket ID")
            QMessageBox.warning(
                self,
                "Ticket Required",
                "A confirmed ticket is required before quick-uploading system details.",
            )
            return

        specs_with_context = self._build_specs_with_context()
        formatter = ReportFormatter()
        note_html = formatter.format_diagnostic_note(
            specs_with_context,
            upload_mode=UPLOAD_SCOPE_OVERVIEW,
        )
        self._log_panel.append(
            "  Quick upload mode — sending system details to the confirmed ticket...\n",
            'info')
        self._begin_upload(
            self._job_ticket_id,
            note_html,
            already_confirmed=bool(self._job_ticket_info),
        )

    def _on_preview(self):
        """Handle Upload to RepairDesk button click — show preview, get ticket, upload."""
        if not self._system_specs:
            QMessageBox.warning(
                self, "System Specs Not Ready",
                "System specifications are still being collected. "
                "Please wait.")
            return

        # Generate HTML report — inject job context into specs
        specs_with_context = self._build_specs_with_context()

        formatter = ReportFormatter()
        try:
            issues = formatter._get_critical_issues_list(specs_with_context)

            logging.info("Generating report preview")

            # Show scan summary / upload dialog
            dlg = ReportPreviewDialog(
                specs_with_context, formatter, issues=issues, parent=self,
                prefill_ticket=self._job_ticket_id,
                prefill_tech_name=self._job_tech_name,
                prefill_notes=self._job_tech_notes,
                ticket_already_confirmed=bool(self._job_ticket_info),
                initial_upload_scope=self._job_upload_scope,
            )
            dlg.setWindowModality(Qt.WindowModality.ApplicationModal)

            def _bring_preview_to_front():
                try:
                    dlg.showNormal()
                except Exception:
                    pass
                dlg.raise_()
                dlg.activateWindow()

            QTimer.singleShot(0, _bring_preview_to_front)
            result = dlg.exec()
        except Exception as e:
            logging.error(f"Failed to open report preview: {e}", exc_info=True)
            QMessageBox.critical(
                self,
                "Preview Error",
                f"PC AutoSpec could not open the Scan Summary / Upload dialog.\n\n{e}",
            )
            return

        if result != ReportPreviewDialog.Accepted:
            logging.info("User closed preview without uploading")
            return

        ticket_id = dlg.ticket_id
        edited_note = dlg.edited_html
        self._job_tech_name = dlg.tech_name or self._job_tech_name
        self._job_tech_notes = dlg.tech_notes
        self._job_upload_scope = dlg.upload_scope
        self._update_header_context()

        logging.info(f"User confirmed upload for ticket: {ticket_id}")

        # If ticket was confirmed at startup, skip the re-confirmation dialog
        already_confirmed = bool(self._job_ticket_info) and ticket_id == self._job_ticket_id
        self._begin_upload(
            ticket_id,
            edited_note,
            already_confirmed=already_confirmed,
        )

    def _on_confirm_customer(self, ticket_info):
        """Show confirmation dialog with customer name before upload proceeds."""
        customer = ticket_info.get('customer_name', 'Unknown')
        device = ticket_info.get('device', '')
        ticket_num = ticket_info.get('ticket_number', '')

        msg = "Upload diagnostic report to this ticket?\n\n"
        msg += f"Ticket:    T-{ticket_num}\n"
        msg += f"Customer:  {customer}\n"
        if device:
            msg += f"Device:    {device}\n"

        # No-parent QMessageBox — avoids inheriting the dark app stylesheet on Windows
        _box = QMessageBox()
        _box.setWindowTitle("Confirm Upload")
        _box.setTextFormat(Qt.TextFormat.PlainText)
        _box.setText(msg)
        _box.setWindowModality(Qt.WindowModality.ApplicationModal)
        geo = self.geometry()
        _box.move(geo.x() + (geo.width() - 460) // 2, geo.y() + (geo.height() - 180) // 2)
        _box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        _box.setDefaultButton(QMessageBox.StandardButton.Yes)
        _pal = QPalette()
        _pal.setColor(QPalette.ColorRole.Window,     QColor("#f5f5f5"))
        _pal.setColor(QPalette.ColorRole.WindowText, QColor("#1a1a1a"))
        _pal.setColor(QPalette.ColorRole.Base,       QColor("#f5f5f5"))
        _pal.setColor(QPalette.ColorRole.Text,       QColor("#1a1a1a"))
        _pal.setColor(QPalette.ColorRole.Button,     QColor("#10B981"))
        _pal.setColor(QPalette.ColorRole.ButtonText, QColor("#ffffff"))
        _box.setPalette(_pal)
        _box.setStyleSheet("""
            QMessageBox { background-color: #f5f5f5; color: #1a1a1a; }
            QMessageBox QLabel { color: #1a1a1a; font-size: 10pt; min-width: 320px; }
            QMessageBox QPushButton {
                background-color: #10B981; color: white; border: none;
                border-radius: 5px; padding: 6px 20px; font-size: 10pt; min-width: 80px;
            }
            QMessageBox QPushButton:hover { background-color: #059669; }
        """)
        reply = _box.exec()

        self._upload_worker.set_confirmed(
            reply == int(QMessageBox.StandardButton.Yes))

    def _on_upload_progress(self, message, tag):
        self._log_panel.append(f"  {message}\n", tag or None)

    def _on_upload_finished(self, success, message):
        self._upload_active = False
        self._saved_btn.setEnabled(True)
        self._save_btn.setEnabled(bool(not success and self._completed_scan_at))
        if not success and getattr(self._upload_worker, 'submission_started', False):
            self._delivery_uncertain = True
        self._info_panel.set_job_button_enabled(True)
        self._info_panel.set_button_enabled(True)
        if success:
            self._uploaded_ticket = self._current_ticket_id
            ticket_display = f"T-{self._current_ticket_id}"
            self._log_panel.append(
                f"  \u2713 Diagnostic note added to ticket {ticket_display}\n\n",
                'success')
            self._status_bar.showMessage(
                f"Upload complete \u2014 ticket {ticket_display}")
            if self._job_quick_upload and self._job_upload_scope == UPLOAD_SCOPE_OVERVIEW:
                self._handle_quick_upload_complete(ticket_display)
            elif not self._auto_upload:
                QMessageBox.information(
                    self, "Upload Complete",
                    f"Diagnostic note successfully added to "
                    f"ticket {ticket_display}.")
        else:
            self._log_panel.append(
                f"  \u2717 Upload failed: {message}\n\n", 'error')
            self._status_bar.showMessage("Upload failed")
            QMessageBox.critical(
                self, "Upload Failed",
                f"Failed to upload diagnostic note:\n\n{message}")
        self._maybe_prompt_for_update()

    def _handle_quick_upload_complete(self, ticket_display):
        QMessageBox.information(
            self,
            "Quick Upload Complete",
            f"System details were successfully uploaded to {ticket_display}.",
        )

        choice_box = _make_msgbox(
            self,
            "Next Step",
            "What would you like to do next?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        yes_btn = choice_box.button(QMessageBox.StandardButton.Yes)
        no_btn = choice_box.button(QMessageBox.StandardButton.No)
        cancel_btn = choice_box.button(QMessageBox.StandardButton.Cancel)
        if yes_btn:
            yes_btn.setText("Perform Full Scan")
        if no_btn:
            no_btn.setText("Close App / Eject USB")
        if cancel_btn:
            cancel_btn.setText("Stay Here")

        reply = choice_box.exec()
        if reply == int(QMessageBox.StandardButton.Yes):
            self._job_quick_upload = False
            self._job_upload_scope = UPLOAD_SCOPE_FULL
            self._job_skip_cats = set()
            self._start_spec_collection()
        elif reply == int(QMessageBox.StandardButton.No):
            self.close()

    # ── Settings ──────────────────────────────────────────────────

    def _show_setup_update(self):
        if self._setup_window is None:
            return
        button = self._setup_window.update_action
        info = self._startup_update_info or {}
        version = info.get('latest_version') or ''
        busy = self._startup_update_download_worker is not None
        if busy:
            label = f"Downloading {version}…"
        elif info.get('downloaded') and (info.get('package_path') or info.get('installer_path')):
            label = f"Update ready · Install {version}…"
        elif info.get('available') and info.get('download_url'):
            label = f"Update available · Download {version}"
        else:
            button.hide()
            return
        button.setText(label)
        button.setEnabled(not busy)
        button.show()

    def _setup_update_clicked(self):
        if (self._setup_window is None or self._scan_in_progress or self._upload_active
                or self._startup_update_download_worker is not None):
            return
        info = self._startup_update_info or {}
        if info.get('downloaded'):
            self._startup_update_prompt_shown = True
            self._prompt_install_ready_update(from_setup=True)
        elif info.get('available') and info.get('download_url'):
            self._download_startup_update()
            self._show_setup_update()

    def _schedule_update_retry(self):
        if not updates_enabled() or self._update_retry.isActive():
            return
        delay = next(self._update_retries, None)
        if delay is not None:
            self._update_retry.start(delay)

    def _start_startup_update_check(self):
        """Silently check GitHub Releases and prompt later if an update exists."""
        if self._startup_update_check_worker is not None or not updates_enabled():
            return

        self._startup_update_check_worker = UpdateCheckWorker(
            include_prereleases=bool(self._settings.get('include_beta_updates', False)),
            parent=self,
        )
        self._startup_update_check_worker.finished.connect(
            self._on_startup_update_check_finished)
        self._startup_update_check_worker.error.connect(
            self._on_startup_update_check_error)
        self._startup_update_check_worker.start()

    def _on_startup_update_check_finished(self, info):
        self._startup_update_check_worker = None
        self._startup_update_info = dict(info or {})
        if self._startup_update_info.get('check_failed'):
            self._schedule_update_retry()
            return
        self._update_retry.stop()
        self._show_setup_update()
        if self._startup_update_info.get('available') or self._startup_update_info.get('downloaded'):
            latest = self._startup_update_info.get('latest_version') or 'Unknown'
            logging.info(f"Startup update check found version {latest}")
            self._maybe_prompt_for_update()

    def _on_startup_update_check_error(self, message):
        self._startup_update_check_worker = None
        logging.debug(f"Startup update check failed: {message}")
        self._schedule_update_retry()

    def _maybe_prompt_for_update(self):
        """Prompt only when an update exists and the app is idle enough to interrupt."""
        if self._startup_update_prompt_shown:
            return
        if not self._startup_update_info:
            return
        if not (self._startup_update_info.get('available') or self._startup_update_info.get('downloaded')):
            return
        if self._startup_dialog_open or self._startup_update_download_worker is not None:
            return
        if self._scan_in_progress or self._upload_active:
            QTimer.singleShot(1500, self._maybe_prompt_for_update)
            return

        if not (self._startup_update_info.get('downloaded') or self._startup_update_info.get('download_url')):
            return
        self._startup_update_prompt_shown = True

        if self._startup_update_info.get('downloaded') and (
            self._startup_update_info.get('package_path') or self._startup_update_info.get('installer_path')
        ):
            self._prompt_install_ready_update()
            return

        latest = self._startup_update_info.get('latest_version') or 'Unknown'
        box = _make_msgbox(
            self,
            "Update Available",
            f"PC AutoSpec {latest} is available.\n\n"
            f"Current version: {APP_VERSION}\n"
            f"Latest version: {latest}\n\n"
            "Download the update now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        yes_btn = box.button(QMessageBox.StandardButton.Yes)
        no_btn = box.button(QMessageBox.StandardButton.No)
        if yes_btn:
            yes_btn.setText("Download Now")
        if no_btn:
            no_btn.setText("Later")

        if box.exec() == int(QMessageBox.StandardButton.Yes):
            self._download_startup_update()

    def _download_startup_update(self):
        if not self._startup_update_info or self._startup_update_download_worker is not None:
            return

        self._status_bar.showMessage("Downloading app update...")
        package_kind = str((self._startup_update_info or {}).get('package_kind') or 'installer')
        package_label = "portable update package" if package_kind == "portable" else "installer"
        self._log_panel.append(f"  App update available — downloading {package_label}...\n", 'info')
        self._startup_update_download_worker = UpdateDownloadWorker(
            dict(self._startup_update_info), self)
        self._startup_update_download_worker.progress.connect(
            self._on_startup_update_download_progress)
        self._startup_update_download_worker.finished.connect(
            self._on_startup_update_download_finished)
        self._startup_update_download_worker.error.connect(
            self._on_startup_update_download_error)
        self._startup_update_download_worker.start()

    def _on_startup_update_download_progress(self, percent, message):
        self._status_bar.showMessage(message)

    def _on_startup_update_download_finished(self, result):
        self._startup_update_download_worker = None
        self._startup_update_info = dict(self._startup_update_info or {})
        self._startup_update_info.update({
            'available': True,
            'downloaded': True,
            'package_path': result.get('package_path') or result.get('installer_path'),
            'installer_path': result.get('installer_path'),
            'package_kind': result.get('package_kind') or self._startup_update_info.get('package_kind'),
            'latest_version': result.get('version') or self._startup_update_info.get('latest_version'),
            'message': result.get('message', 'Update downloaded and ready to install.'),
        })
        self._status_bar.showMessage(self._startup_update_info['message'])
        self._log_panel.append(
            f"  {self._startup_update_info['message']}\n",
            'success')
        if self._setup_window is not None:
            self._show_setup_update()
        else:
            self._startup_update_prompt_shown = True
            self._prompt_install_ready_update()

    def _on_startup_update_download_error(self, message):
        self._startup_update_download_worker = None
        self._show_setup_update()
        if self._setup_window is not None:
            self._setup_window.update_action.setText("Update download failed · Retry")
        self._status_bar.showMessage("Update download failed")
        self._log_panel.append(f"  Update download failed: {message}\n", 'error')

    def _prompt_install_ready_update(self, *, from_setup=False):
        if self._scan_in_progress or self._upload_active or (self._startup_dialog_open and not from_setup):
            QTimer.singleShot(1500, self._prompt_install_ready_update)
            return
        package_path = self._startup_update_info.get('package_path') if self._startup_update_info else None
        if not package_path and self._startup_update_info:
            package_path = self._startup_update_info.get('installer_path')
        package_kind = str((self._startup_update_info or {}).get('package_kind') or 'installer')
        if not package_path:
            return

        latest = self._startup_update_info.get('latest_version') or 'Unknown'
        if package_kind == 'portable':
            message = (
                f"PC AutoSpec {latest} is ready to apply.\n\n"
                "The portable update will replace the app files on the USB after PC AutoSpec closes.\n"
                "It will not register PC AutoSpec as an installed app on this machine.\n"
                "PC AutoSpec should reopen automatically when the portable update finishes.\n\n"
                "Apply it now?"
            )
        else:
            message = (
                f"PC AutoSpec {latest} is ready to install.\n\n"
                "The installer will open after PC AutoSpec closes.\n"
                "It will prefill the folder PC AutoSpec is currently running from,\n"
                "so USB updates stay on the USB by default.\n"
                "Install it now?"
            )
        box = _make_msgbox(
            self._setup_window if from_setup else self,
            "Install Update",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        yes_btn = box.button(QMessageBox.StandardButton.Yes)
        no_btn = box.button(QMessageBox.StandardButton.No)
        if yes_btn:
            yes_btn.setText("Install Now")
        if no_btn:
            no_btn.setText("Later")

        if box.exec() != int(QMessageBox.StandardButton.Yes):
            return

        try:
            launch_pending_update(package_path, expected_sha256=self._startup_update_info.get('sha256'))
        except Exception as e:
            logging.error(f"Could not launch downloaded update: {e}", exc_info=True)
            QMessageBox.critical(
                self,
                "Update Failed",
                f"Could not launch the update:\n\n{e}",
            )
            return

        app = QApplication.instance()
        if app:
            self._cleanup_sensors()
            app.setProperty("pcautospec_update_in_progress", True)
            app.quit()

    def _open_settings(self):
        dlg = SettingsDialog(self._settings, self)
        if dlg.exec() == SettingsDialog.Accepted and dlg.saved_settings:
            self._settings = load_settings()

        self._show_registration_name(hub_registration.cached_label())

    def _open_job_setup(self):
        """Re-open the Job Setup dialog when the app is idle."""
        if self._scan_in_progress or self._upload_active:
            self._status_bar.showMessage("Scan or upload already running")
            return
        if self._inventory is None and not self._completed_scan_at:
            from inventory_prefetch import StartupInventory
            self._inventory = StartupInventory()
            self._inventory.start()
        self._show_startup_dialog()

    # ── Cleanup ───────────────────────────────────────────────────

    def closeEvent(self, event):
        if any(w is not None and w.isRunning() for w in
               (self._startup_update_check_worker, self._startup_update_download_worker)):
            event.ignore()
            self._status_bar.showMessage("Please wait for the update check or download to finish")
            return
        if self._upload_active or self._scan_in_progress:
            event.ignore()
            self._status_bar.showMessage("Please wait for the scan or upload to finish before closing")
            return
        logging.info("Window close event triggered")
        if self._gpu_worker:
            self._gpu_worker.stop()
            logging.info("GPU monitoring thread stopped")
        self._cleanup_sensors()
        event.accept()

    def _cleanup_sensors(self):
        if self._lhm_wait_timer:
            self._lhm_wait_timer.stop()
        self._stop_lhm()
        warning = self._pawn_session.cleanup(lambda: self._count_running_lhm_processes() != 0)
        if warning:
            logging.warning(warning)
            QMessageBox.warning(self, "PawnIO cleanup", warning)
        logging.info("Application closed")

    def _prompt_eject(self):
        """Ask tech if they want to eject the USB after the app closes."""
        import subprocess
        import json
        try:
            app_dir = get_app_dir()
            drive = os.path.splitdrive(app_dir)[0]
            if not drive:
                return

            # Prompt only when running from a USB/removable drive. Some modern
            # USB SSDs report as "fixed", so also check the underlying bus/interface.
            ps_check = f"""
            $logical = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='{drive}'" -ErrorAction SilentlyContinue
            if (-not $logical) {{ return }}
            $partition = @(Get-CimAssociatedInstance -InputObject $logical -ResultClassName Win32_DiskPartition -ErrorAction SilentlyContinue)[0]
            $disk = $null
            if ($partition) {{
                $disk = @(Get-CimAssociatedInstance -InputObject $partition -ResultClassName Win32_DiskDrive -ErrorAction SilentlyContinue)[0]
            }}
            [PSCustomObject]@{{
                Drive = '{drive}'
                DriveType = [string]$logical.DriveType
                InterfaceType = if ($disk) {{ $disk.InterfaceType }} else {{ '' }}
                Model = if ($disk) {{ $disk.Model }} else {{ '' }}
                PNPDeviceID = if ($disk) {{ $disk.PNPDeviceID }} else {{ '' }}
            }} | ConvertTo-Json -Compress
            """
            result = subprocess.run(
                ['powershell', '-NoProfile', '-Command', ps_check],
                capture_output=True, text=True, timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
                cwd=_get_safe_windows_workdir()
            )
            drive_info = json.loads(result.stdout.strip()) if result.stdout.strip() else {}
            drive_type = str(drive_info.get('DriveType', '')).strip()
            interface_type = str(drive_info.get('InterfaceType', '')).upper()
            model = str(drive_info.get('Model', '')).upper()
            pnp_id = str(drive_info.get('PNPDeviceID', '')).upper()
            is_usb_drive = (
                drive_type == '2'
                or 'USB' in interface_type
                or pnp_id.startswith('USB')
                or 'USB' in model
            )
            if not is_usb_drive:
                return  # Not a removable/USB drive — skip silently

            box = QMessageBox()
            box.setWindowTitle("Eject USB?")
            box.setText(
                f"PC AutoSpec will close first, then Windows will try to eject {drive}.\n\n"
                "Do that now?"
            )
            box.setWindowModality(Qt.WindowModality.ApplicationModal)
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.setDefaultButton(QMessageBox.Yes)
            _ep = QPalette()
            _ep.setColor(QPalette.ColorRole.Window,     QColor("#f5f5f5"))
            _ep.setColor(QPalette.ColorRole.WindowText, QColor("#1a1a1a"))
            _ep.setColor(QPalette.ColorRole.Button,     QColor("#10B981"))
            _ep.setColor(QPalette.ColorRole.ButtonText, QColor("#ffffff"))
            box.setPalette(_ep)
            box.setStyleSheet(
                "QMessageBox { background-color: #f5f5f5; color: #1a1a1a; }"
                "QLabel { color: #1a1a1a; font-size: 10pt; }"
                "QPushButton { background-color: #10B981; color: white; "
                "border-radius: 4px; padding: 6px 16px; font-size: 9pt; }"
            )

            if box.exec() == QMessageBox.Yes.value:
                ps_eject = f"""
                Start-Sleep -Seconds 5
                $shell = New-Object -ComObject Shell.Application
                $d = $shell.Namespace('{drive}\\')
                if ($d) {{ $d.Self.InvokeVerb('Eject') }}
                """
                creationflags = (
                    getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                    | getattr(subprocess, 'DETACHED_PROCESS', 0)
                    | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
                )
                subprocess.Popen(
                    ['powershell', '-NoProfile', '-Command', ps_eject],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=creationflags,
                    cwd=_get_safe_windows_workdir()
                )
                logging.info(f"USB eject scheduled for {drive} after app exit")
            else:
                logging.info("USB eject declined by user")

        except Exception as e:
            logging.warning(f"USB eject prompt failed: {e}")


# ─── Entry point ──────────────────────────────────────────────────────

def main():
    """Main entry point — called from run.py."""
    app_start = datetime.now()
    log_file = setup_logging()
    logging.info('Session Start: %s', app_start.isoformat(timespec='seconds'))
    exit_code = 1
    try:
        exit_code = _run_application(app_start, log_file)
    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        raise
    except Exception:
        logging.critical('Application failed', exc_info=True)
        raise
    finally:
        finalize_log(log_file, exit_code)
    sys.exit(exit_code)


def _app_icon():
    assets = Path(get_assets_dir())
    icon = QIcon(str(assets / 'icon.ico'))
    if icon.pixmap(32, 32).isNull():
        icon = QIcon(str(assets / 'icon.png'))
    return icon


def _set_windows_app_id():
    # Set shell identity before Qt creates windows for the Python-hosted USB app.
    import ctypes
    try:
        set_id = ctypes.WinDLL('shell32').SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [ctypes.c_wchar_p]
        set_id.restype = ctypes.c_long
        identity = 'OneBiteTechnology.PCAutoSpec'
        if Path(sys.executable).name.lower() == 'pcautospecui.exe':
            from windows_taskbar import USB_ID
            identity = USB_ID
        result = set_id(identity)
        logging.info('Taskbar identity %s, host %s', identity, Path(sys.executable).name)
        if result:
            logging.warning("Windows taskbar identity returned %s", result)
    except (AttributeError, OSError):
        logging.warning("Windows taskbar identity unavailable", exc_info=True)


def _apply_windows_icons(window, user32):
    import ctypes
    from ctypes import wintypes
    load = user32.LoadImageW
    load.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
    load.restype = wintypes.HANDLE
    send = user32.SendMessageW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    send.restype = ctypes.c_ssize_t
    destroy = user32.DestroyIcon
    destroy.argtypes = [wintypes.HICON]
    destroy.restype = wintypes.BOOL
    path = str(Path(get_assets_dir()) / 'icon.ico')
    hwnd = int(window.winId())
    # Keep our handles alive for the window lifetime. Qt owns its original icons.
    for kind, metric in ((0, 49), (1, 11)):  # ICON_SMALL / ICON_BIG
        size = user32.GetSystemMetrics(metric)
        handle = load(None, path, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if not handle:
            logging.warning("Could not load native window icon at %s px", size)
            continue
        window.destroyed.connect(lambda *_, icon=handle: destroy(icon))
        send(hwnd, 0x0080, kind, handle)  # WM_SETICON
        if send(hwnd, 0x007F, kind, 0) != handle:  # WM_GETICON
            logging.warning("Windows did not confirm window icon at %s px", size)
        else:
            logging.info("Windows confirmed PCAutoSpec window icon at %s px", size)


def _verify_startup_drive():
    from dialogs import _registration_code, _registration_message
    try:
        hub_registration.prepare_registration()
        return True
    except hub_registration.DriveMismatch as exc:
        _registration_message(None, str(exc))
    except hub_registration.RegistrationError as exc:
        _registration_message(None, str(exc))
        return False
    while True:
        code = _registration_code(None)
        if code is None:
            return False
        try:
            label = hub_registration.register(code)
            hub_registration.prepare_registration()
        except hub_registration.RegistrationError as exc:
            _registration_message(None, str(exc))
            continue
        _registration_message(None, "Registration active. " + label)
        return True


def _run_application(app_start, log_file):

    # Session header
    logging.info("=" * 70)
    logging.info(f"=== {APP_NAME} v{APP_VERSION} ===")
    if is_usb_trial():
        logging.info("USB build: beta.59 (updates enabled: %s)", updates_enabled())

    if hasattr(sys, '_MEIPASS'):
        logging.info("Running Mode: Bundled executable (PyInstaller)")
    else:
        logging.info("Running Mode: Source (Python interpreter)")

    machine = os.environ.get('COMPUTERNAME', 'Unknown')
    user = os.environ.get('USERNAME', 'Unknown')
    logging.info(f"Machine: {machine}")
    logging.info(f"Windows User: {user}")

    is_admin = check_admin_privileges()
    mode = 'Full Diagnostics (Admin)' if is_admin else 'Standard Mode (Not Admin)'
    logging.info(f"Run Mode: {mode}")

    if sys.platform == 'win32':
        wv = sys.getwindowsversion()
        logging.info(f"Platform: Windows {wv.major}.{wv.minor} "
                     f"Build {wv.build}")
    logging.info(f"Python: {sys.version.split()[0]}")
    logging.info("=" * 70)

    if sys.platform == 'win32':
        _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(_app_icon())
    app.setStyleSheet(build_stylesheet())

    if not acquire_single_instance_lock():
        logging.warning("Another PC AutoSpec instance is already running; exiting duplicate launch")
        QMessageBox.warning(
            None,
            "Already Running",
            "PC AutoSpec is already open on this machine.\n\n"
            "Close the existing window before starting another copy."
        )
        sys.exit(0)

    # Never display a copied USB name or start a Hub worker before this gate.
    if not _verify_startup_drive():
        sys.exit(0)

    # First use — require initial setup before loading the main window
    if not is_usb_trial() and not is_first_run_setup_complete():
        welcome = WelcomeDialog()
        if welcome.exec() != WelcomeDialog.Accepted:
            logging.info("First-use setup cancelled by user")
            sys.exit(0)

    try:
        window = MainWindow(log_file)
    except Exception as e:
        logging.critical(f"MainWindow failed to initialize: {e}", exc_info=True)
        QMessageBox.critical(None, "Startup Error",
            f"AutoSpec failed to start:\n\n{e}\n\nCheck the log file for details.")
        sys.exit(1)
    # Attach the native icons before the first taskbar button is created.
    if sys.platform == 'win32':
        import ctypes
        try:
            _apply_windows_icons(window, ctypes.WinDLL('user32'))
        except (OSError, AttributeError, ctypes.ArgumentError):
            logging.warning("Using Qt window icon only", exc_info=True)

    if sys.platform == 'win32' and is_usb_trial():
        from windows_taskbar import set_taskbar
        set_taskbar(window, get_app_dir())
        app.aboutToQuit.connect(lambda: set_taskbar(window, get_app_dir(), clear=True))
    window.showMaximized()
    init_elapsed = (datetime.now() - app_start).total_seconds()
    logging.info(f"Application initialized in {init_elapsed:.2f} seconds, "
                 f"starting main loop")

    try:
        exit_code = app.exec()
    finally:
        window._cleanup_sensors()

    runtime = (datetime.now() - app_start).total_seconds()
    logging.info(f"Application main loop exited after "
                 f"{runtime:.2f} seconds")
    logging.info("=" * 70)
    logging.info(f"Duration: {str(datetime.now() - app_start).split('.')[0]}")
    # The outer main finalizer records application exit on every path.
    logging.info("=" * 70)

    return exit_code
