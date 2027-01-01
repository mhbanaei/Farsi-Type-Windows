#!/usr/bin/env python
"""Build PersianDictation.exe with PyInstaller and wrap it in the Inno Setup installer."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MAIN = ROOT / "main.py"
SPEC = ROOT / "PersianDictation.spec"
ISS = ROOT / "installer.iss"


def app_version():
    text = MAIN.read_text(encoding="utf-8")
    match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
    if not match:
        raise SystemExit("APP_VERSION not found in main.py")
    return match.group(1)


def find_iscc():
    candidates = []
    env = os.environ.get("ISCC")
    if env:
        candidates.append(Path(env))
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe"
    pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe"
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe"
    candidates += [local, pf86, pf]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    found = shutil.which("ISCC.exe") or shutil.which("iscc")
    if found:
        return Path(found)
    raise SystemExit(
        "ISCC.exe not found. Install Inno Setup 6 first: "
        "winget install --id JRSoftware.InnoSetup -e"
    )


def run(cmd):
    print(">", " ".join(str(c) for c in cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def main():
    version = app_version()
    print(f"Persian Dictation v{version}")
    if "--skip-app" not in sys.argv:
        run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)])
    app_exe = ROOT / "dist" / "PersianDictation" / "PersianDictation.exe"
    if not app_exe.exists():
        raise SystemExit(f"App exe not found: {app_exe}")
    icon = ROOT / "assets" / "persian_dictation.ico"
    if not icon.exists():
        raise SystemExit(f"Icon not found: {icon}")
    run([str(find_iscc()), f"/DAppVersion={version}", str(ISS)])
    out = ROOT / "dist_installer" / f"PersianDictation-Setup-{version}.exe"
    if not out.exists():
        raise SystemExit(f"Installer was not created: {out}")
    print(f"Created {out} ({out.stat().st_size / (1024 * 1024):.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
