"""Glasses Bridge service for EVO-X1: one process, one port, one log.

  wss://HOST/glasses   media from the phone (video, photos, Read screen)   receiver.py
  wss://HOST/control   commands and speech (wake, buttons, list-it, ...)   conductor.py + flow.py
  wss://HOST/live      Gemini Live voice (mic and camera in, voice and tools out)   gemini_live.py
  GET  /health         is it up (anyone); full detail for allowed logins
  GET  /jobs.json      the job history (jobs.py);  /jobs/<id>/<file>  job pictures
  GET  /               live page (picture, Read screen);  /conductor  control traffic
  GET  /logs.txt       newest lines of data/bridge.log
  GET  /desk/state.json, POST /desk/cmd   the SPG Glasses tab (desk.py)
  GET  /manifest.webmanifest, /static/*.png   home-screen web app (anyone; no data in them)
  GET  /assistant.json, POST /assistant/turn, /assistant/use   any-AI answers (assistant.py)
  GET  /wakeword.json, /wakeword/<model>.tflite   wake-word models for the phone (data/wakeword)
  POST /captures                                  a new phone photo or screenshot for List It
  GET  /captures.json                             where captures go, and how many arrived today

Listens on 127.0.0.1:8796 (config.json). `tailscale serve` publishes that port on the
tailnet and adds the caller's Tailscale login, which must be in allowed_logins.
Standard library plus numpy/Pillow (Read screen only). Start: pythonw bridge.py
"""
import asyncio, base64, hashlib, json, os, re, shutil, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import logutil, wsproto, receiver, conductor, jobs, desk, gemini_live, assistant, glasses_mcp, chat_list, ai_chats  # noqa: E402

VERSION = "0.9.0"
CONFIG = receiver.CONFIG
HOST = os.environ.get("GB_HOST", CONFIG.get("host", "127.0.0.1"))
PORT = int(os.environ.get("GB_PORT", CONFIG.get("port", 8796)))
ALLOWED = receiver.ALLOWED
ASSIST_MAX_BODY = 8 * 1024 * 1024      # a ~15 s voice clip plus a glasses photo, as base64
CAPTURE_MAX_BODY = 40 * 1024 * 1024    # one full-size phone photo or screenshot
DATA = logutil.data_dir()
STARTED = time.time()
DESK_ORIGINS = desk.origins(CONFIG)


def log(msg):
    logutil.log("bridge", msg)


STATIC = HERE / "static"
MANIFEST = json.dumps({
    "name": "Glasses Bridge", "short_name": "Glasses",
    "description": "Live picture, Read screen and jobs from the Meta glasses on EVO-X1",
    "start_url": "/", "scope": "/", "display": "standalone",
    "background_color": "#111827", "theme_color": "#111827",
    "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
              {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
              {"src": "/static/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"}]})
STATIC_FILES = {"/static/" + f: f for f in ("icon-192.png", "icon-512.png", "apple-touch-icon.png")}
STATIC_FILES["/apple-touch-icon.png"] = "apple-touch-icon.png"   # iOS asks for this path on its own


def speakable(text, limit=420):
    """Trim screen text to something sensible to hear; the full text is in the app."""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0]
    return cut + ". That's the start. The full text is on your phone."


async def http(writer, code, ctype, body, extra=None):
    b = body.encode() if isinstance(body, str) else body
    reason = {200: "OK", 204: "No Content", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
              405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large",
              502: "Bad Gateway"}.get(code, "OK")
    more = "".join(f"{k}: {v}\r\n" for k, v in (extra or {}).items())
    try:
        writer.write(f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(b)}\r\n"
                     f"Cache-Control: no-store\r\n{more}Connection: close\r\n\r\n".encode() + b)
        await writer.drain()
    except (ConnectionError, RuntimeError):
        pass
    finally:
        writer.close()


async def read_body(reader, headers, limit, timeout=10):
    """The request body, or None when it is bigger than limit."""
    try:
        n = int(headers.get("content-length") or 0)
    except ValueError:
        n = 0
    if n > limit:
        return None
    if n <= 0:
        return b""
    return await asyncio.wait_for(reader.readexactly(n), timeout)


# ---------------------------------------------------------------------- phone captures for List It
# New phone photos and screenshots land as loose files in List It's inbox folder on Google Drive
# (models.json "captures": {"dir": ...}); List It groups loose files into items by time and moves
# what it used to Done/. A local index of hashes stops a file being written twice, even after
# List It has moved it away.
def captures_dir():
    try:
        import router
        d = (router.config().get("captures") or {}).get("dir") or ""
    except Exception:
        d = ""
    p = Path(d) if d else None
    if p is not None and p.is_absolute() and p.parent.is_dir():
        return p
    return DATA / "captures"


def _capture_index():
    f = DATA / "captures_index.json"
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_capture(body, kind, taken_ms):
    """-> (relative file name, duplicate?) or raises ValueError for a body that isn't a JPEG or PNG."""
    if body[:3] == b"\xff\xd8\xff":
        ext = ".jpg"
    elif body[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    else:
        raise ValueError("not a JPEG or PNG")
    kind = kind if kind in ("photo", "screenshot") else "photo"
    digest = hashlib.sha256(body).hexdigest()
    index = _capture_index()
    if digest in index:
        return index[digest]["file"], True
    try:
        t = time.localtime(int(taken_ms) / 1000) if taken_ms else time.localtime()
    except (ValueError, OverflowError, OSError):
        t = time.localtime()
    name = f"{time.strftime('%Y%m%d-%H%M%S', t)}_{kind}_{digest[:8]}{ext}"
    d = captures_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = DATA / f".capture-{digest[:16]}.part"      # written locally, then moved in whole
    tmp.write_bytes(body)
    shutil.move(str(tmp), str(d / name))
    index[digest] = {"file": name, "kind": kind, "bytes": len(body), "at": int(time.time())}
    f = DATA / "captures_index.json"
    f.with_suffix(".tmp").write_text(json.dumps(index), encoding="utf-8")
    f.with_suffix(".tmp").replace(f)
    return name, False


def captures_info():
    index = _capture_index()
    day = time.strftime("%Y%m%d")
    return {"dir": str(captures_dir()), "folder": captures_dir().name,
            "today": sum(1 for v in index.values() if v["file"].startswith(day)), "total": len(index)}


def wakeword_config():
    try:
        import router
        return router.config().get("wakeword") or {}
    except Exception:
        return {}


def wakeword_file(name):
    """A wake-word model the phone may download: listed in models.json and present in data/wakeword."""
    cfg = wakeword_config()
    allowed = set(cfg.get("features") or []) | {cfg.get("model")}
    if name not in allowed or not re.fullmatch(r"[A-Za-z0-9._-]+\.tflite", name or ""):
        return None
    f = DATA / "wakeword" / name
    return f if f.is_file() else None


def wakeword_info():
    """What the phone needs to listen for the wake word: the phrase, threshold and model files (with hashes)."""
    cfg = wakeword_config()
    files = []
    for name in list(cfg.get("features") or []) + [cfg.get("model")]:
        f = wakeword_file(name) if name else None
        if f is None:
            return {"ready": False, "phrase": cfg.get("phrase", ""), "why": f"{name or 'model'} is missing on EVO-X1"}
        files.append({"name": name, "size": f.stat().st_size,
                      "sha256": hashlib.sha256(f.read_bytes()).hexdigest()})
    return {"ready": True, "phrase": cfg.get("phrase", ""), "threshold": float(cfg.get("threshold", 0.5)),
            "model": cfg.get("model"), "features": cfg.get("features"), "files": files}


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
        self.live = gemini_live.LiveBridge(self)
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
                "features": ["jobs", "say", "read-screen", "health", "welcome", "live"]}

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
                 jobs=len(self.book.jobs),
                 live={"active": self.live.active})
        return h

    # ------------------------------------------------------------------ HTTP
    async def handle(self, reader, writer):
        req = await wsproto.read_request(reader)
        if not req:
            writer.close()
            return
        method, path, headers = req
        p = path.split("?")[0]
        cors = desk.cors_headers(headers.get("origin"), DESK_ORIGINS)
        if method == "OPTIONS":   # a browser's preflight; it never carries a login, so answer it here
            return await http(writer, 204 if cors else 403, "text/plain", "", cors)
        # Believed only when the connection is Tailscale's own serve proxy (ts_peer.py): any
        # other program on EVO-X1 can reach 127.0.0.1:8796 and write this header itself.
        login = receiver.login_of(writer, headers)
        ok = bool(login) and login in ALLOWED
        try:
            if p == "/health":
                return await http(writer, 200, "application/json", json.dumps(self.health(ok)))
            # The home-screen icon and manifest carry no data, and the phone may fetch them
            # without the login header, so they are served to anyone.
            if p == "/manifest.webmanifest":
                return await http(writer, 200, "application/manifest+json", MANIFEST)
            if p in STATIC_FILES:
                return await http(writer, 200, "image/png", (STATIC / STATIC_FILES[p]).read_bytes())
            if not ok:
                log(f"refused {p} from login={login or '-'}")
                return await http(writer, 403, "text/plain", "This Tailscale login isn't allowed.\n")
            if p == "/live":
                if headers.get("upgrade", "").lower() != "websocket":
                    return await http(writer, 400, "text/plain", "Use a WebSocket upgrade for /live.\n")
                return await self.live.handle(reader, writer, headers, login)
            if p == "/desk/state.json":
                return await http(writer, 200, "application/json",
                                  json.dumps(self.desk_state(), ensure_ascii=False, default=str), cors)
            if p == "/desk/cmd":
                return await self.desk_cmd(reader, writer, method, headers, login, cors)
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
                                  json.dumps({"jobs": self.book.list(limit)}, ensure_ascii=False), cors)
            if p.startswith("/jobs/"):
                parts = p.split("/")
                f = self.book.file(parts[2], parts[3]) if len(parts) == 4 else None
                if f is None:
                    return await http(writer, 404, "text/plain", "not found")
                ctype = "image/png" if f.suffix == ".png" else "image/jpeg"
                return await http(writer, 200, ctype, f.read_bytes(), cors)
            if p == "/chats.json":
                return await http(writer, 200, "application/json",
                                  json.dumps(chat_list.listing(DATA / "chats.json"), ensure_ascii=False), cors)
            if p == "/ai/chats" or p.startswith("/ai/chats/"):
                return await self.ai_chats_http(reader, writer, method, path, headers, cors)
            if p == "/chats/touch":
                if method != "POST" or headers.get("origin"):     # hooks only, never a web page
                    return await http(writer, 405, "text/plain", "Use POST.\n")
                try:
                    body = json.loads(await read_body(reader, headers, 4096) or b"")
                    done = chat_list.touch(DATA / "chats.json", body)
                except ValueError:
                    done = False
                return await http(writer, 200 if done else 400, "application/json", json.dumps({"ok": done}))
            if p == "/assistant.json":
                return await http(writer, 200, "application/json", json.dumps(assistant.choices()), cors)
            if p in ("/assistant/turn", "/assistant/use"):
                return await self.assistant_http(reader, writer, method, p, headers, cors)
            if p == "/captures.json":
                return await http(writer, 200, "application/json", json.dumps(captures_info()))
            if p == "/captures":
                return await self.capture_http(reader, writer, method, headers)
            if p == "/wakeword.json":
                return await http(writer, 200, "application/json", json.dumps(wakeword_info()))
            if p.startswith("/wakeword/"):
                f = wakeword_file(p[len("/wakeword/"):])
                if f is None:
                    return await http(writer, 404, "text/plain", "not found")
                return await http(writer, 200, "application/octet-stream", f.read_bytes())
            if p == "/logs.txt":
                return await http(writer, 200, "text/plain; charset=utf-8", "\n".join(logutil.tail(200)))
            await receiver.route(reader, writer, method, path, headers, login)
        except Exception as e:
            log(f"error on {p}: {e!r}")
            try:
                writer.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ phone captures
    async def capture_http(self, reader, writer, method, headers):
        """POST /captures, body = the JPEG or PNG, X-Capture-Kind: photo|screenshot, X-Capture-Taken: ms."""
        def reply(code, body):
            return http(writer, code, "application/json", json.dumps(body))
        if method != "POST":
            return await reply(405, {"error": "Use POST."})
        try:
            body = await read_body(reader, headers, CAPTURE_MAX_BODY, timeout=120)
        except asyncio.TimeoutError:
            return await reply(400, {"error": "The upload stopped part way."})
        if body is None:
            return await reply(413, {"error": "That picture is too big."})
        try:
            name, dup = await asyncio.get_running_loop().run_in_executor(
                None, lambda: save_capture(body, headers.get("x-capture-kind", ""), headers.get("x-capture-taken", "")))
        except ValueError as e:
            return await reply(400, {"error": str(e)})
        except OSError as e:
            log(f"capture not saved: {e!r}")
            return await reply(409, {"error": "EVO-X1 couldn't save it to the inbox folder."})
        if not dup:
            log(f"capture saved: {name} ({len(body)} bytes)")
        return await reply(200, {"ok": True, "file": name, "duplicate": dup, **captures_info()})

    # ------------------------------------------------------------------ any-AI answers
    async def assistant_http(self, reader, writer, method, p, headers, cors):
        """POST /assistant/turn {text? | audio_wav_b64?, photo_b64?} and POST /assistant/use {name}."""
        def reply(code, body):
            return http(writer, code, "application/json", json.dumps(body, ensure_ascii=False), cors)
        if method != "POST":
            return await reply(405, {"error": "Use POST."})
        body = await read_body(reader, headers, ASSIST_MAX_BODY)
        if body is None:
            return await reply(413, {"error": "That clip or photo is too big."})
        try:
            msg = json.loads(body or b"{}")
            if not isinstance(msg, dict):
                raise ValueError
        except ValueError:
            return await reply(400, {"error": "Send JSON."})
        if p == "/assistant/use":
            if not assistant.set_current(str(msg.get("name") or "")):
                return await reply(400, {"error": "No AI by that name.", **assistant.choices()})
            return await reply(200, assistant.choices())
        try:
            wav = base64.b64decode(msg["audio_wav_b64"]) if msg.get("audio_wav_b64") else None
            jpeg = base64.b64decode(msg["photo_b64"]) if msg.get("photo_b64") else None
        except (ValueError, TypeError):
            return await reply(400, {"error": "Bad base64."})
        if jpeg is None and msg.get("take_photo"):
            try:
                jpeg = await self.c.request_photo(15)
            except RuntimeError as e:
                return await reply(409, {"error": str(e)})
        chat_id = str(msg.get("chat_id") or "").strip() or None
        project = str(msg.get("project") or "").strip()
        force_asst = str(msg.get("assistant") or "").strip().lower() or None
        out = await asyncio.get_running_loop().run_in_executor(
            None, lambda: assistant.turn(str(msg.get("text") or ""), wav, jpeg,
                                         chat_id=chat_id, project=project, force_assistant=force_asst))
        return await reply(200, out)

    # ------------------------------------------------------------------ AI hub (saved + live chats)
    async def ai_chats_http(self, reader, writer, method, full_path, headers, cors):
        """Unified AI chats & projects API for the phone AI screen and follow-ups."""
        import urllib.parse
        parsed = urllib.parse.urlsplit(full_path)
        p = parsed.path.rstrip("/")
        qs = urllib.parse.parse_qs(parsed.query)

        def reply(code, body):
            return http(writer, code, "application/json", json.dumps(body, ensure_ascii=False), cors)

        loop = asyncio.get_running_loop()
        if p == "/ai/chats":
            if method == "GET":
                pf = (qs.get("project") or [""])[0] or None
                af = (qs.get("app") or [""])[0] or None
                include_helios = (qs.get("helios") or ["1"])[0] != "0"
                feed = await loop.run_in_executor(
                    None, lambda: ai_chats.unified_feed(
                        DATA / "chats.json", include_helios=include_helios,
                        project_filter=pf, app_filter=af))
                feed["assistants"] = assistant.choices()
                return await reply(200, feed)
            if method == "POST":
                body = await read_body(reader, headers, 32768)
                if body is None:
                    return await reply(413, {"error": "Too large."})
                try:
                    msg = json.loads(body or b"{}")
                    if not isinstance(msg, dict):
                        raise ValueError
                except ValueError:
                    return await reply(400, {"error": "Send JSON."})
                asst = str(msg.get("assistant") or msg.get("app") or "gemini").strip().lower()
                title = str(msg.get("title") or "").strip()
                project = str(msg.get("project") or msg.get("project_id") or "").strip()
                if asst == "antigravity":
                    try:
                        created = await loop.run_in_executor(
                            None, lambda: ai_chats.create_helios_chat(project=project or None, title=title or None))
                        return await reply(200, created)
                    except Exception as e:
                        return await reply(502, {"error": f"Could not create Antigravity chat: {type(e).__name__}"})
                created = await loop.run_in_executor(
                    None, lambda: ai_chats.create_chat(asst, title=title, project=project, app=asst))
                return await reply(200, created)
            return await reply(405, {"error": "Use GET or POST."})

        parts = p.split("/")  # ["", "ai", "chats", source, cid, ...]
        if len(parts) == 7 and parts[3] == "glasses" and parts[5] == "photo" and method == "GET":
            f = ai_chats.photo_file(parts[4], parts[6])
            if f is None:
                return await http(writer, 404, "text/plain", "not found", cors)
            ctype = "image/png" if f.suffix == ".png" else "image/jpeg"
            return await http(writer, 200, ctype, f.read_bytes(), cors)

        if len(parts) == 5 and method == "GET":
            source, cid = parts[3], parts[4]
            if source == "glasses":
                chat = await loop.run_in_executor(None, lambda: ai_chats.get_saved_chat(cid))
                return await (reply(200, chat) if chat else reply(404, {"error": "Chat not found."}))
            if source == "antigravity":
                try:
                    chat = await loop.run_in_executor(None, lambda: ai_chats.fetch_helios_history(cid))
                except Exception as e:
                    return await reply(502, {"error": f"Could not reach Antigravity on Helios: {type(e).__name__}"})
                return await (reply(200, chat) if chat else reply(404, {"error": "Chat not found."}))
            return await reply(404, {"error": "Unknown chat source."})

        if len(parts) == 6 and parts[5] == "reply" and method == "POST":
            source, cid = parts[3], parts[4]
            body = await read_body(reader, headers, ASSIST_MAX_BODY)
            if body is None:
                return await reply(413, {"error": "That clip or photo is too big."})
            try:
                msg = json.loads(body or b"{}")
                if not isinstance(msg, dict):
                    raise ValueError
            except ValueError:
                return await reply(400, {"error": "Send JSON."})
            try:
                wav = base64.b64decode(msg["audio_wav_b64"]) if msg.get("audio_wav_b64") else None
                jpeg = base64.b64decode(msg["photo_b64"]) if msg.get("photo_b64") else None
            except (ValueError, TypeError):
                return await reply(400, {"error": "Bad base64."})
            if jpeg is None and msg.get("take_photo"):
                try:
                    jpeg = await self.c.request_photo(15)
                except RuntimeError as e:
                    return await reply(409, {"error": str(e)})
            text = str(msg.get("text") or "").strip()
            if not text and wav:
                try:
                    text = await loop.run_in_executor(None, lambda: assistant.transcribe(wav))
                except Exception:
                    return await reply(200, {"heard": "", "error": "I couldn't hear that. Try again."})
            if not text:
                return await reply(400, {"error": "Send text or voice."})
            if source == "antigravity":
                res = await loop.run_in_executor(
                    None, lambda: ai_chats.send_to_helios(text, conversation_id=cid, jpeg=jpeg))
                res["heard"] = text
                return await reply(200, res)
            if source == "glasses":
                existing = await loop.run_in_executor(None, lambda: ai_chats.get_saved_chat(cid))
                if not existing:
                    return await reply(404, {"error": "Chat not found."})
                asst = str(msg.get("assistant") or existing.get("assistant") or "").strip().lower() or None
                out = await loop.run_in_executor(
                    None, lambda: assistant.answer(text, jpeg=jpeg, name=asst, chat_id=cid,
                                                   project=existing.get("project", "")))
                out["heard"] = text
                return await reply(200, out)
            return await reply(404, {"error": "Unknown chat source."})

        return await reply(404, {"error": "Not found."})

    # ------------------------------------------------------------------ desk (SPG Glasses tab)
    def desk_summary(self):
        s = self.c.session
        return {"service": "glasses-bridge", "version": VERSION,
                "phone": {"control": self.c.writer is not None, "media": receiver.current["sess"] is not None},
                "phase": s.phase, "module": s.module, "waiting": self.book.needs()}

    async def summary_loop(self, every=2.0, refresh=20.0):
        """Keep data/desk_summary.json current for SPG's Home ("Needs you" and the Glasses tile),
        which reads the file on EVO-X1 instead of calling the bridge. "at" says it is fresh."""
        last, wrote = None, 0.0
        path = DATA / "desk_summary.json"
        while True:
            try:
                cur = self.desk_summary()
                if cur != last or time.time() - wrote > refresh:
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(json.dumps({**cur, "at": time.time()}, ensure_ascii=False, default=str),
                                   encoding="utf-8")
                    tmp.replace(path)
                    last, wrote = cur, time.time()
            except Exception as e:
                log(f"desk summary failed: {e!r}")
            await asyncio.sleep(every)

    def desk_state(self, limit=20):
        s = self.c.session
        sess = receiver.current["sess"]
        age = round(time.time() - sess.last_frame, 1) if sess and sess.last_frame else None
        hello = self.c.phone or {}
        caps = hello.get("capabilities") or {}
        return {"version": VERSION, "at": time.time(),
                "phone": {"control": self.c.writer is not None, "media": sess is not None,
                          "app_version": hello.get("version"), "signing_expires": caps.get("signing_expires")},
                "video": {"streaming": age is not None and age < 3, "last_frame_age_s": age},
                "phase": s.phase, "module": s.module, "photos": len(s.photos),
                "readback": s.readback, "parked": bool(s.parked), "last_said": s.last_said,
                "current": self.book.current, "waiting": self.book.needs(),
                "modules": self.welcome()["modules"],
                "screen": {k: receiver.SCREEN.get(k) for k in ("state", "id", "text", "error")},
                "jobs": self.book.list(limit)}

    async def desk_cmd(self, reader, writer, method, headers, login, cors):
        def answer(code, **body):
            return http(writer, code, "application/json", json.dumps(body, ensure_ascii=False, default=str), cors)
        if method != "POST":
            return await answer(405, ok=False, error="Use POST.")
        if headers.get("origin") and not cors:
            log(f"desk: refused a command from origin {headers.get('origin')[:80]}")
            return await answer(403, ok=False, error="This page can't send commands to the glasses.")
        body = await read_body(reader, headers, desk.MAX_BODY)
        if body is None:
            return await answer(413, ok=False, error="That's too much for one command.")
        try:
            kind, value = desk.parse(body, self.c.session.modules)
        except ValueError as e:
            return await answer(400, ok=False, error=str(e))
        if kind == "say":
            if self.c.writer is None:
                return await answer(409, ok=False, error="The phone isn't connected, so the glasses can't speak.")
            await self.c.send("say", {"text": value, "interrupt": True})
        elif kind == "read-screen":
            if receiver.current["sess"] is None:
                return await answer(409, ok=False, error="The video link isn't connected. Start video on the phone first.")
            asyncio.get_running_loop().create_task(self.read_screen())
        else:
            await self.c.on_text(json.dumps(value).encode())
        log(f"desk {kind} {json.dumps(value)[:120] if value else ''} from {login}")
        s = self.c.session
        return await answer(200, ok=True, phase=s.phase, module=s.module, readback=s.readback,
                            last_said=s.last_said)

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

    def glasses_mcp(self):
        """The connector for AI apps, or None until data/mcp_token has been made."""
        token = glasses_mcp.read_token(DATA / "mcp_token")
        if not token:
            return None
        keep = DATA / "mcp_photos"
        return glasses_mcp.GlassesMcp(
            token, lambda: self.c.request_photo(glasses_mcp.PHOTO_WAIT_S),
            lambda: [(keep, "*.jpg"), (captures_dir(), "*"), (receiver.DATA, "*/photos/*.jpg")],
            keep, VERSION, log)

    async def serve(self, host=HOST, port=PORT):
        self.loop = asyncio.get_running_loop()
        mcp = self.glasses_mcp()
        if mcp:
            try:
                self.mcp_server = await mcp.serve()
                log(f"glasses connector on 127.0.0.1:{glasses_mcp.PORT}")
            except OSError as e:
                log(f"glasses connector not started: {e!r}")
        server = await asyncio.start_server(self.handle, host, port, limit=2 ** 20)
        self.port = server.sockets[0].getsockname()[1]
        self.loop.create_task(self.c.ticker())
        self.loop.create_task(self.upkeep())
        self.loop.create_task(self.summary_loop(0.5 if os.environ.get("GB_FAST") else 2.0))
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
