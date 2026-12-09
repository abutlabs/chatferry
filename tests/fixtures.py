"""Synthetic Android database and iPhone backup. Invented data only."""
from __future__ import annotations

import plistlib
import sqlite3
import time
from pathlib import Path

from chatferry.iosbackup import WHATSAPP_DOMAIN, file_id

ME = "15550000000@s.whatsapp.net"
ALICE = "15550000001@s.whatsapp.net"
BOB = "15550000002@s.whatsapp.net"
BOB_LID = "99999@lid"
GROUP = "120363000000000001@g.us"


def make_msgstore(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE jid(_id INTEGER PRIMARY KEY, user TEXT, server TEXT, agent INT, type INT, raw_string TEXT, device INT);
    CREATE TABLE jid_map(lid_row_id INT, jid_row_id INT, sort_id INT);
    CREATE TABLE chat(_id INTEGER PRIMARY KEY, jid_row_id INT, hidden INT, subject TEXT, created_timestamp INT,
                      archived INT, account_jid_row_id INT);
    CREATE TABLE message(_id INTEGER PRIMARY KEY, chat_row_id INT, from_me INT, key_id TEXT, sender_jid_row_id INT,
                         status INT, timestamp INT, message_type INT, text_data TEXT, starred INT, sort_id INT);
    CREATE TABLE message_media(message_row_id INT, chat_row_id INT, file_path TEXT, file_size INT, mime_type TEXT,
                               media_duration INT, width INT, height INT, media_name TEXT, media_caption TEXT);
    CREATE TABLE message_location(message_row_id INT, chat_row_id INT, latitude REAL, longitude REAL);
    CREATE TABLE message_vcard(_id INTEGER PRIMARY KEY, message_row_id INT, vcard TEXT);
    CREATE TABLE message_quoted(message_row_id INT, key_id TEXT);
    CREATE TABLE group_participant_user(_id INTEGER PRIMARY KEY, group_jid_row_id INT, user_jid_row_id INT, rank INT);
    """)
    jids = [(1, "15550000000", "s.whatsapp.net", ME), (2, "15550000001", "s.whatsapp.net", ALICE),
            (3, "15550000002", "s.whatsapp.net", BOB), (4, "99999", "lid", BOB_LID),
            (5, "120363000000000001", "g.us", GROUP), (6, "status", "broadcast", "status@broadcast")]
    con.executemany("INSERT INTO jid(_id,user,server,raw_string) VALUES(?,?,?,?)", jids)
    con.execute("INSERT INTO jid_map VALUES(4,3,1)")
    con.executemany("INSERT INTO chat(_id,jid_row_id,subject,created_timestamp,archived,account_jid_row_id) "
                    "VALUES(?,?,?,?,?,1)", [(1, 2, None, 0, 0), (2, 4, None, 0, 1), (3, 5, "Test group", 1700000000000, 0),
                                            (4, 6, None, 0, 0)])
    t = 1700000000000
    msgs = [
        (1, 1, 0, "A1", None, t, 0, "hello", 0), (2, 1, 1, "A2", None, t + 1000, 0, "hi back", 1),
        (3, 1, 0, "A3", None, t + 2000, 1, "a caption", 0), (4, 1, 0, "A4", None, t + 3000, 7, None, 0),
        (5, 2, 0, "B1", None, t + 500, 0, "from lid chat", 0), (6, 2, 1, "B2", None, t + 600, 5, None, 0),
        (7, 3, 0, "G1", 2, t + 700, 0, "group msg", 0), (8, 3, 1, "G2", None, t + 800, 0, "my group msg", 0),
        (9, 3, 0, "G3", 3, t + 900, 2, None, 0), (10, 4, 0, "S1", None, t, 0, "status", 0),
    ]
    con.executemany("INSERT INTO message(_id,chat_row_id,from_me,key_id,sender_jid_row_id,timestamp,message_type,"
                    "text_data,starred,sort_id) VALUES(?,?,?,?,?,?,?,?,?,?)", [m + (m[0],) for m in msgs])
    con.execute("INSERT INTO message_media(message_row_id,chat_row_id,file_path,file_size,mime_type) "
                "VALUES(3,1,'Media/WhatsApp Images/IMG-1.jpg',4,'image/jpeg')")
    con.execute("INSERT INTO message_media(message_row_id,chat_row_id,file_path,file_size,mime_type,media_duration) "
                "VALUES(9,3,'Media/WhatsApp Voice Notes/PTT-1.opus',3,'audio/ogg',2)")
    con.execute("INSERT INTO message_location VALUES(6,2,52.37,4.89)")
    con.executemany("INSERT INTO group_participant_user(group_jid_row_id,user_jid_row_id,rank) VALUES(?,?,?)",
                    [(5, 2, 1), (5, 3, 0), (5, 1, 0)])
    con.commit()
    con.close()
    return path


def make_whatsapp_root(root: Path) -> Path:
    (root / "Media/WhatsApp Images").mkdir(parents=True)
    (root / "Media/WhatsApp Images/IMG-1.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (root / "Media/WhatsApp Voice Notes").mkdir(parents=True)
    (root / "Media/WhatsApp Voice Notes/PTT-1.opus").write_bytes(b"Ogg")
    return root


CHATSTORAGE_SQL = """
CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR, Z_SUPER INTEGER, Z_MAX INTEGER);
CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZARCHIVED INTEGER,
  ZCONTACTABID INTEGER, ZFLAGS INTEGER, ZHIDDEN INTEGER, ZMESSAGECOUNTER INTEGER, ZREMOVED INTEGER,
  ZSESSIONTYPE INTEGER, ZSPOTLIGHTSTATUS INTEGER, ZUNREADCOUNT INTEGER, ZGROUPINFO INTEGER, ZLASTMESSAGE INTEGER,
  ZLASTMESSAGEDATE TIMESTAMP, ZCONTACTJID VARCHAR, ZLASTMESSAGETEXT VARCHAR, ZPARTNERNAME VARCHAR);
CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCHILDMESSAGESDELIVEREDCOUNT INTEGER,
  ZDATAITEMVERSION INTEGER, ZFILTEREDRECIPIENTCOUNT INTEGER, ZFLAGS INTEGER, ZGROUPEVENTTYPE INTEGER,
  ZISFROMME INTEGER, ZMESSAGEERRORSTATUS INTEGER, ZMESSAGESTATUS INTEGER, ZMESSAGETYPE INTEGER, ZSORT INTEGER,
  ZSPOTLIGHTSTATUS INTEGER, ZSTARRED INTEGER, ZCHATSESSION INTEGER, ZGROUPMEMBER INTEGER, ZLASTSESSION INTEGER,
  ZMEDIAITEM INTEGER, ZMESSAGEINFO INTEGER, ZPARENTMESSAGE INTEGER, ZMESSAGEDATE TIMESTAMP, ZSENTDATE TIMESTAMP,
  ZFROMJID VARCHAR, ZMEDIASECTIONID VARCHAR, ZPHASH VARCHAR, ZPUSHNAME VARCHAR, ZSTANZAID VARCHAR, ZTEXT VARCHAR,
  ZTOJID VARCHAR);
CREATE TABLE ZWAGROUPINFO (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCHATSESSION INTEGER,
  ZCREATIONDATE TIMESTAMP, ZCREATORJID VARCHAR);
CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZISACTIVE INTEGER,
  ZISADMIN INTEGER, ZCHATSESSION INTEGER, ZCONTACTNAME VARCHAR, ZMEMBERJID VARCHAR);
CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZFILESIZE INTEGER,
  ZMEDIAORIGIN INTEGER, ZMESSAGE INTEGER, ZASPECTRATIO FLOAT, ZLATITUDE FLOAT, ZLONGITUDE FLOAT,
  ZMOVIEDURATION INTEGER, ZMEDIALOCALPATH VARCHAR, ZTITLE VARCHAR, ZVCARDNAME VARCHAR, ZVCARDSTRING VARCHAR);
INSERT INTO Z_PRIMARYKEY VALUES (1,'WAChatSession',0,1),(2,'WAMessage',0,2),(3,'WAGroupInfo',0,0),
  (4,'WAGroupMember',0,0),(5,'WAMediaItem',0,0);
"""


def make_backup(root: Path, udid="00008000-TEST") -> Path:
    b = root / udid
    b.mkdir(parents=True)
    plistlib.dump({"IsEncrypted": False, "Lockdown": {"DeviceName": "Test iPhone", "ProductVersion": "27.1",
                                                     "UniqueDeviceID": udid}}, open(b / "Manifest.plist", "wb"))
    store = root / "cs.sqlite"
    con = sqlite3.connect(store)
    con.executescript(CHATSTORAGE_SQL)
    # One chat the iPhone already has, with a message WhatsApp wrote itself (A2 duplicates Android).
    con.execute("INSERT INTO ZWACHATSESSION(Z_PK,Z_ENT,Z_OPT,ZCONTACTJID,ZSESSIONTYPE,ZFLAGS,ZPARTNERNAME) "
                "VALUES(1,1,1,?,0,256,'Alice')", (ALICE,))
    con.execute("INSERT INTO ZWAMESSAGE(Z_PK,Z_ENT,Z_OPT,ZCHATSESSION,ZISFROMME,ZMESSAGETYPE,ZSTANZAID,ZTEXT,"
                "ZMESSAGEDATE,ZMESSAGESTATUS,ZFLAGS,ZDATAITEMVERSION,ZSORT) VALUES(1,2,1,1,1,0,'A2','x',1e9,8,16777280,3,1)")
    con.execute("INSERT INTO ZWAMESSAGE(Z_PK,Z_ENT,Z_OPT,ZCHATSESSION,ZISFROMME,ZMESSAGETYPE,ZSTANZAID,ZTEXT,"
                "ZMESSAGEDATE,ZMESSAGESTATUS,ZFLAGS,ZDATAITEMVERSION,ZSORT) VALUES(2,2,1,1,0,0,'NEW','y',2e9,8,16777216,3,2)")
    con.commit()
    con.execute("PRAGMA journal_mode=wal")
    con.close()

    man = sqlite3.connect(b / "Manifest.db")
    man.execute("CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)")
    now = int(time.time())

    def mbfile(rel, size, mode):
        arc = {"$version": 100000, "$archiver": "NSKeyedArchiver", "$top": {"root": plistlib.UID(1)},
               "$objects": ["$null", {"$class": plistlib.UID(3), "RelativePath": plistlib.UID(2), "Size": size,
                                      "Mode": mode, "InodeNumber": 10, "Birth": now, "LastModified": now,
                                      "LastStatusChange": now, "Flags": 0, "UserID": 501, "GroupID": 501,
                                      "ProtectionClass": 3},
                            rel, {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]}]}
        return plistlib.dumps(arc, fmt=plistlib.FMT_BINARY)

    for rel, src in (("ChatStorage.sqlite", store), ("ChatStorage.sqlite-wal", None)):
        fid = file_id(WHATSAPP_DOMAIN, rel)
        (b / fid[:2]).mkdir(exist_ok=True)
        data = src.read_bytes() if src else b""
        (b / fid[:2] / fid).write_bytes(data)
        man.execute("INSERT INTO Files VALUES(?,?,?,1,?)", (fid, WHATSAPP_DOMAIN, rel, mbfile(rel, len(data), 33188)))
    man.execute("INSERT INTO Files VALUES(?,?,?,2,?)", (file_id(WHATSAPP_DOMAIN, "Message"), WHATSAPP_DOMAIN,
                                                        "Message", mbfile("Message", 0, 16877)))
    man.commit()
    man.close()
    store.unlink()
    return b
