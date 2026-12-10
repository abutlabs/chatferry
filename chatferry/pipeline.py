"""End-to-end conversion on copies. The original iPhone backup is never modified."""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path
from typing import Callable

from . import android, chatstorage, iosbackup, verify
from .media import MediaWriter

Log = Callable[[str], None]


def convert(msgstore: Path, src_backup: Path, out_root: Path, whatsapp_root: Path | None = None,
            with_media: bool = False, log: Log = print) -> dict:
    log("Reading the Android database…")
    exp = android.read(msgstore)
    log(f"  {len(exp.chats)} chats, {exp.message_count} messages can be imported")

    src = Path(src_backup)
    udid = src.name
    out_root = Path(out_root)
    dst = out_root / udid
    log("Copying the iPhone backup (hard links, so this is quick and small)…")
    iosbackup.clone(src, dst)
    try:
        b = iosbackup.Backup(dst, writable=True)
        if not b.exists(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite"):
            raise iosbackup.BackupError("WhatsApp's database is not in this backup. Install WhatsApp on the "
                                        "iPhone, sign in with the same number, then back up again.")
        work = Path(tempfile.mkdtemp(prefix="chatferry-"))
        store_path = work / "ChatStorage.sqlite"
        b.extract(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite", store_path)
        for side in ("-wal", "-shm"):
            if b.exists(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite" + side):
                b.extract(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite" + side, Path(str(store_path) + side))
        store = chatstorage.Store(store_path)
        mw = MediaWriter(b, whatsapp_root) if (with_media and whatsapp_root) else None
        stats = Counter()
        for i, chat in enumerate(exp.chats, 1):
            stats.update(store.add_chat(chat, exp.me_jid, mw, exp.aliases))
            if i % 50 == 0 or i == len(exp.chats):
                log(f"  chats {i}/{len(exp.chats)}, messages added so far {stats['messages_added']}")
        store.finish()
        log("Writing the new database into the backup copy…")
        b.replace(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite", store_path)
        empty = work / "empty"
        empty.write_bytes(b"")
        fixed = b.fix_sizes()
        log(f"  {fixed} file sizes iOS had recorded wrongly were corrected")
        sealed = b.seal_databases()
        log(f"  {sealed} WhatsApp databases sealed against stale journals on the phone")
        b.commit()
        log("Verifying the result independently…")
        checks = verify.check(dst, original=src)
        report = {"stats": dict(stats), "skipped": exp.skipped,
                  "media_files": (mw.added_files if mw else 0), "media_missing": (mw.missing if mw else 0),
                  "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks],
                  "backup": str(dst)}
        if not all(o for _, o, _ in checks):
            raise RuntimeError("verification failed: " + "; ".join(n for n, o, _ in checks if not o))
        shutil.rmtree(work, ignore_errors=True)
        return report
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise


def repair(src_backup: Path, out_root: Path, log: Log = print) -> dict:
    """Re-apply chatferry's fixes to a backup of a phone that already has converted chats
    (fill fields WhatsApp filters on, fix recorded sizes, seal journals). Works on a copy."""
    src = Path(src_backup)
    dst = Path(out_root) / src.name
    iosbackup.clone(src, dst)
    try:
        b = iosbackup.Backup(dst, writable=True)
        work = Path(tempfile.mkdtemp(prefix="chatferry-"))
        store_path = work / "ChatStorage.sqlite"
        b.extract(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite", store_path)
        con = sqlite3.connect(store_path)
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("WhatsApp's database in this backup is damaged; repair cannot help")
        changed = chatstorage.normalize(con)
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
        log(f"  filled: {changed}")
        b.replace(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite", store_path)
        log(f"  {b.fix_sizes()} recorded sizes corrected, {b.seal_databases()} databases sealed")
        b.commit()
        checks = verify.check(dst)
        if not all(o for _, o, _ in checks):
            raise RuntimeError("verification failed: " + "; ".join(n for n, o, _ in checks if not o))
        shutil.rmtree(work, ignore_errors=True)
        return {"changed": changed, "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks],
                "backup": str(dst)}
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise


def add_media(src_backup: Path, out_root: Path, msgstore: Path, media_roots: list[Path], log: Log = print) -> dict:
    """Attach the Android photos, videos, voice notes, GIFs, stickers and documents to chats that
    were already converted (their media show as placeholders). Works on a copy of the backup."""
    from . import android, media_pass
    src = Path(src_backup)
    dst = Path(out_root) / src.name
    iosbackup.clone(src, dst)
    try:
        exp = android.read(msgstore)
        b = iosbackup.Backup(dst, writable=True)
        work = Path(tempfile.mkdtemp(prefix="chatferry-"))
        store_path = work / "ChatStorage.sqlite"
        b.extract(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite", store_path)
        con = sqlite3.connect(store_path)
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("WhatsApp's database in this backup is damaged")
        stats = media_pass.upgrade(con, b, exp, [Path(r) for r in media_roots], log)
        chatstorage.normalize(con)
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
        log(f"  {dict(stats)}")
        b.replace(iosbackup.WHATSAPP_DOMAIN, "ChatStorage.sqlite", store_path)
        log(f"  {b.fix_sizes()} recorded sizes corrected, {b.seal_databases()} databases sealed")
        b.commit()
        checks = verify.check(dst)
        if not all(o for _, o, _ in checks):
            raise RuntimeError("verification failed: " + "; ".join(n for n, o, _ in checks if not o))
        shutil.rmtree(work, ignore_errors=True)
        return {"stats": dict(stats), "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks],
                "backup": str(dst)}
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise


def _db_health(content: Path, wal: Path | None, work: Path) -> tuple[str, Path | None]:
    """('ok'|'broken'|'unknown', merged copy). Custom FTS tokenizers we can't load count as unknown."""
    for f in work.iterdir():
        f.unlink()
    tmp = work / "db"
    shutil.copyfile(content, tmp)
    if wal is not None and wal.exists() and wal.stat().st_size > 0:
        shutil.copyfile(wal, work / "db-wal")
    try:
        con = sqlite3.connect(tmp)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        r = con.execute("PRAGMA quick_check").fetchone()[0]
        con.close()
        return ("ok" if r == "ok" else "broken"), tmp
    except sqlite3.DatabaseError as e:
        msg = str(e)
        if "tokenizer" in msg or "no such module" in msg or "collation" in msg:
            return "unknown", tmp
        return "broken", tmp


def heal(src_backup: Path, reference_backup: Path, out_root: Path, log: Log = print) -> dict:
    """Repair app databases that earlier restores damaged: each broken SQLite database in an app
    domain is replaced by the healthy copy from an older backup of the same phone, then every
    app database is sealed. Works on a copy. Data written to those databases after the reference
    backup was taken is lost; everything else (WhatsApp included) is kept."""
    src = Path(src_backup)
    dst = Path(out_root) / src.name
    iosbackup.clone(src, dst)
    work = Path(tempfile.mkdtemp(prefix="chatferry-heal-"))
    try:
        b = iosbackup.Backup(dst, writable=True)
        ref = iosbackup.Backup(Path(reference_backup))
        empty = work.parent / (work.name + ".empty")
        empty.write_bytes(b"")
        healed, broken = [], []
        rows = b.db.execute("SELECT domain, relativePath FROM Files WHERE flags=1 AND domain LIKE 'AppDomain%' "
                            "AND relativePath NOT LIKE '%-wal' AND relativePath NOT LIKE '%-shm'").fetchall()
        for domain, rel in rows:
            c = b.content_path(domain, rel)
            if not c.exists() or c.stat().st_size < 100:
                continue
            with open(c, "rb") as fh:
                if fh.read(16) != b"SQLite format 3\x00":
                    continue
            wal = b.content_path(domain, rel + "-wal") if b.exists(domain, rel + "-wal") else None
            state, _ = _db_health(c, wal, work)
            if state != "broken":
                continue
            name = f"{domain.split('-', 1)[-1]}/{rel}"
            if ref.exists(domain, rel):
                rwal = ref.content_path(domain, rel + "-wal") if ref.exists(domain, rel + "-wal") else None
                rstate, merged = _db_health(ref.content_path(domain, rel), rwal, work)
                if rstate == "ok":
                    b.replace(domain, rel, merged)
                    if b.exists(domain, rel + "-wal"):
                        b.replace(domain, rel + "-wal", empty)
                    healed.append(name)
                    continue
            broken.append(name)
        empty.unlink()
        log(f"  healed {len(healed)} databases from the older backup; {len(broken)} broken with no healthy copy")
        log(f"  {b.seal_databases()} app databases sealed")
        b.commit()
        checks = verify.check(dst)
        if not all(o for _, o, _ in checks):
            raise RuntimeError("verification failed: " + "; ".join(n for n, o, _ in checks if not o))
        return {"healed": healed, "still_broken": broken, "backup": str(dst),
                "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks]}
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
