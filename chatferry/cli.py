"""Command line. Every step works on copies; only `restore` changes a phone."""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from . import __version__, android, crypt15, device, pipeline, verify


def main(argv=None):
    ap = argparse.ArgumentParser(prog="chatferry", description="Carry WhatsApp chats from Android to iPhone.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("gui", help="open the local web app (default port 8765)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--work", type=Path, default=Path.home() / "chatferry-work")

    s = sub.add_parser("pull", help="copy WhatsApp's folder from the Android phone over USB")
    s.add_argument("dest", type=Path)
    s.add_argument("--no-media", action="store_true")

    s = sub.add_parser("decrypt", help="decrypt msgstore.db.crypt15 (asks for the 64-digit key; never stored)")
    s.add_argument("src", type=Path)
    s.add_argument("dst", type=Path)

    s = sub.add_parser("inspect", help="count what can be imported from a decrypted msgstore.db")
    s.add_argument("msgstore", type=Path)

    s = sub.add_parser("backup", help="make a full, unencrypted backup of the connected iPhone")
    s.add_argument("dest", type=Path)

    s = sub.add_parser("convert", help="write the chats into a COPY of an iPhone backup")
    s.add_argument("msgstore", type=Path)
    s.add_argument("backup", type=Path, help="the backup folder (the one named after the iPhone's UDID)")
    s.add_argument("out", type=Path, help="new folder that will receive the converted copy")
    s.add_argument("--media", type=Path, metavar="WHATSAPP_DIR", help="Android WhatsApp folder, to carry media")

    s = sub.add_parser("repair", help="re-apply fixes to a backup of a phone that already has converted chats")
    s.add_argument("backup", type=Path)
    s.add_argument("out", type=Path)

    s = sub.add_parser("media", help="attach Android photos, videos, voice notes etc. to chats already converted")
    s.add_argument("msgstore", type=Path, help="decrypted Android msgstore.db")
    s.add_argument("whatsapp_dir", type=Path, help="Android WhatsApp folder (holds Media/)")
    s.add_argument("backup", type=Path, help="fresh backup of the iPhone that already has the converted text")
    s.add_argument("out", type=Path)

    s = sub.add_parser("verify", help="re-check a converted backup")
    s.add_argument("backup", type=Path)

    s = sub.add_parser("restore", help="restore a converted backup onto the iPhone (replaces its data)")
    s.add_argument("out", type=Path, help="the folder given to `convert` as OUT")
    s.add_argument("--yes", action="store_true", help="skip the typed confirmation")
    s.add_argument("--full", action="store_true",
                   help="also restore system files and settings (wipes the keychain with unencrypted backups)")

    a = ap.parse_args(argv)
    if a.cmd == "gui":
        from .server import serve
        serve(a.port, a.work)
    elif a.cmd == "pull":
        device.android_pull(a.dest, print, media=not a.no_media)
    elif a.cmd == "decrypt":
        key = crypt15.parse_key(getpass.getpass("64-digit key (input hidden): "))
        n = crypt15.decrypt_file(a.src, a.dst, key)
        print(f"decrypted {n:,} bytes -> {a.dst}")
    elif a.cmd == "inspect":
        print(json.dumps(android.summary(android.read(a.msgstore)), indent=1))
    elif a.cmd == "backup":
        print(device.iphone_backup(a.dest, print))
    elif a.cmd == "convert":
        r = pipeline.convert(a.msgstore, a.backup, a.out, a.media, with_media=a.media is not None)
        print(json.dumps(r, indent=1))
    elif a.cmd == "media":
        r = pipeline.add_media(a.backup, a.out, a.msgstore, [a.whatsapp_dir])
        print(json.dumps({"stats": r["stats"], "checks": r["checks"], "backup": r["backup"]}, indent=1))
    elif a.cmd == "repair":
        print(json.dumps(pipeline.repair(a.backup, a.out), indent=1))
    elif a.cmd == "verify":
        res = verify.check(a.backup)
        for n, ok, d in res:
            print(("PASS " if ok else "FAIL ") + n + (f" ({d})" if d else ""))
        sys.exit(0 if all(ok for _, ok, _ in res) else 1)
    elif a.cmd == "restore":
        subs = [p for p in a.out.iterdir() if (p / "Manifest.db").exists()]
        if len(subs) != 1:
            sys.exit("expected exactly one converted backup inside " + str(a.out))
        print("This replaces the iPhone's current data with the converted backup.\n"
              "Turn off Find My on the iPhone first (Settings > your name > Find My).")
        if not a.yes and input("Type RESTORE to continue: ").strip() != "RESTORE":
            sys.exit("cancelled")
        device.iphone_restore(a.out, subs[0].name, print, system=a.full)


if __name__ == "__main__":
    main()
