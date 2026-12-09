"""Copy Android media files into the iPhone backup and describe them for ZWAMEDIAITEM.

Experimental: earlier projects got text working reliably; media rows are written the way
WhatsApp iOS writes them as far as is publicly known, but treat this as a second pass.
"""
from __future__ import annotations

import base64
import hashlib
import mimetypes
from pathlib import Path

from . import model as M
from .chatstorage import media_rel_path
from .iosbackup import WHATSAPP_DOMAIN, Backup

EXT = {M.IMAGE: "jpg", M.VIDEO: "mp4", M.VOICE: "opus", M.AUDIO: "m4a", M.GIF: "mp4", M.STICKER: "webp"}


class MediaWriter:
    def __init__(self, backup: Backup, whatsapp_root: Path):
        self.backup = backup
        self.root = Path(whatsapp_root)
        self.added_files = 0
        self.added_bytes = 0
        self.missing = 0
        self._seen: dict[tuple[str, str], str] = {}    # (chat, source path) -> ios path

    def __call__(self, chat: M.Chat, m: M.Message):
        md = m.media
        if md is None:
            return None
        if m.kind == M.LOCATION:
            if md.latitude is None:
                return None
            return {"ZLATITUDE": md.latitude, "ZLONGITUDE": md.longitude}
        if m.kind == M.CONTACT:
            if not md.vcard:
                return None
            return {"ZVCARDSTRING": md.vcard}
        if not md.rel_path or md.rel_path.startswith("/"):
            self.missing += 1
            return None
        src = self.root / md.rel_path
        if not src.is_file():
            self.missing += 1
            return None
        key = (chat.jid, md.rel_path)
        ios_path = self._seen.get(key)
        if ios_path is None:
            ext = src.suffix.lstrip(".").lower() or EXT.get(m.kind, "bin")
            ios_path = media_rel_path(chat.jid, ext)
            self.backup.add(WHATSAPP_DOMAIN, "Message/" + ios_path, src)
            self._seen[key] = ios_path
            self.added_files += 1
            self.added_bytes += src.stat().st_size
        data = src.read_bytes()
        mime = md.mime or mimetypes.guess_type(src.name)[0]
        values = {
            "ZMEDIALOCALPATH": ios_path,
            "ZFILESIZE": len(data),
            "ZVCARDSTRING": mime,
            "ZVCARDNAME": base64.b64encode(hashlib.sha256(data).digest()).decode(),
            "ZMEDIAORIGIN": 0,
            "ZMOVIEDURATION": md.duration or 0,
            "ZTITLE": md.name if m.kind == M.DOCUMENT else (m.text or None),
        }
        if md.width and md.height:
            values["ZASPECTRATIO"] = md.width / md.height
        return values
