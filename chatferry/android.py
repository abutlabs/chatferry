"""Read a decrypted Android ``msgstore.db`` (2021+ schema) into the neutral model.

Only reads. Opens the file read-only. Never logs message text.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from pathlib import Path

from . import model as M

# Android message_type -> neutral kind. Anything not listed is skipped and counted.
KIND = {
    0: M.TEXT, 1: M.IMAGE, 3: M.VIDEO, 2: M.AUDIO, 9: M.DOCUMENT, 13: M.GIF,
    20: M.STICKER, 4: M.CONTACT, 14: M.CONTACT, 5: M.LOCATION, 16: M.LOCATION,
    42: M.IMAGE, 43: M.VIDEO,              # view-once, media normally gone
    81: M.VIDEO,                           # video note ("round video")
}
# Types that carry readable text in text_data even though they are not plain text.
TEXTLIKE = {24, 25, 27, 28, 45, 46, 49, 57, 62, 112}
SKIP_REASON = {
    7: "system notice", 10: "call", 11: "call", 90: "unsupported placeholder",
    99: "album container", 15: "deleted message", 64: "deleted message (admin)",
    66: "poll", 109: "poll", 92: "event", 116: "unsupported (116)", 118: "unsupported (118)",
}


def _connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _columns(con, table) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


class JidResolver:
    """Maps jid row ids to strings, turning hidden-number (@lid) ids into phone ids where known."""

    def __init__(self, con):
        self.raw = {r["_id"]: (r["user"], r["server"], r["raw_string"]) for r in con.execute(
            "SELECT _id, user, server, raw_string FROM jid")}
        self.lid_to_phone = {}
        if "jid_map" in {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            for r in con.execute("SELECT lid_row_id, jid_row_id FROM jid_map"):
                self.lid_to_phone[r[0]] = r[1]

    def string(self, row_id) -> str | None:
        if row_id is None:
            return None
        row_id = self.lid_to_phone.get(row_id, row_id)
        t = self.raw.get(row_id)
        if t is None:
            return None
        user, server, raw = t
        if raw:
            # Drop any device suffix (":12") from the user part.
            if "@" in raw:
                u, s = raw.split("@", 1)
                return f"{u.split(':', 1)[0]}@{s}"
            return raw
        if user and server:
            return f"{user}@{server}"
        return None

    def _plain(self, row_id):
        t = self.raw.get(row_id)
        if not t:
            return None
        user, server, raw = t
        raw = raw or (f"{user}@{server}" if user and server else None)
        if raw and "@" in raw:
            u, s = raw.split("@", 1)
            return f"{u.split(':', 1)[0]}@{s}"
        return raw

    def aliases(self) -> dict[str, str]:
        out = {}
        for lid, phone in self.lid_to_phone.items():
            a, b = self._plain(lid), self._plain(phone)
            if a and b and a.endswith("@lid") and b.endswith("@s.whatsapp.net"):
                out[a] = b
                out[b] = a
        return out

    def server(self, row_id) -> str | None:
        t = self.raw.get(self.lid_to_phone.get(row_id, row_id))
        return t[1] if t else None


def read(path: Path) -> M.Export:
    con = _connect(path)
    jids = JidResolver(con)
    skipped: Counter = Counter()

    me = None
    for r in con.execute("SELECT raw_string FROM jid WHERE server='s.whatsapp.net' AND _id IN "
                         "(SELECT account_jid_row_id FROM chat WHERE account_jid_row_id IS NOT NULL) LIMIT 1"):
        me = r[0]

    chats: dict[int, M.Chat] = {}
    by_jid: dict[str, M.Chat] = {}
    for r in con.execute("SELECT _id, jid_row_id, subject, archived, created_timestamp, hidden FROM chat"):
        server = jids.server(r["jid_row_id"])
        if server not in ("s.whatsapp.net", "g.us", "lid"):
            # status, broadcast lists, newsletters (channels), bots, temp ids
            skipped[f"chat on {server}"] += 1
            continue
        jid = jids.string(r["jid_row_id"])
        if jid is None:
            skipped["chat with unknown jid"] += 1
            continue
        if jid in by_jid:
            # A @lid chat and a phone chat for the same person: merge into one.
            chats[r["_id"]] = by_jid[jid]
            continue
        c = M.Chat(jid=jid, is_group=server == "g.us", subject=r["subject"],
                   archived=bool(r["archived"]), created_ms=r["created_timestamp"] or None)
        chats[r["_id"]] = by_jid[jid] = c

    if "group_participant_user" in {x[0] for x in con.execute("SELECT name FROM sqlite_master")}:
        for r in con.execute("SELECT group_jid_row_id, user_jid_row_id, rank FROM group_participant_user"):
            g = by_jid.get(jids.string(r[0]) or "")
            u = jids.string(r[1])
            if g is None or u is None or jids.server(r[1]) in ("lid_me", "status_me") or u == me:
                continue
            g.participants.append((u, bool(r[2])))

    mcols = _columns(con, "message_media")
    media_cols = [c for c in ("file_path", "mime_type", "file_size", "media_duration", "width", "height",
                              "media_name", "media_caption") if c in mcols]
    media = {}
    for r in con.execute(f"SELECT message_row_id, {', '.join(media_cols)} FROM message_media"):
        media[r[0]] = dict(zip(media_cols, r[1:]))
    loc = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT message_row_id, latitude, longitude FROM message_location")}
    vcards = {r[0]: r[1] for r in con.execute("SELECT message_row_id, vcard FROM message_vcard")}
    quoted = {r[0]: r[1] for r in con.execute("SELECT message_row_id, key_id FROM message_quoted")}

    q = ("SELECT _id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, "
         "text_data, starred FROM message ORDER BY chat_row_id, sort_id, timestamp")
    for r in con.execute(q):
        chat = chats.get(r["chat_row_id"])
        if chat is None:
            skipped["message in skipped chat"] += 1
            continue
        t = r["message_type"]
        kind = KIND.get(t)
        if kind is None and t in TEXTLIKE and r["text_data"]:
            kind = M.TEXT
        if kind is None:
            skipped[SKIP_REASON.get(t, f"type {t}")] += 1
            continue
        if not r["key_id"] or r["timestamp"] is None or r["timestamp"] <= 0:
            skipped["message without id or time"] += 1
            continue
        text = r["text_data"]
        md = None
        if kind not in (M.TEXT,):
            mrow = media.get(r["_id"], {})
            md = M.Media(rel_path=mrow.get("file_path"), mime=mrow.get("mime_type"),
                         size=mrow.get("file_size"), duration=mrow.get("media_duration"),
                         width=mrow.get("width"), height=mrow.get("height"), name=mrow.get("media_name"))
            if not text and mrow.get("media_caption"):
                text = mrow["media_caption"]
            if kind == M.AUDIO and t == 2 and (md.rel_path or "").startswith("Media/WhatsApp Voice Notes/"):
                kind = M.VOICE
            if kind == M.LOCATION and r["_id"] in loc:
                md.latitude, md.longitude = loc[r["_id"]]
            if kind == M.CONTACT and r["_id"] in vcards:
                md.vcard = vcards[r["_id"]]
        elif not text:
            skipped["empty text"] += 1
            continue
        sender = None
        if chat.is_group and not r["from_me"]:
            sender = jids.string(r["sender_jid_row_id"])
        chat.messages.append(M.Message(
            key_id=r["key_id"], chat_jid=chat.jid, from_me=bool(r["from_me"]), sender_jid=sender,
            timestamp_ms=r["timestamp"], kind=kind, text=text, media=md, starred=bool(r["starred"]),
            quoted_key_id=quoted.get(r["_id"])))

    out = []
    seen = set()
    for c in chats.values():
        if id(c) in seen:
            continue
        seen.add(id(c))
        c.messages.sort(key=lambda m: m.timestamp_ms)
        # de-duplicate key ids inside a chat (merged lid/phone chats can repeat)
        uniq, ids = [], set()
        for m in c.messages:
            if m.key_id in ids:
                skipped["duplicate id"] += 1
                continue
            ids.add(m.key_id)
            uniq.append(m)
        c.messages = uniq
        if c.messages:
            out.append(c)
        else:
            skipped["chat with no importable messages"] += 1
    con.close()
    return M.Export(me_jid=me, chats=out, skipped=dict(skipped), aliases=jids.aliases())


def summary(exp: M.Export) -> dict:
    kinds = Counter(m.kind for c in exp.chats for m in c.messages)
    have_file = sum(1 for c in exp.chats for m in c.messages if m.media and m.media.rel_path)
    return {
        "chats": len(exp.chats),
        "groups": sum(c.is_group for c in exp.chats),
        "messages": exp.message_count,
        "by_kind": dict(kinds.most_common()),
        "media_with_path": have_file,
        "lid_chats_unresolved": sum(c.jid.endswith("@lid") for c in exp.chats),
        "skipped": dict(sorted(exp.skipped.items(), key=lambda kv: -kv[1])),
        "me_known": exp.me_jid is not None,
    }
