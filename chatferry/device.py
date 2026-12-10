"""Talk to the phones: adb for Android, pymobiledevice3 for iPhone. Streams output to a log callback."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

Log = Callable[[str], None]
ANDROID_WA = "/sdcard/Android/media/com.whatsapp/WhatsApp"
PMD = [sys.executable, "-m", "pymobiledevice3"]


def _run(cmd, log: Log, check=True) -> int:
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    for line in p.stdout:
        line = line.rstrip()
        if line:
            log(line)
    rc = p.wait()
    if check and rc != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} {cmd[1] if len(cmd) > 1 else ''} failed (exit {rc})")
    return rc


# ---------------- Android ----------------
def adb_path() -> str | None:
    return shutil.which("adb")


def android_devices() -> list[dict]:
    if not adb_path():
        return []
    out = subprocess.run(["adb", "devices", "-l"], capture_output=True, text=True).stdout
    devs = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            model = next((p.split(":", 1)[1] for p in parts if p.startswith("model:")), None)
            devs.append({"serial": parts[0], "state": parts[1], "model": model})
    return devs


def android_pull(dest: Path, log: Log, media: bool = True, serial: str | None = None) -> Path:
    """Copy WhatsApp's Databases (and Media) folders from the phone. Read-only on the phone."""
    base = ["adb"] + (["-s", serial] if serial else [])
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for sub in (["Databases"] + (["Media"] if media else [])):
        log(f"Copying {sub} from the phone…")
        _run(base + ["pull", "-a", f"{ANDROID_WA}/{sub}", str(dest)], log)
    return dest


def newest_crypt15(whatsapp_root: Path) -> dict:
    """Pick the main backup and any newer incremental backups."""
    db = Path(whatsapp_root) / "Databases"
    main = db / "msgstore.db.crypt15"
    incs = sorted(db.glob("msgstore-increment-*.db.crypt15"),
                  key=lambda p: int(re.search(r"increment-(\d+)\.db", p.name).group(1))
                  if re.search(r"increment-(\d+)\.db", p.name) else 0)
    return {"main": main if main.exists() else None,
            "increments": [p for p in incs if re.fullmatch(r"msgstore-increment-\d+\.db\.crypt15", p.name)]}


# ---------------- iPhone ----------------
def iphone_devices() -> list[dict]:
    r = subprocess.run(PMD + ["usbmux", "list"], capture_output=True, text=True)
    try:
        return [{"udid": d.get("UniqueDeviceID") or d.get("Identifier"), "name": d.get("DeviceName"),
                 "ios": d.get("ProductVersion"), "model": d.get("ProductType")} for d in json.loads(r.stdout or "[]")]
    except json.JSONDecodeError:
        return []


def iphone_backup_encrypted() -> bool | None:
    r = subprocess.run(PMD + ["backup2", "encryption"], capture_output=True, text=True)
    s = r.stdout.strip().lower()
    return True if s.endswith("on") else False if s.endswith("off") else None


def iphone_backup(dest_root: Path, log: Log, udid: str | None = None) -> Path:
    dest_root = Path(dest_root)
    dest_root.mkdir(parents=True, exist_ok=True)
    log("Backing up the iPhone. Unlock it and enter the passcode if it asks.")
    _run(PMD + ["backup2", "backup", "--full", str(dest_root)] + (["--udid", udid] if udid else []), log)
    subs = sorted((p for p in dest_root.iterdir() if (p / "Manifest.db").exists()),
                  key=lambda p: (p / "Manifest.db").stat().st_mtime, reverse=True)
    return subs[0]


def iphone_restore(backup_root: Path, source_udid: str, log: Log, udid: str | None = None,
                   system: bool = False):
    """Restore the converted backup. Destructive for the phone's current data: callers must confirm first.

    By default only app data is restored (no system files, no settings), which leaves the phone's
    keychain, and so its saved logins, alone. ``system=True`` is a full restore, which with an
    unencrypted backup wipes the keychain."""
    log("Restoring. Keep the iPhone connected and unlocked; it reboots at the end.")
    flags = ["--system", "--settings"] if system else ["--no-system", "--no-settings"]
    _run(PMD + ["backup2", "restore", *flags, "--reboot", "--source", source_udid,
                str(backup_root)] + (["--udid", udid] if udid else []), log)
