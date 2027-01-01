"""GitHub Releases update checks for Persian Dictation."""

import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

REPO = "mhbanaei/FarsiVoice"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
USER_AGENT = "PersianDictation-Updater"


class UpdateError(Exception):
    """Update check or download problem with a user-readable message."""


def parse_version(value):
    """Turn 'v2.1.0' or '2.1.0-beta' into a tuple of integers."""
    text = str(value or "").strip().lstrip("vV")
    if not text:
        return ()
    parts = []
    for piece in text.replace("-", ".").replace("_", ".").split("."):
        digits = ""
        for ch in piece:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def is_newer(latest, current):
    a = parse_version(latest)
    b = parse_version(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    a += (0,) * (n - len(a))
    b += (0,) * (n - len(b))
    return a > b


def _pick_installer(assets):
    exes = []
    for asset in assets or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name.lower().endswith(".exe") and url:
            exes.append((name, url))
    if not exes:
        return None, None
    for name, url in exes:
        if "setup" in name.lower():
            return name, url
    return exes[0]


def fetch_latest_release(timeout=12, api_url=API_URL):
    """Return info about the latest published release, or raise UpdateError."""
    req = urllib.request.Request(
        api_url,
        headers={"User-Agent": USER_AGENT,
                 "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("No published release found") from e
        if e.code == 403:
            raise UpdateError("GitHub rate limit reached, try again later") from e
        raise UpdateError(f"GitHub returned HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise UpdateError("Cannot reach GitHub") from e
    except Exception as e:
        raise UpdateError("Invalid release data") from e
    tag = str(data.get("tag_name") or "")
    version = tag.lstrip("vV")
    if not parse_version(version):
        raise UpdateError("Latest release has no version tag")
    installer_name, installer_url = _pick_installer(data.get("assets"))
    return {
        "version": version,
        "tag": tag,
        "name": str(data.get("name") or ""),
        "notes": str(data.get("body") or ""),
        "installer_name": installer_name,
        "installer_url": installer_url,
    }


def safe_installer_name(version):
    clean = "".join(ch for ch in str(version) if ch.isalnum() or ch in "._-")
    return f"PersianDictation-Setup-{clean}.exe"


def download_file(url, dest, timeout=120, chunk_size=262144):
    """Download url to dest atomically; raise UpdateError on failure."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    tmp = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, \
                open(tmp, "wb") as f:
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                f.write(chunk)
        if tmp.stat().st_size == 0:
            raise UpdateError("Downloaded file is empty")
        os.replace(str(tmp), str(dest))
    except UpdateError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    except Exception as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise UpdateError("Download failed: " + str(e)) from e
    return dest


def installer_command(path):
    return [str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
            "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"]


def run_installer(path):
    subprocess.Popen(installer_command(path), close_fds=True)
