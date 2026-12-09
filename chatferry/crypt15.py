"""Decrypt WhatsApp Android ``.crypt15`` backups with the 64-digit end-to-end backup key.

Format (as documented by wa-crypt-tools, https://github.com/ElDavoo/wa-crypt-tools):

    [1 byte  : length N of the protobuf header]
    [1 byte  : 0x01, only present in msgstore backups (feature table flag)]
    [N bytes : protobuf BackupPrefix; field 3 = C15_IV { field 1 = 16-byte IV }]
    [ ...    : AES-256-GCM ciphertext of a zlib stream ]
    [16 bytes: GCM tag]
    [16 bytes: MD5 of everything before it]   (absent in multi-file backups)

The encryption key is derived from the 32-byte root key (the 64 hex digits) with
HMAC-SHA256: k = HMAC(HMAC(0^32, root), b"backup encryption" || 0x01).

No third-party code is needed apart from ``cryptography`` for AES-GCM.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import zlib
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Crypt15Error(Exception):
    pass


def parse_key(text: str) -> bytes:
    """Accept the key as WhatsApp shows it (64 hex digits, spaces allowed)."""
    digits = re.sub(r"[\s-]", "", text).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digits):
        raise Crypt15Error("the key must be exactly 64 hexadecimal digits")
    return bytes.fromhex(digits)


def derive_backup_key(root: bytes) -> bytes:
    if len(root) != 32:
        raise Crypt15Error("root key must be 32 bytes")
    prk = hmac.new(b"\x00" * 32, root, hashlib.sha256).digest()
    return hmac.new(prk, b"backup encryption" + b"\x01", hashlib.sha256).digest()


def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = value = 0
    while True:
        if i >= len(buf):
            raise Crypt15Error("truncated protobuf varint")
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7


def _protobuf_fields(buf: bytes):
    """Yield (field_number, wire_type, value) for one protobuf message."""
    i = 0
    while i < len(buf):
        tag, i = _read_varint(buf, i)
        field, wt = tag >> 3, tag & 7
        if wt == 0:
            v, i = _read_varint(buf, i)
        elif wt == 2:
            n, i = _read_varint(buf, i)
            v, i = buf[i:i + n], i + n
        elif wt == 1:
            v, i = buf[i:i + 8], i + 8
        elif wt == 5:
            v, i = buf[i:i + 4], i + 4
        else:
            raise Crypt15Error(f"unsupported protobuf wire type {wt}")
        yield field, wt, v


def _split(data: bytes) -> tuple[bytes, bytes, bytes]:
    """Return (header_bytes_for_md5, iv, body) where body = ciphertext||tag[||md5]."""
    n = data[0]
    pos = 1
    if data[1] == 0x01:
        pos = 2
    header = data[pos:pos + n]
    if len(header) != n:
        raise Crypt15Error("file too short for its header")
    iv = None
    for field, wt, v in _protobuf_fields(header):
        if field == 3 and wt == 2:
            for f2, wt2, v2 in _protobuf_fields(v):
                if f2 == 1 and wt2 == 2:
                    iv = v2
        if field == 2 and wt == 2:
            raise Crypt15Error("this is a crypt14 file (needs the device key file, not the 64-digit key)")
    if iv is None or len(iv) != 16:
        raise Crypt15Error("could not find the 16-byte IV in the crypt15 header")
    return data[:pos + n], iv, data[pos + n:]


def decrypt_bytes(data: bytes, root_key: bytes) -> bytes:
    prefix, iv, body = _split(data)
    aes = AESGCM(derive_backup_key(root_key))
    # Single-file backup: ... ciphertext | tag | md5(all before md5)
    if hashlib.md5(prefix + body[:-16]).digest() == body[-16:]:
        ct_and_tag = body[:-16]
    else:  # multi-file backup has no trailing MD5
        ct_and_tag = body
    try:
        compressed = aes.decrypt(iv, ct_and_tag, None)
    except Exception as e:  # cryptography raises InvalidTag
        raise Crypt15Error("authentication failed: wrong key or damaged file") from e
    return zlib.decompress(compressed)


def decrypt_file(src: Path, dst: Path, root_key: bytes) -> int:
    plain = decrypt_bytes(Path(src).read_bytes(), root_key)
    if not plain.startswith(b"SQLite format 3\x00"):
        raise Crypt15Error("decrypted data is not a SQLite database")
    tmp = Path(str(dst) + ".part")
    tmp.write_bytes(plain)
    tmp.replace(dst)
    return len(plain)
