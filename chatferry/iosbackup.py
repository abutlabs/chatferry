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

    def add(self, domain, rel, src: Path, xattrs: dict | None = None):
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
        if xattrs:
            objs.append(plistlib.dumps(xattrs, fmt=plistlib.FMT_BINARY))
            top["ExtendedAttributes"] = plistlib.UID(len(objs) - 1)
        self._write_content(domain, rel, src)
        self.db.execute("INSERT INTO Files(fileID, domain, relativePath, flags, file) VALUES(?,?,?,?,?)",
                        (file_id(domain, rel), domain, rel, 1, self._dump(arc)))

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
