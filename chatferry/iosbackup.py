"""Read and modify an *unencrypted* iPhone backup (Finder / iTunes / idevicebackup2 format).

Layout: <backup>/Manifest.db (SQLite, table Files) indexes every file;
content lives at <backup>/<fileID[:2]>/<fileID>, fileID = sha1(domain + "-" + relativePath).
The ``file`` column holds an NSKeyedArchiver plist of an ``MBFile`` object whose ``Size``
must match the content, or the restore fails.

All modifications are made on a working copy; ``clone()`` makes that copy with hard links
where possible so an untouched multi-GB backup is not duplicated on disk. Any file we
change is written to a new inode first, so the original backup is never altered.
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import shutil
import sqlite3
import time
from pathlib import Path

WHATSAPP_DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"


class BackupError(Exception):
    pass


def file_id(domain: str, rel: str) -> str:
    return hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()


def find_backups(root: Path) -> list[Path]:
    root = Path(root)
    if (root / "Manifest.db").exists():
        return [root]
    return sorted((p for p in root.iterdir() if (p / "Manifest.db").exists()),
                  key=lambda p: (p / "Manifest.db").stat().st_mtime, reverse=True) if root.exists() else []


def clone(src: Path, dst: Path) -> Path:
    """Copy a backup folder; data files are hard-linked (never modified in place)."""
    src, dst = Path(src), Path(dst)
    if dst.exists():
        raise BackupError(f"{dst} already exists")
    for dirpath, dirnames, filenames in os.walk(src):
        rel = Path(dirpath).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for f in filenames:
            s, d = Path(dirpath) / f, dst / rel / f
            if f in ("Manifest.db", "Manifest.plist", "Info.plist", "Status.plist") or f.startswith("Manifest.db-"):
                shutil.copy2(s, d)
            else:
                try:
                    os.link(s, d)
                except OSError:
                    shutil.copy2(s, d)
    return dst


class Backup:
    def __init__(self, path: Path, writable: bool = False):
        self.path = Path(path)
        mp = self.path / "Manifest.plist"
        if not mp.exists() or not (self.path / "Manifest.db").exists():
            raise BackupError(f"{self.path} is not an iPhone backup folder")
        self.manifest = plistlib.loads(mp.read_bytes())
        if self.manifest.get("IsEncrypted"):
            raise BackupError("this backup is encrypted; turn off 'Encrypt local backup' and back up again")
        uri = f"file:{(self.path / 'Manifest.db').resolve()}" + ("" if writable else "?mode=ro")
        self.db = sqlite3.connect(uri, uri=True)
        self.writable = writable

    # ---------- reading ----------
    def info(self) -> dict:
        lockdown = self.manifest.get("Lockdown", {})
        n = self.db.execute("SELECT count(*) FROM Files").fetchone()[0]
        return {"device": lockdown.get("DeviceName"), "ios": lockdown.get("ProductVersion"),
                "udid": lockdown.get("UniqueDeviceID"), "files": n,
                "whatsapp_installed": self.exists(WHATSAPP_DOMAIN, "ChatStorage.sqlite")}

    def exists(self, domain, rel) -> bool:
        return self.db.execute("SELECT 1 FROM Files WHERE domain=? AND relativePath=?",
                               (domain, rel)).fetchone() is not None

    def content_path(self, domain, rel) -> Path:
        fid = file_id(domain, rel)
        return self.path / fid[:2] / fid

    def record(self, domain, rel):
        row = self.db.execute("SELECT fileID, flags, file FROM Files WHERE domain=? AND relativePath=?",
                              (domain, rel)).fetchone()
        if row is None:
            raise BackupError(f"not in backup: {domain}/{rel}")
        return row

    def list(self, domain, prefix="") -> list[tuple[str, int]]:
        return [(r[0], r[1]) for r in self.db.execute(
            "SELECT relativePath, flags FROM Files WHERE domain=? AND relativePath LIKE ? ESCAPE '\\'",
            (domain, prefix.replace("%", "\\%").replace("_", "\\_") + "%"))]

    def extract(self, domain, rel, dst: Path) -> Path:
        shutil.copyfile(self.content_path(domain, rel), dst)
        return dst

    # ---------- MBFile plist ----------
    @staticmethod
    def _load(blob):
        arc = plistlib.loads(blob)
        objs = arc["$objects"]
        top = objs[arc["$top"]["root"].data]
        return arc, objs, top

    @staticmethod
    def _dump(arc) -> bytes:
        return plistlib.dumps(arc, fmt=plistlib.FMT_BINARY)

    # ---------- writing ----------
    def _require_writable(self):
        if not self.writable:
            raise BackupError("backup opened read-only")

    def _write_content(self, domain, rel, src: Path):
        dst = self.content_path(domain, rel)
        dst.parent.mkdir(exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        shutil.copyfile(src, tmp)          # new inode: hard-linked original stays intact
        os.replace(tmp, dst)

    def replace(self, domain, rel, src: Path):
        """Replace an existing file's content and fix its Size in the manifest."""
        self._require_writable()
        fid, flags, blob = self.record(domain, rel)
        arc, objs, top = self._load(blob)
        size = Path(src).stat().st_size
        top["Size"] = size
        top["LastModified"] = int(time.time())
        self._write_content(domain, rel, src)
        self.db.execute("UPDATE Files SET file=? WHERE fileID=?", (self._dump(arc), fid))

    def _next_inode(self) -> int:
        if not hasattr(self, "_inode"):
            m = 0
            for (blob,) in self.db.execute("SELECT file FROM Files"):
                try:
                    _, _, top = self._load(blob)
                    m = max(m, int(top.get("InodeNumber", 0)))
                except Exception:
                    pass
            self._inode = m + 1000
        self._inode += 1
        return self._inode

    def _template(self, domain, flags):
        row = self.db.execute("SELECT file FROM Files WHERE domain=? AND flags=? LIMIT 1",
                              (domain, flags)).fetchone()
        if row is None:
            raise BackupError(f"no template record with flags={flags} in {domain}")
        return row[0]

    def ensure_dir(self, domain, rel):
        self._require_writable()
        parts = rel.split("/")
        for i in range(1, len(parts) + 1):
            d = "/".join(parts[:i])
            if self.exists(domain, d):
                continue
            arc, objs, top = self._load(self._template(domain, 2))
            objs[top["RelativePath"].data] = d
            top["InodeNumber"] = self._next_inode()
            top["Size"] = 0
            now = int(time.time())
            top["Birth"] = top["LastModified"] = top["LastStatusChange"] = now
            self.db.execute("INSERT INTO Files(fileID, domain, relativePath, flags, file) VALUES(?,?,?,?,?)",
                            (file_id(domain, d), domain, d, 2, self._dump(arc)))

    def add(self, domain, rel, src: Path, xattrs: dict | None = None, protection_class: int | None = None):
        """Add a new regular file, cloning the metadata shape of an existing file in the domain."""
        self._require_writable()
        if self.exists(domain, rel):
            return self.replace(domain, rel, src)
        if "/" in rel:
            self.ensure_dir(domain, rel.rsplit("/", 1)[0])
        arc, objs, top = self._load(self._template(domain, 1))
        objs[top["RelativePath"].data] = rel
        top["InodeNumber"] = self._next_inode()
        top["Size"] = Path(src).stat().st_size
        now = int(time.time())
        top["Birth"] = top["LastModified"] = top["LastStatusChange"] = now
        # Extended attributes and digests from the template belong to another file.
        for k in ("ExtendedAttributes", "Digest", "EncryptionKey"):
            top.pop(k, None)
        if protection_class is not None:
            top["ProtectionClass"] = protection_class
            top["Mode"] = 0o100644
        if xattrs:
            objs.append(plistlib.dumps(xattrs, fmt=plistlib.FMT_BINARY))
            top["ExtendedAttributes"] = plistlib.UID(len(objs) - 1)
        self._write_content(domain, rel, src)
        self.db.execute("INSERT INTO Files(fileID, domain, relativePath, flags, file) VALUES(?,?,?,?,?)",
                        (file_id(domain, rel), domain, rel, 1, self._dump(arc)))

    def seal_databases(self, domain_like: str = "AppDomain%") -> int:
        """Make every SQLite database in matching domains restore cleanly.

        A restore lays files down but leaves files the backup doesn't mention. If the phone still
        has a ``-wal`` journal from before, SQLite replays it over the restored database on first
        open and corrupts it. This hit WhatsApp first, then Notes, Reminders and others, so it
        covers every app domain by default. A database's own ``-wal`` in the backup is first merged
        into it (nothing is lost), then empty ``-wal``/``-shm`` files are shipped so they overwrite
        whatever the phone has. Sizes are corrected to the content actually in the backup."""
        import sqlite3, shutil, tempfile
        self._require_writable()
        empty = self.path / ".chatferry-empty"
        empty.write_bytes(b"")
        work = Path(tempfile.mkdtemp(prefix="chatferry-seal-"))
        n = 0
        rows = self.db.execute("SELECT domain, relativePath FROM Files WHERE flags=1 AND domain LIKE ? "
                               "AND relativePath NOT LIKE '%-wal' AND relativePath NOT LIKE '%-shm' "
                               "AND relativePath NOT LIKE '%-journal'", (domain_like,)).fetchall()
        for domain, rel in rows:
            content = self.content_path(domain, rel)
            if not content.exists() or content.stat().st_size < 100:
                continue
            with open(content, "rb") as fh:
                if fh.read(16) != b"SQLite format 3\x00":
                    continue
            wal = self.content_path(domain, rel + "-wal") if self.exists(domain, rel + "-wal") else None
            if wal is not None and wal.exists() and wal.stat().st_size > 0:
                tmp = work / "db"
                shutil.copyfile(content, tmp)
                shutil.copyfile(wal, work / "db-wal")
                try:
                    con = sqlite3.connect(tmp)
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    con.close()
                    self.replace(domain, rel, tmp)
                except sqlite3.DatabaseError:
                    pass  # leave a database we can't open as it is
                for f in work.iterdir():
                    f.unlink()
            for side in ("-wal", "-shm"):
                if self.exists(domain, rel + side):
                    self.replace(domain, rel + side, empty)
                else:
                    self.add(domain, rel + side, empty)
            n += 1
        empty.unlink()
        shutil.rmtree(work, ignore_errors=True)
        self.fix_sizes()
        return n

    def fix_sizes(self) -> int:
        """Set every file's recorded Size to its real content size.

        iOS sometimes records a live database's size before it has finished writing it. On
        restore the phone trusts the recorded size, so the file arrives truncated and the app
        finds a corrupt database. Correcting the record fixes that for every app, not just ours."""
        self._require_writable()
        n = 0
        for fid, domain, rel, blob in self.db.execute(
                "SELECT fileID, domain, relativePath, file FROM Files WHERE flags=1").fetchall():
            p = self.path / fid[:2] / fid
            if not p.exists():
                continue
            arc, objs, top = self._load(blob)
            if top.get("Size") != p.stat().st_size:
                top["Size"] = p.stat().st_size
                self.db.execute("UPDATE Files SET file=? WHERE fileID=?", (self._dump(arc), fid))
                n += 1
        return n

    def transplant_from(self, donor: "Backup", domain_like: str = "%whatsapp%") -> int:
        """Replace every file of the matching domains with the donor backup's version.

        Lets you convert once, then drop just WhatsApp's data into a backup taken minutes before
        restoring, so nothing else on the phone goes back in time."""
        self._require_writable()
        self.db.execute("DELETE FROM Files WHERE domain LIKE ?", (domain_like,))
        n = 0
        for fid, domain, rel, flags, blob in donor.db.execute(
                "SELECT fileID, domain, relativePath, flags, file FROM Files WHERE domain LIKE ?", (domain_like,)):
            self.db.execute("INSERT INTO Files(fileID, domain, relativePath, flags, file) VALUES(?,?,?,?,?)",
                            (fid, domain, rel, flags, blob))
            if flags == 1:
                src = donor.content_path(domain, rel)
                if src.exists():
                    self._write_content(domain, rel, src)
            n += 1
        return n

    def commit(self):
        self._require_writable()
        self.db.commit()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.close()
        for side in ("Manifest.db-wal", "Manifest.db-shm"):
            p = self.path / side
            if p.exists() and p.stat().st_size == 0:
                p.unlink()

    def close(self):
        self.db.close()
