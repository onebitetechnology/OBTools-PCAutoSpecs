from hashlib import sha256
from zipfile import ZipFile

import pytest
import portable_updater as usb


@pytest.fixture
def kit(tmp_path, monkeypatch):
    cache = tmp_path / ".pcautospec-updates"
    cache.mkdir()
    monkeypatch.setattr(usb, "ROOT", tmp_path)
    monkeypatch.setattr(usb, "CACHE", cache)
    monkeypatch.setattr(usb, "LOG", cache / "portable-apply.log")
    (tmp_path / "portable-updates.enabled").touch()
    (tmp_path / "src").mkdir()
    files = {"PCAutoSpec.exe": b"MZnew", "src/settings.py": b"APP_VERSION = '2.2.45-beta.58'"}
    package = cache / "PCAutoSpec-portable-2.2.45-beta.58.zip"
    with ZipFile(package, "w") as archive:
        for name, data in files.items():
            (tmp_path / name).write_bytes(b"old")
            archive.writestr(name, data)
    return package, files


def verify(path):
    return usb.verified_payload(path, sha256(path.read_bytes()).hexdigest())


@pytest.mark.parametrize("name", ["../run.py", "settings.json", "src/SETTINGS.py",
                                  "src/portable_updater.py", "python/pythonw.exe", "src/../run.py"])
def test_reject(kit, name):
    package, _ = kit
    with ZipFile(package, "a") as archive:
        archive.writestr(name, b"")
    with pytest.raises(ValueError):
        verify(package)


def test_integrity(kit):
    package, _ = kit
    with pytest.raises(ValueError, match="checksum"):
        usb.verified_payload(package, "0" * 64)
    with pytest.raises(ValueError, match="version"):
        verify(package.rename(package.with_name(package.name.replace("58", "59"))))


@pytest.mark.parametrize("mode", ["ok", "locked", "exit", "alive"])
def test_install(kit, monkeypatch, mode):
    package, files = kit
    version, payload = verify(package)
    assert files == payload
    real = usb.replace_file

    def write(path, data, attempt):
        if mode == "locked" and path.name == "settings.py":
            raise PermissionError("locked")
        real(path, data, attempt)

    def start(target, tick):
        assert target == version
        if mode == "exit":
            raise RuntimeError("failed")
        if mode == "alive":
            raise usb.StartupUnconfirmed()

    monkeypatch.setattr(usb, "replace_file", write)
    monkeypatch.setattr(usb, "restart", start)
    args = (files, version, "test", lambda *args: None, None)
    if mode == "ok":
        usb.install(*args)
    else:
        with pytest.raises(usb.StartupUnconfirmed if mode == "alive" else RuntimeError):
            usb.install(*args)
    with ZipFile(usb.CACHE / "rollback-test.zip") as archive:
        for name, data in files.items():
            assert archive.read(name) == b"old"
            assert (usb.ROOT / name).read_bytes() == (data if mode in ("ok", "alive") else b"old")
    assert not list(usb.ROOT.rglob("*.tmp"))
