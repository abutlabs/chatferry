"""Platform-neutral data model. Nothing here knows about Android or iOS."""
from __future__ import annotations

from dataclasses import dataclass, field

# Message kinds understood by the iOS writer.
TEXT, IMAGE, VIDEO, AUDIO, VOICE, DOCUMENT, STICKER, GIF, CONTACT, LOCATION = (
    "text", "image", "video", "audio", "voice", "document", "sticker", "gif", "contact", "location")


@dataclass
class Media:
    rel_path: str | None          # path relative to the Android WhatsApp folder, e.g. "Media/WhatsApp Images/IMG-...jpg"
    mime: str | None = None
    size: int | None = None
    duration: int | None = None   # seconds
    width: int | None = None
    height: int | None = None
    name: str | None = None       # document file name
    latitude: float | None = None
    longitude: float | None = None
    vcard: str | None = None


@dataclass
class Message:
    key_id: str                   # WhatsApp's message id (stanza id); unique per chat
    chat_jid: str
    from_me: bool
    sender_jid: str | None        # group sender (None in 1:1 chats or when from_me)
    timestamp_ms: int
    kind: str
    text: str | None = None       # body, or the caption for media
    media: Media | None = None
    starred: bool = False
    quoted_key_id: str | None = None


@dataclass
class Chat:
    jid: str
    is_group: bool
    subject: str | None = None
    archived: bool = False
    created_ms: int | None = None
    participants: list[tuple[str, bool]] = field(default_factory=list)   # (jid, is_admin)
    messages: list[Message] = field(default_factory=list)


@dataclass
class Export:
    me_jid: str | None
    chats: list[Chat]
    skipped: dict[str, int] = field(default_factory=dict)   # reason -> count
    # Other id for the same person: phone jid <-> hidden-number (@lid) jid, both directions.
    aliases: dict[str, str] = field(default_factory=dict)

    @property
    def message_count(self) -> int:
        return sum(len(c.messages) for c in self.chats)
