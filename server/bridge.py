"""Glasses Bridge service for EVO-X1: one process, one port, one log.

  wss://HOST/glasses   media from the phone (video, photos, Read screen)   receiver.py
  wss://HOST/control   commands and speech (wake, buttons, list-it, ...)   conductor.py + flow.py
  GET  /health         is it up (anyone); full detail for allowed logins
  GET  /jobs.json      the job history (jobs.py);  /jobs/<id>/<file>  job pictures
  GET  /               live page (picture, Read screen);  /conductor  control traffic
  GET  /logs.txt       newest lines of data/bridge.log

Listens on 127.0.0.1:8796 (config.json). `tailscale serve` publishes that port on the
tailnet and adds the caller's Tailscale login, which must be in allowed_logins.
Standard library plus numpy/Pillow (Read screen only). Start: pythonw bridge.py
"""
import asyncio, json, os, shutil, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import logutil, wsproto, receiver, conductor, jobs  # noqa: E402

VERSION = "0.4.1"
CONFIG = receiver.CONFIG
HOST = os.environ.get("GB_HOST", CONFIG.get("host", "127.0.0.1"))
PORT = int(os.environ.get("GB_PORT", CONFIG.get("port", 8796)))
ALLOWED = receiver.ALLOWED
DATA = logutil.data_dir()
STARTED = time.time()


def log(msg):
    logutil.log("bridge", msg)


def speakable(text, limit=420):
    """Trim screen text to something sensible to hear; the full text is in the app."""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0]
    return cut + ". That's the start. The full text is on your phone."


async def http(writer, code, ctype, body):
    b = body.encode() if isinstance(body, str) else body
    reason = {200: "OK", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed"}.get(code, "OK")
    try:
        writer.write(f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(b)}\r\n"
                     "Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + b)
        await writer.drain()
    except (ConnectionError, RuntimeError):
        pass
    finally:
        writer.close()


class Bridge:
    def __init__(self):
        self.loop = None
        self.c = conductor.Conductor()
        titles = {k: v.get("title", k) for k, v in self.c.session.modules.items()}
        titles["read-screen"] = "Read screen"
        self.book = jobs.JobBook(DATA / "jobs", publish=self._publish, titles=titles)
        self.c.observe = self.book.observe
        self.c.on_read_screen = self.read_screen
        self.c.session.on_external = self._external   # "read the screen" said after a wake
        self.c.welcome = self.welcome
        if os.environ.get("GB_FAST"):       # tests only: shorter waits
            st = self.c.session.s
            st.send_grace, st.describe_silence, st.heartbeat_first = 0.3, 1.0, 60.0
        receiver.HOOKS.update(screen_started=self.book.screen_started,
                              screen_result=self.screen_result,
                              need_video=self.need_video,
                              phone=self.media_link)

    # ------------------------------------------------------------------ glue
    def _publish(self, job):
        if self.loop and self.c.writer is not None:
            self.loop.create_task(self.c.send("job", job))

    def _external(self, name):
        if name == "read-screen":
            asyncio.get_running_loop().create_task(self.read_screen())

    def welcome(self):
        mods = [{"id": k, "title": v.get("title", k), "ready": bool(v.get("endpoint"))}
                for k, v in self.c.session.modules.items()]
        mods.append({"id": "read-screen", "title": "Read screen", "ready": True})
        return {"server_version": VERSION, "modules": mods,
                "features": ["jobs", "say", "read-screen", "health", "welcome"]}

    def need_video(self):
        if self.loop:
            self.loop.create_task(self.c.send("stream", {"on": True}))

    def media_link(self, up):
        pass  # the status page and /health read the state directly

    def screen_result(self, cid, payload, folder):
        self.book.screen_result(cid, payload, folder)
        if self.c.writer is None or not self.loop:
            payload["spoken"] = False
            return
        if payload.get("state") == "done":
            text = payload.get("text") or ""
            line = ("I couldn't find any text." if not text.strip()
                    else "The screen says: " + speakable(text))
        else:
            line = "I couldn't read the screen. " + (payload.get("error") or "")
        payload["spoken"] = True
        self.loop.create_task(self.c.send("say", {"text": line.strip(), "interrupt": True}))

    async def read_screen(self):
        sess = receiver.current["sess"]
        if sess is None:
            await self.c.send("say", {"text": "The video link to EVO-X1 isn't connected yet. Try again in a moment.",
                                      "interrupt": True})
            return
        await self.c.send("say", {"text": "Hold still.", "interrupt": True})
        await sess.capture_when_ready(None, "voice")

    # ------------------------------------------------------------------ health
    def health(self, full):
        h = {"ok": True, "service": "glasses-bridge", "version": VERSION, "allowed": full}
        if not full:
            return h
        sess = receiver.current["sess"]
        age = round(time.time() - sess.last_frame, 1) if sess and sess.last_frame else None
        try:
            free = round(shutil.disk_usage(DATA).free / 1e9, 1)
        except OSError:
            free = None
        h.update(uptime_s=int(time.time() - STARTED),
                 phone={"media": sess is not None, "control": self.c.writer is not None},
                 video={"streaming": age is not None and age < 3, "last_frame_age_s": age},
                 modules={k: bool(v.get("endpoint")) for k, v in self.c.session.modules.items()},
                 phase=self.c.session.phase,
                 screen=receiver.SCREEN.get("state"),
                 checks={"ffmpeg": bool(receiver.find_ffmpeg()), "disk_free_gb": free},
                 jobs=len(self.book.jobs))
        return h

    # ------------------------------------------------------------------ HTTP
    async def handle(self, reader, writer):
        req = await wsproto.read_request(reader)
        if not req:
            writer.close()
            return
        method, path, headers = req
        p = path.split("?")[0]
        # Believed only when the connection is Tailscale's own serve proxy (ts_peer.py): any
        # other program on EVO-X1 can reach 127.0.0.1:8796 and write this header itself.
        login = receiver.login_of(writer, headers)
        ok = bool(login) and login in ALLOWED
        try:
            if p == "/health":
                return await http(writer, 200, "application/json", json.dumps(self.health(ok)))
            if not ok:
                log(f"refused {p} from login={login or '-'}")
                return await http(writer, 403, "text/plain", "This Tailscale login isn't allowed.\n")
            if p in ("/control", "/control/status.json", "/conductor"):
                return await self.c.route(reader, writer, method, path, headers, login)
            if p == "/jobs.json":
                limit = 50
                if "limit=" in path:
                    try:
                        limit = int(path.split("limit=")[1].split("&")[0])
                    except ValueError:
                        pass
                return await http(writer, 200, "application/json",
                                  json.dumps({"jobs": self.book.list(limit)}, ensure_ascii=False))
            if p.startswith("/jobs/"):
                parts = p.split("/")
                f = self.book.file(parts[2], parts[3]) if len(parts) == 4 else None
                if f is None:
                    return await http(writer, 404, "text/plain", "not found")
                ctype = "image/png" if f.suffix == ".png" else "image/jpeg"
                return await http(writer, 200, ctype, f.read_bytes())
            if p == "/logs.txt":
                return await http(writer, 200, "text/plain; charset=utf-8", "\n".join(logutil.tail(200)))
            await receiver.route(reader, writer, method, path, headers, login)
        except Exception as e:
            log(f"error on {p}: {e!r}")
            try:
                writer.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ upkeep
    async def upkeep(self):
        while True:
            try:
                await asyncio.get_running_loop().run_in_executor(None, self.retention)
            except Exception as e:
                log(f"upkeep failed: {e!r}")
            await asyncio.sleep(3600)

    def retention(self):
        keep_days = float(CONFIG.get("keep_days", 14))
        max_gb = float(CONFIG.get("max_data_gb", 20))
        live = receiver.current["sess"]
        live_dir = live.dir if live else None
        cutoff = time.time() - keep_days * 86400
        removed = 0
        folders = []
        for base in (receiver.DATA, conductor.DATA):
            if base.exists():
                folders += [d for d in base.iterdir() if d.is_dir() and d != live_dir]
        folders.sort(key=lambda d: d.stat().st_mtime)
        sizes = {d: sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) for d in folders}
        total = sum(sizes.values())
        for d in folders:
            if d.stat().st_mtime < cutoff or total > max_gb * 1e9:
                shutil.rmtree(d, ignore_errors=True)
                total -= sizes[d]
                removed += 1
        self.book.prune()
        if removed:
            log(f"upkeep: removed {removed} old session folders, {total / 1e9:.2f} GB kept")

    async def serve(self, host=HOST, port=PORT):
        self.loop = asyncio.get_running_loop()
        server = await asyncio.start_server(self.handle, host, port, limit=2 ** 20)
        self.port = server.sockets[0].getsockname()[1]
        self.loop.create_task(self.c.ticker())
        self.loop.create_task(self.upkeep())
        log(f"glasses-bridge {VERSION} on {host}:{self.port}; allowed logins: {len(ALLOWED)}; "
            f"modules: {', '.join(self.c.session.modules)}")
        return server


async def main():
    b = Bridge()
    server = await b.serve()
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except OSError as e:
        log(f"could not start: {e!r}")   # port in use: another copy runs; the task tries again later
        sys.exit(1)
