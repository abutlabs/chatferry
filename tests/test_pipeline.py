import hashlib
import sqlite3

import pytest

from chatferry import android, crypt15, iosbackup, pipeline
from chatferry.iosbackup import WHATSAPP_DOMAIN
from tests import fixtures as F


@pytest.fixture
def env(tmp_path):
    ms = F.make_msgstore(tmp_path / "msgstore.db")
    src = F.make_backup(tmp_path / "orig")
    wa = F.make_whatsapp_root(tmp_path / "WhatsApp")
    return ms, src, wa, tmp_path


def digest_tree(p):
    h = hashlib.sha256()
    for f in sorted(p.rglob("*")):
        if f.is_file():
            h.update(str(f.relative_to(p)).encode() + f.read_bytes())
    return h.hexdigest()


def test_android_reader(env):
    ms, *_ = env
    exp = android.read(ms)
    jids = {c.jid for c in exp.chats}
    assert jids == {F.ALICE, F.BOB, F.GROUP}           # lid mapped to phone, status skipped
    assert exp.me_jid == F.ME
    group = next(c for c in exp.chats if c.is_group)
    assert {j for j, _ in group.participants} == {F.ALICE, F.BOB}
    assert [m.sender_jid for m in group.messages if not m.from_me] == [F.ALICE, F.BOB]
    assert exp.skipped["system notice"] == 1


@pytest.mark.parametrize("media", [False, True])
def test_convert_end_to_end(env, media):
    ms, src, wa, tmp = env
    before = digest_tree(src)
    report = pipeline.convert(ms, src, tmp / "out", wa, with_media=media, log=lambda s: None)
    assert digest_tree(src) == before, "original backup must not change"
    assert all(c["ok"] for c in report["checks"])
    s = report["stats"]
    assert s["already_present"] == 1 and s["messages_added"] == 7
    b = iosbackup.Backup(tmp / "out" / src.name)
    path = tmp / "check.sqlite"
    b.extract(WHATSAPP_DOMAIN, "ChatStorage.sqlite", path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT count(*) FROM ZWAMESSAGE").fetchone()[0] == 9
    alice = con.execute("SELECT ZLASTMESSAGE, ZMESSAGECOUNTER FROM ZWACHATSESSION WHERE ZCONTACTJID=?",
                        (F.ALICE,)).fetchone()
    assert alice[1] == 5
    assert con.execute("SELECT ZSTANZAID FROM ZWAMESSAGE WHERE Z_PK=?", (alice[0],)).fetchone()[0] == "NEW"
    assert con.execute("SELECT ZSESSIONTYPE FROM ZWACHATSESSION WHERE ZCONTACTJID=?", (F.GROUP,)).fetchone()[0] == 1
    assert con.execute("SELECT Z_MAX FROM Z_PRIMARYKEY WHERE Z_NAME='WAMessage'").fetchone()[0] == 9
    if media:
        assert report["media_files"] == 2
        rel = con.execute("SELECT ZMEDIALOCALPATH FROM ZWAMEDIAITEM WHERE ZMEDIALOCALPATH IS NOT NULL").fetchall()
        assert len(rel) == 2
        for (r,) in rel:
            assert b.exists(WHATSAPP_DOMAIN, "Message/" + r)
    else:
        assert con.execute("SELECT count(*) FROM ZWAMEDIAITEM").fetchone()[0] == 0
    # running again on the converted backup adds nothing
    con.close()
    b.close()
    again = pipeline.convert(ms, tmp / "out" / src.name, tmp / "out2", wa, with_media=media, log=lambda s: None)
    assert again["stats"].get("messages_added", 0) == 0


def test_crypt15_roundtrip(tmp_path):
    import hashlib as h
    import os
    import zlib
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    root = os.urandom(32)
    plain = b"SQLite format 3\x00" + os.urandom(100)
    iv = os.urandom(16)
    header = b"\x1a\x12" + bytes([len(iv) + 2]) + b"\x0a\x10" + iv  # field 3 {field 1: iv}
    header = b"\x08\x01" + b"\x1a" + bytes([len(iv) + 2]) + b"\x0a\x10" + iv
    ct = AESGCM(crypt15.derive_backup_key(root)).encrypt(iv, zlib.compress(plain), None)
    prefix = bytes([len(header)]) + b"\x01" + header
    data = prefix + ct
    data += h.md5(data).digest()
    assert crypt15.decrypt_bytes(data, root) == plain
    with pytest.raises(crypt15.Crypt15Error):
        crypt15.decrypt_bytes(data, os.urandom(32))
    assert crypt15.parse_key(" ".join([root.hex()[i:i + 4] for i in range(0, 64, 4)])) == root
