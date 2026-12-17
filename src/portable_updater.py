"""USB source-kit updates. Run independently of the closing Qt application."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".pcautospec-updates"
LOG = CACHE / "portable-apply.log"
LIMIT = 32 * 1024 * 1024


def log(message):
    with LOG.open("a", encoding="utf-8") as stream:
        print(datetime.now().isoformat(timespec="seconds"), message, file=stream)
        stream.flush()
        os.fsync(stream.fileno())


def verified_payload(package, digest):
    match = re.fullmatch(r"PCAutoSpec-portable-(\d+\.\d+\.\d+(?:-[\w.-]+)?)\.zip", package.name)
    if (not match or package.resolve().parent != CACHE or package.stat().st_size > LIMIT
            or not (ROOT / "portable-updates.enabled").is_file()):
        raise ValueError("Expected a source-kit update in the USB update folder.")
    blob = package.read_bytes()
    if sha256(blob).hexdigest() != digest:
        raise ValueError("Package checksum mismatch. Check for updates again.")
    version = match[1]
    payload = {}
    with ZipFile(BytesIO(blob)) as archive:
        if sum(i.file_size for i in archive.infolist()) > LIMIT:
            raise ValueError("Update too large for this source kit.")
        for item in archive.infolist():
            name = item.filename
            if name == "src/":
                continue
            if (name != "PCAutoSpec.exe" and not re.fullmatch(r"src/[A-Za-z_]\w*\.py", name)
                    or name.casefold() in payload or name.casefold() == "src/portable_updater.py"
                    or (ROOT / name).resolve() != ROOT / name or not (ROOT / name).is_file()):
                raise ValueError("Unsupported or duplicate update entry: " + name)
            data = archive.read(item)
            if name.endswith(".py"):
                compile(data, name, "exec")
            payload[name.casefold()] = (name, data)
    files = dict(payload.values())
    if not files.get("PCAutoSpec.exe", b"").startswith(b"MZ") or not re.search(
            rb"(?m)^APP_VERSION = ['\"]" + re.escape(version.encode()) + rb"['\"]\s*$",
            files.get("src/settings.py", b"")):
        raise ValueError("Missing launcher or incorrect application version.")
    return version, files


def replace_file(path, data, attempt):
    temp = path.with_name(f".{path.name}.{attempt}.tmp")
    with temp.open("xb") as stream:
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
        if path.read_bytes() != data:
            raise OSError(f"Readback failed for {path.name}")
    finally:
        temp.unlink(missing_ok=True)


class StartupUnconfirmed(Exception):
    """A process may still be using the new files. Never overwrite it."""


def restart(version, tick):
    logs = ROOT / "logs"
    previous = set(logs.glob("AutoSpecUploader_*.log"))
    child = subprocess.Popen([str(ROOT / "python/PCAutoSpecUI.exe"), "-B", str(ROOT / "run.py")],
                             cwd=ROOT)
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise RuntimeError("Updated app closed before initialization.")
            for path in logs.glob(f"AutoSpecUploader_*_{child.pid}.log"):
                if path not in previous:
                    with path.open(encoding="utf-8", errors="replace") as stream:
                        header = stream.read(131072)
                    if f"=== PC AutoSpec v{version} ===" in header and "Application initialized in " in header:
                        return
            tick()
        raise TimeoutError("No startup confirmation.")
    except Exception as exc:
        if child.poll() is None:
            raise StartupUnconfirmed("App still running. Check its version before retrying. Backup retained.") from exc
        raise


def install(files, version, attempt, progress, tick):
    progress("Saving the previous version", 35)
    backup = CACHE / f"rollback-{attempt}.zip"
    old = {name: (ROOT / name).read_bytes() for name in files}
    with ZipFile(backup, "x", ZIP_DEFLATED) as archive:
        for name, data in old.items():
            archive.writestr(name, data)
    with ZipFile(backup) as archive:
        if {key: archive.read(key) for key in archive.namelist()} != old:
            raise OSError("Recovery copy failed verification.")
    log("Verified " + backup.name)
    touched = []
    try:
        for i, (name, data) in enumerate(files.items()):
            progress("Installing " + name, 45 + 35 * i // len(files))
            if (ROOT / name).read_bytes() != old[name]:
                raise RuntimeError("File changed during update: " + name)
            if old[name] != data:
                touched.append(name)
                replace_file(ROOT / name, data, attempt)
        progress("Starting PCAutoSpec " + version, 90)
        restart(version, tick)
    except StartupUnconfirmed:
        raise
    except Exception as exc:
        failures = []
        for name in reversed(touched):
            try:
                if (ROOT / name).read_bytes() != old[name]:
                    replace_file(ROOT / name, old[name], attempt)
            except Exception:
                failures.append(name)
        if failures:
            raise RuntimeError(f"Recovery incomplete for {failures}. Keep {backup.name}.") from exc
        raise RuntimeError(f"{exc}\nPrevious version restored. Reopen PCAutoSpec.") from exc
    progress("Verified PCAutoSpec " + version, 100)


def launch_pending_update(package_path, *, expected_sha256=None):
    attempt = uuid4().hex
    log("Install requested " + attempt)
    ready = CACHE / (attempt + ".ready")
    try:
        if not expected_sha256:
            raise ValueError("Missing update checksum.")
        proc = subprocess.Popen([str(ROOT / "python/pythonw.exe"), "-B", str(Path(__file__).resolve()),
                                 str(os.getpid()), str(Path(package_path).resolve()), expected_sha256, attempt],
                                cwd=ROOT)
        deadline = time.monotonic() + 45
        while proc.poll() is None:
            if ready.exists():
                return
            if time.monotonic() >= deadline:
                proc.terminate()
                proc.wait()
                raise TimeoutError("USB updater timed out before setup.")
            time.sleep(.1)
        raise RuntimeError("USB updater could not start. See portable-apply.log.")
    except Exception:
        log(traceback.format_exc())
        raise
    finally:
        ready.unlink(missing_ok=True)


def main(pid, package, digest, attempt):
    log("Helper started " + attempt)
    import psutil
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QProgressDialog, QMessageBox

    parent = psutil.Process(int(pid))
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    class UpdateProgress(QProgressDialog):
        def reject(self):
            # Escape cannot interrupt a partially applied transaction.
            pass

    dialog = UpdateProgress("", "", 0, 100)
    dialog.setWindowTitle("Updating PCAutoSpec")
    dialog.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint |
                          Qt.WindowType.WindowTitleHint)
    dialog.setMinimumWidth(425)
    dialog.setCancelButton(None)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    dialog.setMinimumDuration(0)
    dialog.show()

    def tick():
        app.processEvents()
        time.sleep(.12)

    def progress(message, value):
        log(message)
        dialog.setLabelText(message + "\nKeep the USB connected.")
        dialog.setValue(value)
        app.processEvents()

    handed_off = False
    try:
        progress("Checking the downloaded update", 5)
        version, files = verified_payload(Path(package), digest)
        progress("Waiting for PCAutoSpec to close", 20)
        (CACHE / (attempt + ".ready")).touch(exist_ok=False)
        handed_off = True
        deadline = time.monotonic() + 120
        while parent.is_running():
            if time.monotonic() >= deadline:
                raise TimeoutError("PCAutoSpec is still open. No files changed.")
            tick()
        install(files, version, attempt, progress, tick)
        for _ in range(8):
            tick()
    except Exception as exc:
        log(traceback.format_exc())
        if not handed_off:
            return 1
        dialog.hide()
        QMessageBox.critical(None, "PCAutoSpec update failed", f"{exc}\n\nLog: {LOG}")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except Exception:
        log(traceback.format_exc())
        raise
