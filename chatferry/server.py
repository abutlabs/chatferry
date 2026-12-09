"""Local web app. Listens on 127.0.0.1 only, and every API call needs a random session token
that only the browser tab opened by this process knows. No data leaves the computer.
The 64-digit key is used once, in memory, to decrypt, and is never written anywhere."""
from __future__ import annotations

import json
import secrets
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import android, crypt15, device, iosbackup, pipeline, verify


class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.name = None
        self.running = False
        self.log: list[str] = []
        self.result = None
        self.error = None

    def start(self, name, fn):
        with self.lock:
            if self.running:
                raise RuntimeError(f"'{self.name}' is still running")
            self.name, self.running, self.result, self.error = name, True, None, None
            self.log = []

        def run():
            try:
                self.result = fn(self.say)
            except Exception as e:  # report, never crash the server
                self.error = str(e) or e.__class__.__name__
                self.say("ERROR: " + self.error)
                traceback.print_exc()
            finally:
                self.running = False
        threading.Thread(target=run, daemon=True).start()

    def say(self, line: str):
        self.log.append(time.strftime("%H:%M:%S ") + line)
        del self.log[:-500]


class App:
    def __init__(self, work: Path):
        self.work = Path(work).expanduser()
        self.work.mkdir(parents=True, exist_ok=True)
        self.job = Job()
        self.token = secrets.token_urlsafe(24)

    # paths inside the work folder
    @property
    def android_dir(self): return self.work / "android" / "WhatsApp"
    @property
    def msgstore(self): return self.work / "android" / "msgstore.db"
    @property
    def ios_root(self): return self.work / "iphone-backup"
    @property
    def out_root(self): return self.work / "converted"

    def state(self):
        backups = iosbackup.find_backups(self.ios_root) if self.ios_root.exists() else []
        converted = iosbackup.find_backups(self.out_root) if self.out_root.exists() else []
        files = device.newest_crypt15(self.android_dir) if self.android_dir.exists() else {"main": None, "increments": []}
        return {
            "work": str(self.work),
            "android_devices": device.android_devices(),
            "adb": bool(device.adb_path()),
            "iphones": device.iphone_devices(),
            "pulled": files["main"] is not None,
            "decrypted": self.msgstore.exists(),
            "iphone_backup": str(backups[0]) if backups else None,
            "converted": str(converted[0]) if converted else None,
            "job": {"name": self.job.name, "running": self.job.running, "log": self.job.log[-200:],
                    "result": self.job.result, "error": self.job.error},
        }

    # ------------- actions -------------
    def act(self, action: str, body: dict):
        j = self.job
        if action == "pull":
            j.start("Copy from Android", lambda log: str(device.android_pull(
                self.android_dir.parent, log, media=bool(body.get("media", True)))))
        elif action == "use_folder":
            src = Path(body["path"]).expanduser()
            if not (src / "Databases").is_dir():
                raise ValueError("that folder has no Databases subfolder")
            self.android_dir.parent.mkdir(parents=True, exist_ok=True)
            if self.android_dir.exists() or self.android_dir.is_symlink():
                self.android_dir.unlink() if self.android_dir.is_symlink() else None
            if not self.android_dir.exists():
                self.android_dir.symlink_to(src.resolve())
        elif action == "decrypt":
            key = crypt15.parse_key(body.get("key", ""))
            body["key"] = None

            def run(log):
                main = device.newest_crypt15(self.android_dir)["main"]
                if main is None:
                    raise RuntimeError("no msgstore.db.crypt15 found; copy from the phone first")
                log(f"Decrypting {main.name}…")
                n = crypt15.decrypt_file(main, self.msgstore, key)
                log(f"OK, {n:,} bytes")
                return android.summary(android.read(self.msgstore))
            j.start("Decrypt", run)
        elif action == "inspect":
            j.start("Inspect", lambda log: android.summary(android.read(self.msgstore)))
        elif action == "backup":
            def run(log):
                if device.iphone_backup_encrypted():
                    raise RuntimeError("Encrypted backups are on. Turn them off (Finder: uncheck "
                                       "'Encrypt local backup') and try again.")
                return str(device.iphone_backup(self.ios_root, log))
            j.start("Back up iPhone", run)
        elif action == "convert":
            def run(log):
                src = iosbackup.find_backups(self.ios_root)[0]
                stamp = time.strftime("%Y%m%d-%H%M%S")
                out = self.out_root.parent / f"converted-{stamp}"
                r = pipeline.convert(self.msgstore, src, out, self.android_dir,
                                     with_media=bool(body.get("media")), log=log)
                if self.out_root.exists() or self.out_root.is_symlink():
                    self.out_root.unlink()
                self.out_root.symlink_to(out.name)
                return r
            j.start("Convert", run)
        elif action == "verify":
            j.start("Verify", lambda log: [{"name": n, "ok": o, "detail": d}
                                           for n, o, d in verify.check(iosbackup.find_backups(self.out_root)[0])])
        elif action == "restore":
            if body.get("confirm") != "RESTORE":
                raise ValueError("type RESTORE to confirm")
            def run(log):
                b = iosbackup.find_backups(self.out_root)[0]
                device.iphone_restore(self.out_root.resolve(), b.name, log)
                return "Restore sent. When the iPhone restarts, open WhatsApp and verify your number."
            j.start("Restore iPhone", run)
        else:
            raise ValueError("unknown action")


def make_handler(app: App):
    page = resources.files("chatferry.web").joinpath("index.html").read_text(encoding="utf-8")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'; connect-src 'self'")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authed(self):
            host = self.headers.get("Host", "")
            return (self.headers.get("X-Token") == app.token
                    and host.split(":")[0] in ("127.0.0.1", "localhost"))

        def do_GET(self):
            if self.path == "/" or self.path.startswith("/?"):
                return self._send(200, page, "text/html; charset=utf-8")
            if self.path == "/api/state":
                if not self._authed():
                    return self._send(403, '{"error":"forbidden"}')
                return self._send(200, json.dumps(app.state()))
            self._send(404, '{"error":"not found"}')

        def do_POST(self):
            if not self._authed() or not self.path.startswith("/api/"):
                return self._send(403, '{"error":"forbidden"}')
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if n < 1_000_000 else {}
            try:
                app.act(self.path[5:], body)
                self._send(200, '{"ok":true}')
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
            finally:
                body.clear()

    return H


def serve(port: int, work: Path):
    app = App(work)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    url = f"http://127.0.0.1:{port}/#{app.token}"
    print(f"chatferry is running at {url}\nWork folder: {app.work}\nPress Ctrl-C to stop.")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
