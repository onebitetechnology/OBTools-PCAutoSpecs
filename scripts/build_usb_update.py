"""Build the small update for USB kits. Never package local state."""
import hashlib
from pathlib import Path
import shutil
import zipfile

root = Path(__file__).resolve().parents[1]
dest = root / "release"
dest.mkdir(exist_ok=True)
launcher = (root / "scripts/usb-kit/PCAutoSpec.exe").read_bytes()
if hashlib.sha256(launcher).hexdigest() != "eeb8b53ac78e3e3e4ec7cc680492888fb6044b402de5199e4c8336a353e70f5d":
    raise ValueError("Unexpected USB launcher")
with zipfile.ZipFile(dest / "PCAutoSpec-USB.zip", "x", zipfile.ZIP_DEFLATED) as out:
    out.writestr("PCAutoSpec.exe", launcher)
    for name in ("settings", "__init__", "dialogs", "AutoSpecUploaderGUI", "hub_registration", "updater",
                 "workers", "report_formatter", "system_specs", "panels"):
        path = "src/" + name + ".py"
        data = (root / path).read_bytes()
        compile(data, path, "exec")
        out.writestr(path, data)
shutil.copyfile(root / "src/updater.py", dest / "updater.py")
