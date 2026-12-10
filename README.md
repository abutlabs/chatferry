# ⛴ chatferry

**Carry your WhatsApp history from an Android phone to an iPhone over a USB cable. Free, local, open source.**

WhatsApp's own Android → iPhone transfer needs both phones on the same Wi-Fi. Apple's *Move to iOS* also needs Wi-Fi, and it only works on a factory-reset iPhone. If your Android phone's Wi-Fi is broken, or you'd rather not wipe the iPhone, your options are paid closed-source tools that handle your private chats in ways you can't inspect.

chatferry does the same job with code you can read:

```
Android ──adb──▶ msgstore.db.crypt15 ──your 64-digit key──▶ msgstore.db
                                                             │ convert
iPhone ──USB backup──▶ backup folder ──copy──▶ ChatStorage.sqlite + media ──verify──▶ restore ──▶ iPhone
```

> ⚠️ **chatferry is an experimental starting point, not a guide or a supported product.** It restores your iPhone from a modified backup. Run incorrectly, or after WhatsApp or iOS change their formats, **it can fail completely or lose data.** Keep your own backups of both phones. No warranty, no support: see the [MIT license](LICENSE).
>
> **Status: v0.2, early.** Text, group chats, locations, contacts and starred messages are converted, with photos, videos and voice notes as labelled placeholders. `chatferry media` then attaches the media files themselves to a phone that already has the converted text (experimental). **Keep your Android backup until you've checked the iPhone.**
>
> *Not affiliated with WhatsApp or Meta.*

## Tested with

This is the only setup chatferry has been tested on (December 2026). WhatsApp changes its database often, so other versions may break it.

| | |
|---|---|
| Android phone | Pixel 8 Pro, Android 17 |
| WhatsApp on Android | 2.26.47.82 (crypt15 end-to-end encrypted backup) |
| iPhone | iPhone 15, iOS 27.2.1 (24B156) |
| WhatsApp on iPhone | 2.26.48.74 |
| Mac | M1 Pro, macOS 26.7.3 |
| Tools | Python 3.12.11, pymobiledevice3 11.74.0, cryptography 51.0.1, adb 1.0.41 (platform-tools 37.0.3), ffmpeg 8.0.1 |

## What you need

* A Mac or Linux computer with Python 3.10+, and [`adb`](https://developer.android.com/tools/releases/platform-tools) (macOS: `brew install android-platform-tools`)
* **Android:** WhatsApp's *end-to-end encrypted backup* turned on with the **64-digit key** option (Settings → Chats → Chat backup → End-to-end encrypted backup), plus USB debugging.
* **iPhone:** WhatsApp installed and **signed in with the same number** (skip any restore it offers). *Encrypt local backup* must be **off**, and **Find My** must be **off** while restoring. Turn it back on afterwards.

## Quick start (web app)

```sh
git clone https://github.com/abutlabs/chatferry && cd chatferry
./start.sh
```

A page opens at `http://127.0.0.1:8765`. It walks you through five steps: copy from Android, unlock with your key, back up the iPhone, convert, restore. Only the last step changes your iPhone, and it asks you to type `RESTORE` first.

## Command line

```sh
chatferry pull ./wa                          # copy WhatsApp/Databases + Media from the phone
chatferry decrypt ./wa/WhatsApp/Databases/msgstore.db.crypt15 ./msgstore.db   # asks for the key, hidden
chatferry inspect ./msgstore.db              # counts only, never message text
chatferry backup ./iphone-backup             # full, unencrypted iPhone backup (also your undo)
chatferry convert ./msgstore.db ./iphone-backup/<UDID> ./converted [--media ./wa/WhatsApp]
chatferry verify ./converted/<UDID>
chatferry media ./msgstore.db ./wa/WhatsApp ./iphone-backup-after/<UDID> ./with-media   # optional second pass: real photos, voice notes, videos
chatferry restore ./converted                # replaces the iPhone's data; type RESTORE to confirm
```

**Undo:** restore the untouched backup from `chatferry backup`. Use `pymobiledevice3 backup2 restore --system --settings --source <UDID> ./iphone-backup`.

## Known problem: restoring signs you out of apps

v0.1 uses **unencrypted** iPhone backups, and those don't contain the keychain. After the restore, iOS asks for your Apple Account again, and apps that kept their login only on the device need a fresh sign-in. Passwords in iCloud Keychain come back; on-device-only logins, Wi-Fi networks and Health data don't. We learned this on our own phone; the [write-up](https://abutlabs.github.io/chatferry/#what-we-got-wrong) explains it. Encrypted-backup support is the next item on the roadmap. Until then, only use chatferry on an iPhone you're prepared to sign in to again.

## Known problem fixed in 0.2.1: other apps damaged by restores

Up to 0.2.0 only WhatsApp's databases were sealed against leftover journal files on the phone, so restores could corrupt other apps' databases (we hit Notes, which made Settings quit when opening iCloud, plus Reminders, Podcasts and others). 0.2.1 seals every app database. If you restored with an older version, `pipeline.heal(fresh_backup, older_healthy_backup, out)` replaces damaged databases with healthy copies; then restore the result.

## Known problem fixed in 0.1.1: black screen after restore

Our first real restore left WhatsApp crashing on launch. Two causes. First, stale `-wal` journals left on the phone were replayed over the restored databases. Second, iOS had recorded the wrong size for 26 files, so they arrived truncated. chatferry now ships empty journals for every WhatsApp database and corrects every recorded size; `verify` checks both. Restores are now app-data-only by default (`--full` for system files), which keeps the keychain. The [write-up](https://abutlabs.github.io/chatferry/#what-we-got-wrong) has the details.

## Privacy and safety

* **Nothing leaves your computer.** The web app binds to `127.0.0.1` only. Every API call needs a random token that only the tab it opened knows.
* **Your key is never stored.** It is used once in memory to decrypt and then dropped. It is never logged or written to disk.
* **Message text is never printed.** Logs and reports contain counts only.
* **Originals are never modified.** Conversion works on a hard-linked copy of the iPhone backup. Changed files get new inodes. If any check fails, the copy is deleted.
* **Re-running is safe.** Messages already on the iPhone (matched by WhatsApp's message id) are skipped.

## How it works

1. **Decrypt** (`chatferry/crypt15.py`): a `.crypt15` file is a small protobuf header holding the IV, then AES-256-GCM over a zlib stream. The key is `HMAC(HMAC(0³², root), "backup encryption"‖0x01)`. About 100 lines of code, tested byte-for-byte against [wa-crypt-tools](https://github.com/ElDavoo/wa-crypt-tools).
2. **Read Android** (`android.py`): the 2021+ schema (`message`, `chat`, `jid`, `message_media`, …). Hidden-number `@lid` ids are mapped to phone numbers through `jid_map`. System notices, calls, polls and channels are skipped and counted.
3. **Write iPhone** (`chatstorage.py`): WhatsApp for iOS keeps chats in a Core Data SQLite store, `ChatStorage.sqlite`, in the app group `group.net.whatsapp.WhatsApp.shared`.
   * chatferry writes only the columns your installed WhatsApp version has.
   * It takes new ids from `Z_PRIMARYKEY` and advances it.
   * It copies undocumented flag values from rows WhatsApp itself wrote on your phone.
   * It renumbers `ZSORT` per chat and refreshes the chat-list fields.
4. **Patch the backup** (`iosbackup.py`): every file is indexed in `Manifest.db` with an `MBFile` record whose `Size` must match the content. New media files get new records.
5. **Verify** (`verify.py`): integrity checks, file sizes, orphan messages, sort order and id counters are all checked before you are allowed to restore.

## Roadmap

- [x] Android → iPhone: text and group chats
- [ ] Media verified on a real device
- [ ] Replies, reactions, polls
- [ ] **Encrypted iPhone backups**, so the restore keeps logins, Wi-Fi and Health data
- [ ] iPhone → Android
- [ ] A polished, signed macOS app

## Prior art

This project stands on public reverse-engineering by others. chatferry is a fresh implementation, and these projects showed the way:
[wa-crypt-tools](https://github.com/ElDavoo/wa-crypt-tools), [watoi](https://github.com/residentsummer/watoi), [wabridge](https://github.com/Parv3sh/wabridge), [whatsapp-android-to-iphone-no-reset](https://github.com/MdShahnawazSheikh/whatsapp-android-to-iphone-no-reset), [WhatsApp-Chat-Exporter](https://github.com/KnugiHK/WhatsApp-Chat-Exporter) and [pymobiledevice3](https://github.com/doronz88/pymobiledevice3).

## License

MIT
