"""Independent checks on a converted backup. Reads only."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .iosbackup import WHATSAPP_DOMAIN, Backup


def _sizes(b: Backup) -> dict[str, tuple]:
    out = {}
    for rel, flags in b.list(WHATSAPP_DOMAIN):
        if flags != 1:
            continue
        _, _, blob = b.record(WHATSAPP_DOMAIN, rel)
        _, _, top = Backup._load(blob)
        p = b.content_path(WHATSAPP_DOMAIN, rel)
        out[rel] = (top.get("Size"), p.stat().st_size if p.exists() else None)
    return out


def check(backup_dir: Path, store_copy: Path | None = None,
          original: Path | None = None) -> list[tuple[str, bool, str]]:
    """If `original` is given, size mismatches that already exist there (iOS records the size of
    some live databases before it finishes writing them) are not counted as our errors."""
    results = []

    def ok(name, cond, detail=""):
        results.append((name, bool(cond), detail))

    b = Backup(backup_dir)
    integrity = b.db.execute("PRAGMA integrity_check").fetchone()[0]
    ok("Manifest.db integrity", integrity == "ok", integrity)
    before = {}
    if original is not None:
        ob = Backup(original)
        before = _sizes(ob)
        ob.close()
    now = _sizes(b)
    bad = [rel for rel, (rec, disk) in now.items() if rec != disk]
    del before  # sizes are corrected by seal_databases, so every file must match now
    ok("WhatsApp files match their recorded sizes", not bad, f"{len(now) - len(bad)}/{len(now)}")
    wrong = 0
    for fid, blob in b.db.execute("SELECT fileID, file FROM Files WHERE flags=1"):
        p = b.path / fid[:2] / fid
        if p.exists() and Backup._load(blob)[2].get("Size") != p.stat().st_size:
            wrong += 1
    ok("every file in the backup matches its recorded size (else the phone truncates it)", wrong == 0,
       f"{wrong} wrong")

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
    unsealed = []
    for rel in now:
        if rel.endswith((".sqlite", ".db")):
            for side in ("-wal", "-shm"):
                if now.get(rel + side) != (0, 0):
                    unsealed.append(rel + side)
    ok("every WhatsApp database ships empty journal files", not unsealed, ", ".join(unsealed[:3]))
    ok("Core Data id counters are ahead of every row", not lag, ", ".join(lag))
    from .chatstorage import ZERO_MSG_COLS
    have = {r[1] for r in con.execute("PRAGMA table_info(ZWAMESSAGE)")}
    nulls = {c: con.execute(f"SELECT count(*) FROM ZWAMESSAGE WHERE {c} IS NULL").fetchone()[0]
             for c in ZERO_MSG_COLS if c in have and c != "ZSTARRED"}  # WhatsApp itself leaves ZSTARRED empty
    nulls = {c: n for c, n in nulls.items() if n}
    ok("no message has a field WhatsApp filters on left empty", not nulls, ", ".join(nulls))
    low = con.execute("SELECT count(*) FROM ZWACHATSESSION s WHERE ZMESSAGECOUNTER <= "
                      "(SELECT max(ZSORT) FROM ZWAMESSAGE m WHERE m.ZCHATSESSION = s.Z_PK)").fetchone()[0]
    ok("each chat's message counter is past its last message", low == 0, f"{low} too low")
    dangling = con.execute("SELECT count(*) FROM ZWACHATSESSION WHERE ZLASTMESSAGE IS NOT NULL AND "
                           "ZLASTMESSAGE NOT IN (SELECT Z_PK FROM ZWAMESSAGE)").fetchone()[0]
    ok("chat list points at real messages", dangling == 0, f"{dangling} dangling")
    con.close()
    if store_copy is None:
        path.unlink(missing_ok=True)
    return results
