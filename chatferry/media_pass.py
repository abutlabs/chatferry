"""Turn imported placeholder messages into real photos, videos, voice notes, GIFs, stickers and
documents. Runs on the WhatsApp database of a phone that already has the converted text.

Row shapes copied from what WhatsApp for iOS (Dec 2026) writes for a photo, video and voice note
sent to yourself (voice notes: no thumbnail, no section id, ZMEDIAORIGIN 1, flag 0x40 cleared):
* file at  Message/Media/<chat jid>/<a>/<b>/<uuid>.<ext>  plus a small JPEG  <uuid>.thumb
* ZWAMEDIAITEM: ZMEDIALOCALPATH, ZXMPPTHUMBPATH, ZFILESIZE, ZVCARDSTRING = MIME type,
  ZVCARDNAME = base64(sha256(file)), ZLATITUDE/ZLONGITUDE = width/height for visual media,
  ZMOVIEDURATION = seconds
* ZWAMESSAGE: ZMESSAGETYPE per kind, ZTEXT NULL (the caption lives in ZWAMEDIAITEM.ZTITLE),
  ZMEDIASECTIONID = "YYYY-MM" of the message date (used by the media gallery)
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import shutil
import subprocess
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import model as M
from .chatstorage import APPLE_EPOCH, IOS_TYPE
from .iosbackup import WHATSAPP_DOMAIN, Backup

FILE_KINDS = {M.IMAGE, M.VIDEO, M.VOICE, M.AUDIO, M.GIF, M.STICKER, M.DOCUMENT}
DEFAULT_MIME = {M.IMAGE: "image/jpeg", M.VIDEO: "video/mp4", M.VOICE: "audio/ogg; codecs=opus",
                M.AUDIO: "audio/mpeg", M.GIF: "video/mp4", M.STICKER: "image/webp"}


def _probe(path: Path) -> dict:
    """Width, height and duration via ffprobe when available."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height:format=duration",
                            "-of", "json", str(path)], capture_output=True, text=True, timeout=30)
        j = json.loads(r.stdout or "{}")
        w = next((s.get("width") for s in j.get("streams", []) if s.get("width")), None)
        h = next((s.get("height") for s in j.get("streams", []) if s.get("height")), None)
        d = float(j.get("format", {}).get("duration") or 0)
        return {"w": w, "h": h, "dur": int(round(d))}
    except Exception:
        return {}


def _thumb(src: Path, kind: str, dst: Path) -> bool:
    """Small JPEG thumbnail, like the .thumb files WhatsApp writes."""
    try:
        if kind in (M.VIDEO, M.GIF):
            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", "0", "-i", str(src), "-frames:v", "1",
                   "-vf", "scale='min(200,iw)':-2", "-q:v", "6", str(dst)]
        else:
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-frames:v", "1",
                   "-vf", "scale='min(200,iw)':-2", "-q:v", "6", str(dst)]
        subprocess.run(cmd, capture_output=True, timeout=60)
        return dst.exists() and dst.stat().st_size > 0
    except Exception:
        return False


def find_file(roots: list[Path], rel: str | None) -> Path | None:
    if not rel or rel.startswith("/"):
        return None
    for r in roots:
        for cand in (r / rel, r / "WhatsApp" / rel):
            if cand.is_file():
                return cand
    return None


def upgrade(con, backup: Backup, exp: M.Export, roots: list[Path], log=print, kinds=FILE_KINDS) -> Counter:
    stats = Counter()
    have = {r[1] for r in con.execute("PRAGMA table_info(ZWAMEDIAITEM)")}
    ent = {r[1]: (r[0], r[2]) for r in con.execute("SELECT Z_ENT, Z_NAME, Z_MAX FROM Z_PRIMARYKEY")}
    media_ent, media_max = ent["WAMediaItem"]
    media_max = max(media_max or 0, con.execute("SELECT coalesce(max(Z_PK),0) FROM ZWAMEDIAITEM").fetchone()[0])
    tmp = Path(tempfile.mkdtemp(prefix="chatferry-thumb-"))
    seen: dict[tuple[str, str], tuple[str, str | None]] = {}
    for chat in exp.chats:
        jids = [chat.jid] + ([exp.aliases[chat.jid]] if chat.jid in exp.aliases else [])
        row = None
        for j in jids:
            row = con.execute("SELECT Z_PK, ZCONTACTJID FROM ZWACHATSESSION WHERE ZCONTACTJID=?", (j,)).fetchone()
            if row:
                break
        if not row:
            continue
        spk, chat_jid = row
        targets = {m.key_id: m for m in chat.messages if m.kind in kinds}
        if not targets:
            continue
        for pk, stanza, mtype, media_item in con.execute(
                "SELECT Z_PK, ZSTANZAID, ZMESSAGETYPE, ZMEDIAITEM FROM ZWAMESSAGE WHERE ZCHATSESSION=?",
                (spk,)).fetchall():
            m = targets.get(stanza)
            if m is None:
                continue
            if mtype != 0 or media_item:
                stats["already media"] += 1
                continue
            src = find_file(roots, m.media.rel_path if m.media else None)
            if src is None:
                stats[f"{m.kind}: file missing, kept placeholder"] += 1
                continue
            key = (chat_jid, str(src))
            if key in seen:
                rel, thumb_rel = seen[key]
            else:
                u = str(uuid.uuid4())
                ext = src.suffix.lstrip(".").lower() or "bin"
                base = f"Media/{chat_jid}/{u[0]}/{u[1]}/{u}"
                rel = f"{base}.{ext}"
                backup.add(WHATSAPP_DOMAIN, "Message/" + rel, src, protection_class=3)
                thumb_rel = None
                if m.kind in (M.IMAGE, M.VIDEO, M.GIF):
                    t = tmp / f"{u}.jpg"
                    if _thumb(src, m.kind, t):
                        thumb_rel = f"{base}.thumb"
                        backup.add(WHATSAPP_DOMAIN, "Message/" + thumb_rel, t, protection_class=3)
                        t.unlink()
                seen[key] = (rel, thumb_rel)
                stats["files added"] += 1
                stats["bytes added"] += src.stat().st_size
            data_hash = hashlib.sha256(src.read_bytes()).digest()
            info = _probe(src) if m.kind in (M.IMAGE, M.VIDEO, M.GIF, M.STICKER, M.VOICE, M.AUDIO) else {}
            mime = (m.media.mime if m.media and m.media.mime else None) or DEFAULT_MIME.get(m.kind) \
                or mimetypes.guess_type(src.name)[0]
            media_max += 1
            vals = {
                "Z_PK": media_max, "Z_ENT": media_ent, "Z_OPT": 1, "ZMESSAGE": pk,
                "ZMEDIALOCALPATH": rel, "ZXMPPTHUMBPATH": thumb_rel, "ZFILESIZE": src.stat().st_size,
                "ZVCARDSTRING": mime, "ZVCARDNAME": base64.b64encode(data_hash).decode(),
                "ZMEDIAORIGIN": 1 if m.kind == M.VOICE else 0, "ZMOVIEDURATION": info.get("dur") or (m.media.duration if m.media else 0) or 0,
                "ZLATITUDE": 0.0 if m.kind in (M.VOICE, M.AUDIO, M.DOCUMENT) else float(info.get("w") or (m.media.width if m.media else 0) or 0),
                "ZLONGITUDE": 0.0 if m.kind in (M.VOICE, M.AUDIO, M.DOCUMENT) else float(info.get("h") or (m.media.height if m.media else 0) or 0),
                "ZHACCURACY": 0.0, "ZASPECTRATIO": 0.0,
                "ZTITLE": (m.media.name if m.kind == M.DOCUMENT and m.media else None) or (m.text or None),
            }
            vals = {k: v for k, v in vals.items() if k in have}
            con.execute(f"INSERT INTO ZWAMEDIAITEM ({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})",
                        list(vals.values()))
            when = con.execute("SELECT ZMESSAGEDATE FROM ZWAMESSAGE WHERE Z_PK=?", (pk,)).fetchone()[0]
            # Voice notes stay out of the media gallery: no section id, and WhatsApp clears flag 0x40.
            if m.kind == M.VOICE:
                con.execute("UPDATE ZWAMESSAGE SET ZMESSAGETYPE=?, ZTEXT=NULL, ZMEDIAITEM=?, ZMEDIASECTIONID=NULL, "
                            "ZFLAGS=ZFLAGS & ~64, Z_OPT=Z_OPT+1 WHERE Z_PK=?", (IOS_TYPE[m.kind], media_max, pk))
            else:
                section = datetime.fromtimestamp(when + APPLE_EPOCH, timezone.utc).strftime("%Y-%m")
                con.execute("UPDATE ZWAMESSAGE SET ZMESSAGETYPE=?, ZTEXT=NULL, ZMEDIAITEM=?, ZMEDIASECTIONID=?, "
                            "Z_OPT=Z_OPT+1 WHERE Z_PK=?", (IOS_TYPE[m.kind], media_max, section, pk))
            stats[f"{m.kind} attached"] += 1
            if sum(v for k, v in stats.items() if k.endswith("attached")) % 2000 == 0:
                log(f"  {dict((k, v) for k, v in stats.items() if k.endswith('attached'))}")
    con.execute("UPDATE Z_PRIMARYKEY SET Z_MAX=? WHERE Z_NAME='WAMediaItem' AND coalesce(Z_MAX,0)<?",
                (media_max, media_max))
    shutil.rmtree(tmp, ignore_errors=True)
    return stats
