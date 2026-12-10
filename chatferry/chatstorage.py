"""Merge neutral-model chats into WhatsApp-for-iOS's ``ChatStorage.sqlite`` (a Core Data store).

Rules (learned from earlier open-source work, see README "Prior art"):
* Only columns the installed WhatsApp version actually has are written (PRAGMA table_info).
* New primary keys come from Z_PRIMARYKEY.Z_MAX, which is advanced afterwards.
* Undocumented flag columns copy the most common value WhatsApp itself wrote on this phone,
  per direction; documented fallbacks are used when the phone has no messages yet.
* A message whose stanza id already exists in the chat is skipped: re-running is safe.
* Per chat, ZSORT is renumbered by date and the chat-list fields are refreshed.
Never logs message text.
"""
from __future__ import annotations

import sqlite3
import uuid
from collections import Counter
from pathlib import Path

from . import model as M

APPLE_EPOCH = 978307200  # 2001-01-01 in Unix seconds

IOS_TYPE = {M.TEXT: 0, M.IMAGE: 1, M.VIDEO: 2, M.VOICE: 3, M.AUDIO: 3, M.CONTACT: 4,
            M.LOCATION: 5, M.DOCUMENT: 8, M.GIF: 11, M.STICKER: 15}
PLACEHOLDER = {M.IMAGE: "📷 Photo", M.VIDEO: "🎥 Video", M.VOICE: "🎤 Voice message",
               M.AUDIO: "🎵 Audio", M.DOCUMENT: "📄 Document", M.GIF: "GIF", M.STICKER: "Sticker",
               M.CONTACT: "👤 Contact", M.LOCATION: "📍 Location"}

# Fallbacks observed on WhatsApp iOS in 2026 (used only if the phone has no own rows to copy).
FALLBACK_MSG = {
    False: {"ZMESSAGESTATUS": 8, "ZFLAGS": 16777216, "ZDATAITEMVERSION": 3},
    True: {"ZMESSAGESTATUS": 8, "ZFLAGS": 16777280, "ZDATAITEMVERSION": 3},
}
COPY_MSG_COLS = ("ZMESSAGESTATUS", "ZFLAGS", "ZDATAITEMVERSION", "ZSPOTLIGHTSTATUS",
                 "ZGROUPEVENTTYPE", "ZFILTEREDRECIPIENTCOUNT", "ZDOCID")
COPY_MSG_COLS = tuple(c for c in COPY_MSG_COLS if c != "ZDOCID")


# Columns WhatsApp always fills on rows it writes itself (0 on every native row observed).
# Its fetch predicates compare them (e.g. "error status != x"), and in SQL a NULL never
# matches, so rows left NULL here are silently hidden in the app.
ZERO_MSG_COLS = ("ZCHILDMESSAGESDELIVEREDCOUNT", "ZCHILDMESSAGESPLAYEDCOUNT", "ZCHILDMESSAGESREADCOUNT",
                 "ZDOCID", "ZENCRETRYCOUNT", "ZMESSAGEERRORSTATUS", "ZFILTEREDRECIPIENTCOUNT",
                 "ZGROUPEVENTTYPE", "ZSTARRED")
ZERO_SESSION_COLS = ("ZIDENTITYVERIFICATIONEPOCH", "ZIDENTITYVERIFICATIONSTATE", "ZARCHIVED", "ZHIDDEN",
                     "ZREMOVED", "ZUNREADCOUNT", "ZMESSAGECOUNTER")


def normalize(con) -> dict:
    """Fill NULLs WhatsApp never leaves, and link each chat's last message back to the chat.
    Safe on any ChatStorage, including one already restored to a phone."""
    out = {}
    for table, cols in (("ZWAMESSAGE", ZERO_MSG_COLS), ("ZWACHATSESSION", ZERO_SESSION_COLS)):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if col in have:
                n = con.execute(f"UPDATE {table} SET {col}=0 WHERE {col} IS NULL").rowcount
                if n:
                    out[f"{table}.{col}"] = n
    have = {r[1] for r in con.execute("PRAGMA table_info(ZWAMESSAGE)")}
    if "ZLASTSESSION" in have:
        n = con.execute("UPDATE ZWAMESSAGE SET ZLASTSESSION = (SELECT s.Z_PK FROM ZWACHATSESSION s "
                        "WHERE s.ZLASTMESSAGE = ZWAMESSAGE.Z_PK) WHERE ZLASTSESSION IS NULL AND Z_PK IN "
                        "(SELECT ZLASTMESSAGE FROM ZWACHATSESSION WHERE ZLASTMESSAGE IS NOT NULL)").rowcount
        out["ZWAMESSAGE.ZLASTSESSION"] = n
    # Repair sort clashes (from a counter that was too low) and make every counter point past the end.
    clashing = [r[0] for r in con.execute(
        "SELECT DISTINCT ZCHATSESSION FROM (SELECT ZCHATSESSION, ZSORT FROM ZWAMESSAGE "
        "GROUP BY 1, 2 HAVING count(*) > 1)")]
    for spk in clashing:
        rows = con.execute("SELECT Z_PK FROM ZWAMESSAGE WHERE ZCHATSESSION=? ORDER BY ZMESSAGEDATE, Z_PK",
                           (spk,)).fetchall()
        for i, (pk,) in enumerate(rows, 1):
            con.execute("UPDATE ZWAMESSAGE SET ZSORT=? WHERE Z_PK=?", (i, pk))
    out["chats re-sorted"] = len(clashing)
    out["counters raised"] = con.execute(
        "UPDATE ZWACHATSESSION SET ZMESSAGECOUNTER = (SELECT max(ZSORT) + 1 FROM ZWAMESSAGE m "
        "WHERE m.ZCHATSESSION = ZWACHATSESSION.Z_PK) WHERE ZMESSAGECOUNTER <= (SELECT max(ZSORT) "
        "FROM ZWAMESSAGE m WHERE m.ZCHATSESSION = ZWACHATSESSION.Z_PK)").rowcount
    return out


def apple_time(ms: int) -> float:
    return ms / 1000.0 - APPLE_EPOCH


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.con = sqlite3.connect(self.path)
        self.con.row_factory = sqlite3.Row
        self.cols = {t: {r[1] for r in self.con.execute(f"PRAGMA table_info({t})")}
                     for t in ("ZWACHATSESSION", "ZWAMESSAGE", "ZWAGROUPINFO", "ZWAGROUPMEMBER", "ZWAMEDIAITEM")}
        missing = [t for t, c in self.cols.items() if not c and t in ("ZWACHATSESSION", "ZWAMESSAGE")]
        if missing:
            raise RuntimeError(f"not a WhatsApp ChatStorage database (missing {missing})")
        self.ent = {r["Z_NAME"]: (r["Z_ENT"], r["Z_MAX"]) for r in self.con.execute(
            "SELECT Z_ENT, Z_NAME, Z_MAX FROM Z_PRIMARYKEY")}
        self.max = {}
        for name, table in (("WAChatSession", "ZWACHATSESSION"), ("WAMessage", "ZWAMESSAGE"),
                            ("WAGroupInfo", "ZWAGROUPINFO"), ("WAGroupMember", "ZWAGROUPMEMBER"),
                            ("WAMediaItem", "ZWAMEDIAITEM")):
            if name in self.ent and self.cols[table]:
                hi = self.con.execute(f"SELECT coalesce(max(Z_PK),0) FROM {table}").fetchone()[0]
                self.max[name] = max(self.ent[name][1] or 0, hi)
        self.msg_defaults = self._learn_msg_defaults()
        self.session_defaults = self._learn_session_defaults()

    # ---------- learning from rows WhatsApp wrote itself ----------
    def _mode(self, sql, args=()):
        row = self.con.execute(sql, args).fetchone()
        return row[0] if row else None

    def _learn_msg_defaults(self):
        out = {}
        for mine in (False, True):
            d = dict(FALLBACK_MSG[mine])
            for col in COPY_MSG_COLS:
                if col not in self.cols["ZWAMESSAGE"]:
                    continue
                v = self._mode(f"SELECT {col} FROM ZWAMESSAGE WHERE ZISFROMME=? AND ZMESSAGETYPE=0 "
                               f"GROUP BY {col} ORDER BY count(*) DESC LIMIT 1", (int(mine),))
                if v is not None:
                    d[col] = v
            out[mine] = d
        # A fresh install may have only messages you sent; reuse those values for the other direction.
        for a, b in ((False, True), (True, False)):
            for col in ("ZSPOTLIGHTSTATUS", "ZDATAITEMVERSION"):
                if col not in out[a] and col in out[b]:
                    out[a][col] = out[b][col]
        return out

    def _learn_session_defaults(self):
        d = {}
        for kind in (0, 1):
            v = {}
            for col in ("ZFLAGS", "ZSPOTLIGHTSTATUS", "ZCONTACTABID"):
                if col in self.cols["ZWACHATSESSION"]:
                    x = self._mode(f"SELECT {col} FROM ZWACHATSESSION WHERE ZSESSIONTYPE=? GROUP BY {col} "
                                   f"ORDER BY count(*) DESC LIMIT 1", (kind,))
                    if x is not None and col != "ZCONTACTABID":
                        v[col] = x
            v.setdefault("ZFLAGS", 256)
            d[kind] = v
        return d

    # ---------- low-level insert ----------
    def _insert(self, table, entity, values: dict) -> int:
        self.max[entity] = self.max.get(entity, 0) + 1
        pk = self.max[entity]
        values = {"Z_PK": pk, "Z_ENT": self.ent[entity][0], "Z_OPT": 1, **values}
        values = {k: v for k, v in values.items() if k in self.cols[table]}
        cols = ", ".join(values)
        self.con.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(values))})",
                         list(values.values()))
        return pk

    def _set(self, table, pk, values: dict):
        values = {k: v for k, v in values.items() if k in self.cols[table]}
        if values:
            self.con.execute(f"UPDATE {table} SET {', '.join(k + '=?' for k in values)}, Z_OPT=Z_OPT+1 "
                             f"WHERE Z_PK=?", [*values.values(), pk])

    # ---------- chats ----------
    def session_for(self, chat: M.Chat, aliases: dict | None = None) -> tuple[int, bool]:
        for jid in (chat.jid, (aliases or {}).get(chat.jid)):
            if not jid:
                continue
            row = self.con.execute("SELECT Z_PK FROM ZWACHATSESSION WHERE ZCONTACTJID=?", (jid,)).fetchone()
            if row:
                return row[0], False
        kind = 1 if chat.is_group else 0
        first = chat.messages[0].timestamp_ms if chat.messages else None
        alt = (aliases or {}).get(chat.jid)
        phone = next((j for j in (chat.jid, alt) if j and j.endswith("@s.whatsapp.net")), None)
        name = chat.subject if chat.is_group else None
        if not name:
            name = "+" + phone.split("@")[0] if phone else chat.jid.split("@")[0]
        # WhatsApp for iOS (2026) files one-to-one chats under the hidden-number id when there is one.
        jid = alt if (not chat.is_group and alt and alt.endswith("@lid")) else chat.jid
        pk = self._insert("ZWACHATSESSION", "WAChatSession", {
            "ZCONTACTJID": jid, "ZPARTNERNAME": name, "ZSESSIONTYPE": kind,
            "ZARCHIVED": int(chat.archived), "ZHIDDEN": 0, "ZUNREADCOUNT": 0, "ZREMOVED": 0,
            "ZMESSAGECOUNTER": 0, **self.session_defaults[kind],
        })
        if chat.is_group and self.cols["ZWAGROUPINFO"]:
            gi = self._insert("ZWAGROUPINFO", "WAGroupInfo", {
                "ZCHATSESSION": pk,
                "ZCREATIONDATE": apple_time(chat.created_ms or first) if (chat.created_ms or first) else None,
            })
            self._set("ZWACHATSESSION", pk, {"ZGROUPINFO": gi})
        return pk, True

    def member_for(self, session_pk: int, jid: str, active: bool, admin: bool = False,
                   aliases: dict | None = None) -> int:
        alt = (aliases or {}).get(jid)
        for j in (jid, alt):
            if not j:
                continue
            row = self.con.execute("SELECT Z_PK FROM ZWAGROUPMEMBER WHERE ZCHATSESSION=? AND ZMEMBERJID=?",
                                   (session_pk, j)).fetchone()
            if row:
                return row[0]
        # WhatsApp for iOS (2026) records group members by their hidden-number id when one exists.
        if alt and alt.endswith("@lid"):
            jid = alt
        return self._insert("ZWAGROUPMEMBER", "WAGroupMember", {
            "ZCHATSESSION": session_pk, "ZMEMBERJID": jid, "ZISACTIVE": int(active), "ZISADMIN": int(admin)})

    # ---------- messages ----------
    def add_chat(self, chat: M.Chat, me_jid: str | None, media_writer=None, aliases: dict | None = None) -> Counter:
        stats = Counter()
        spk, created = self.session_for(chat, aliases)
        chat_jid = self.con.execute("SELECT ZCONTACTJID FROM ZWACHATSESSION WHERE Z_PK=?", (spk,)).fetchone()[0]
        stats["chats_created" if created else "chats_merged"] += 1
        existing = {r[0] for r in self.con.execute(
            "SELECT ZSTANZAID FROM ZWAMESSAGE WHERE ZCHATSESSION=? AND ZSTANZAID IS NOT NULL", (spk,))}
        members = {}
        if chat.is_group and created:
            # Only for groups the iPhone doesn't know; synced groups already have the real member list.
            for jid, admin in chat.participants:
                members[jid] = self.member_for(spk, jid, True, admin, aliases)
        for m in chat.messages:
            if m.key_id in existing:
                stats["already_present"] += 1
                continue
            existing.add(m.key_id)
            gm = None
            if chat.is_group and not m.from_me and m.sender_jid:
                gm = members.get(m.sender_jid)
                if gm is None:
                    gm = members[m.sender_jid] = self.member_for(spk, m.sender_jid, False, False, aliases)
            when = apple_time(m.timestamp_ms)
            text, mtype, media_values = m.text, 0, None
            if m.kind != M.TEXT:
                media_values = media_writer(chat, m) if media_writer else None
                if media_values is not None:
                    mtype = IOS_TYPE[m.kind]
                else:
                    label = PLACEHOLDER.get(m.kind, m.kind)
                    if m.kind == M.DOCUMENT and m.media and m.media.name:
                        label += f": {m.media.name}"
                    if m.kind == M.LOCATION and m.media and m.media.latitude is not None:
                        label += f" https://maps.apple.com/?ll={m.media.latitude},{m.media.longitude}"
                    text = f"{label}\n{m.text}" if m.text else label
                    stats["media_as_placeholder"] += 1
            values = {
                **self.msg_defaults[m.from_me],
                "ZCHATSESSION": spk, "ZGROUPMEMBER": gm, "ZISFROMME": int(m.from_me),
                "ZMESSAGEDATE": when, "ZSENTDATE": when, "ZMESSAGETYPE": mtype, "ZSTANZAID": m.key_id,
                "ZTEXT": text if mtype in (0,) else (m.text or None),
                "ZFROMJID": None if m.from_me else chat_jid, "ZTOJID": chat_jid if m.from_me else me_jid,
                "ZSTARRED": int(m.starred), "ZSORT": 0,
            }
            mpk = self._insert("ZWAMESSAGE", "WAMessage", values)
            if media_values is not None:
                ipk = self._insert("ZWAMEDIAITEM", "WAMediaItem", {"ZMESSAGE": mpk, **media_values})
                self._set("ZWAMESSAGE", mpk, {"ZMEDIAITEM": ipk})
                stats["media_attached"] += 1
            stats["messages_added"] += 1
        self._refresh_session(spk)
        return stats

    def _refresh_session(self, spk: int):
        rows = self.con.execute("SELECT Z_PK FROM ZWAMESSAGE WHERE ZCHATSESSION=? "
                                "ORDER BY ZMESSAGEDATE, Z_PK", (spk,)).fetchall()
        for i, (pk,) in enumerate(rows, 1):
            self.con.execute("UPDATE ZWAMESSAGE SET ZSORT=? WHERE Z_PK=?", (i, pk))
        if not rows:
            return
        last = self.con.execute("SELECT Z_PK, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE FROM ZWAMESSAGE WHERE Z_PK=?",
                                (rows[-1][0],)).fetchone()
        if "ZLASTSESSION" in self.cols["ZWAMESSAGE"]:
            self.con.execute("UPDATE ZWAMESSAGE SET ZLASTSESSION=NULL WHERE ZLASTSESSION=? AND Z_PK<>?",
                             (spk, last["Z_PK"]))
            self.con.execute("UPDATE ZWAMESSAGE SET ZLASTSESSION=? WHERE Z_PK=?", (spk, last["Z_PK"]))
        self._set("ZWACHATSESSION", spk, {
            "ZLASTMESSAGE": last["Z_PK"], "ZLASTMESSAGEDATE": last["ZMESSAGEDATE"],
            "ZLASTMESSAGETEXT": (last["ZTEXT"] or "")[:200] if last["ZMESSAGETYPE"] == 0 else None,
            # WhatsApp gives its next message ZSORT = ZMESSAGECOUNTER, so the counter must be past the end.
            "ZMESSAGECOUNTER": len(rows) + 1,
        })

    def finish(self):
        self.normalized = normalize(self.con)
        for name, value in self.max.items():
            self.con.execute("UPDATE Z_PRIMARYKEY SET Z_MAX=? WHERE Z_NAME=? AND coalesce(Z_MAX,0) < ?",
                             (value, name, value))
        self.con.commit()
        mode = self.con.execute("PRAGMA journal_mode").fetchone()[0]
        if mode == "wal":
            self.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.con.close()


def media_rel_path(chat_jid: str, ext: str) -> str:
    u = str(uuid.uuid4()).upper()
    return f"Media/{chat_jid}/{u[0]}/{u[1]}/{u}.{ext}"
