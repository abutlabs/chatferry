"""Independent checks on a converted backup. Reads only."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .iosbackup import WHATSAPP_DOMAIN, Backup


def check(backup_dir: Path, store_copy: Path | None = None) -> list[tuple[str, bool, str]]:
    results = []

    def ok(name, cond, detail=""):
        results.append((name, bool(cond), detail))

    b = Backup(backup_dir)
    integrity = b.db.execute("PRAGMA integrity_check").fetchone()[0]
    ok("Manifest.db integrity", integrity == "ok", integrity)
    bad = 0
    total = 0
    for rel, flags in b.list(WHATSAPP_DOMAIN):
        if flags != 1:
            continue
        total += 1
        fid, _, blob = b.record(WHATSAPP_DOMAIN, rel)
        _, _, top = Backup._load(blob)
        p = b.content_path(WHATSAPP_DOMAIN, rel)
        if not p.exists() or p.stat().st_size != top.get("Size"):
            bad += 1
    ok("WhatsApp files match their recorded sizes", bad == 0, f"{total - bad}/{total}")

    path = store_copy
    if path is None:
        path = Path(backup_dir) / ".verify-ChatStorage.sqlite"
        b.extract(WHATSAPP_DOMAIN, "ChatStorage.sqlite", path)
    b.close()
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    ok("ChatStorage integrity", con.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    orphans = con.execute("SELECT count(*) FROM ZWAMESSAGE WHERE ZCHATSESSION IS NULL OR ZCHATSESSION "
                          "NOT IN (SELECT Z_PK FROM ZWACHATSESSION)").fetchone()[0]
    ok("every message belongs to a chat", orphans == 0, f"{orphans} orphans")
    dup = con.execute("SELECT count(*) FROM (SELECT ZCHATSESSION, ZSORT FROM ZWAMESSAGE "
                      "GROUP BY 1,2 HAVING count(*)>1)").fetchone()[0]
    ok("message order is unique in each chat", dup == 0, f"{dup} clashes")
    lag = []
    for name, table in (("WAChatSession", "ZWACHATSESSION"), ("WAMessage", "ZWAMESSAGE"),
                        ("WAGroupMember", "ZWAGROUPMEMBER"), ("WAMediaItem", "ZWAMEDIAITEM"),
                        ("WAGroupInfo", "ZWAGROUPINFO")):
        try:
            zmax = con.execute("SELECT Z_MAX FROM Z_PRIMARYKEY WHERE Z_NAME=?", (name,)).fetchone()
            hi = con.execute(f"SELECT coalesce(max(Z_PK),0) FROM {table}").fetchone()[0]
        except sqlite3.OperationalError:
            continue
        if zmax and (zmax[0] or 0) < hi:
            lag.append(name)
    ok("Core Data id counters are ahead of every row", not lag, ", ".join(lag))
    dangling = con.execute("SELECT count(*) FROM ZWACHATSESSION WHERE ZLASTMESSAGE IS NOT NULL AND "
                           "ZLASTMESSAGE NOT IN (SELECT Z_PK FROM ZWAMESSAGE)").fetchone()[0]
    ok("chat list points at real messages", dangling == 0, f"{dangling} dangling")
    con.close()
    if store_copy is None:
        path.unlink(missing_ok=True)
    return results
