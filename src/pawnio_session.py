"""Own only an interactive, verified PawnIO installation created by this process."""
import hashlib
import logging
import os
from pathlib import Path
import subprocess
import tempfile
import time

# The embedded installer in the shipped LibreHardwareMonitor.exe. Re-verify on vendor upgrades.
SETUP_SHA256 = 'a3a46226c5e2824f4cdd42be0eecbabfc672c86f7889710f5ab1e6ad385b47a0'
UNINSTALL_KEY = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\PawnIO'
SERVICE_KEY = r'SYSTEM\CurrentControlSet\Services\PawnIO'


def _registered(key, view):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view):
            return True
    except FileNotFoundError:
        return False


def _home():
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\CurrentVersion',
                        0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        return Path(winreg.QueryValueEx(key, 'ProgramFilesDir')[0]) / 'PawnIO'


def _present():
    import winreg
    if any(_registered(UNINSTALL_KEY, flag) for flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)):
        return True
    if _registered(SERVICE_KEY, winreg.KEY_WOW64_64KEY):
        return True
    for path in (_home(), Path(os.environ['SystemRoot']) / 'System32' / 'drivers' / 'PawnIO.sys'):
        try:
            path.lstat()
            return True
        except FileNotFoundError:
            continue
    return False


def _verified_install():
    import winreg
    if not any(_registered(UNINSTALL_KEY, flag) for flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)):
        return None
    path = _home() / 'uninstall.exe'
    if path.resolve(strict=True) != path or hashlib.sha256(path.read_bytes()).hexdigest() != SETUP_SHA256:
        return None
    st = path.stat()
    return (path, st.st_ino, st.st_ctime_ns, st.st_mtime_ns)


def _installer(lhm):
    data = Path(lhm).read_bytes()
    # Length-prefixed .NET resource. Never run a different installer found on the PC.
    offset = 525200
    length = int.from_bytes(data[offset-4:offset], 'little')
    setup = data[offset:offset+length]
    if hashlib.sha256(setup).hexdigest() != SETUP_SHA256:
        raise ValueError('Unrecognized PawnIO installer')
    return setup


class PawnSession:
    def __init__(self):
        self.checked = self.ready = self.installed = self.finished = False
        self.identity = None

    def prepare(self, lhm):
        if self.checked:
            return self.ready
        self.checked = True
        try:
            if _present():
                logging.info("PawnIO already present before scan. Preserving existing installation.")
                self.ready = True
                return True
            payload = _installer(lhm)
            # Use the original interactive setup, so cancellation remains available.
            with tempfile.TemporaryDirectory(prefix='PCAutoSpec-PawnIO-') as folder:
                path = Path(folder) / 'PawnIO_setup.exe'
                path.write_bytes(payload)
                if _present():
                    return False
                result = subprocess.run([str(path)], cwd=folder, check=False)
                if result.returncode != 0:
                    self.installed = _present()
                    return False
                self.installed = _present()
                if self.installed:
                    self.identity = _verified_install()
                    logging.info("PawnIO installed this session. Removal identity verified: %s", bool(self.identity))
                    self.ready = True
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            logging.warning('Cannot verify temporary PawnIO setup: %s', type(error).__name__)
        return self.ready

    def cleanup(self, monitor_running):
        if self.finished or not self.installed:
            return None
        self.finished = True
        try:
            if not _present():
                logging.info("PawnIO already absent at cleanup")
                return None
            if not self.identity or monitor_running() or _verified_install() != self.identity:
                return 'PawnIO ownership or monitor shutdown could not be verified. Check Installed apps before returning this PC.'
            path = self.identity[0]
            result = subprocess.run([str(path), '-uninstall', '-silent'], cwd=path.parent.parent,
                                    timeout=60, check=False)
            if result.returncode == 3010:
                return 'PawnIO removal requires a Windows restart. Verify removal after restarting.'
            if result.returncode == 0:
                for _ in range(20):
                    if not _present():
                        logging.info('Temporary PawnIO installation removed and verified')
                        return None
                    time.sleep(.25)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            logging.warning('PawnIO cleanup could not be verified: %s', type(error).__name__)
        return 'Could not verify PawnIO removal. Check Installed apps before returning this PC.'
