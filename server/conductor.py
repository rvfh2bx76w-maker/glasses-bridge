"""Glasses conductor for EVO-X1: the control plane between the glasses and the hub modules.

The phone keeps two links to EVO-X1:
  wss://.../glasses   media (video, photos)  -> receiver.py, port 8796 (unchanged)
  wss://.../control   commands and speech    -> this file,   port 8797

Phone -> conductor (JSON envelope {v, type, id, ts, payload}):
  hello  {app, version, capabilities{inputs, speech, voice_invocation, tts}}  (again later = capabilities update)
  input  {kind: capture|select|back|nav|button, press, direction}
  speech {text, final, seq, source}
  cmd    {name, arg}            wake, module, photo, done, cancel, go, yes, no, stop, repeat, status, help, later
  binary [kind=3][flags][pts i64 BE][JPEG]   a photo taken for the current job

Conductor -> phone:
  say {text, interrupt}   chime {name}   listen {mode: off|command|dictation, endpoint_ms}
  capture {action: photo}  stream {on}  state {...}  notify {title, body, only_if_background}

Modules are called over HTTP with the hub contract (job.submit / job.decision -> job.readback / job.status).
Standard library only. Listens on 127.0.0.1; publish on the tailnet with tailscale serve (never funnel).
"""
import asyncio, base64, json, os, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import wsproto, flow, router, logutil, ts_peer, makepart  # noqa: E402

ROOT = HERE.parent
DATA = logutil.data_dir() / "conductor"
DATA.mkdir(parents=True, exist_ok=True)


def load_json(name, default):
    p = HERE / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


CONF = load_json("conductor.json", {})
_cfg = Path(os.environ.get("GB_CONFIG") or (HERE / "config.json"))
RECEIVER_CONF = json.loads(_cfg.read_text(encoding="utf-8")) if _cfg.exists() else {}
HOST = CONF.get("host", "127.0.0.1")
PORT = int(os.environ.get("GB_CONDUCTOR_PORT", CONF.get("port", 8797)))
ALLOWED = {s.lower() for s in CONF.get("allowed_logins", RECEIVER_CONF.get("allowed_logins", []))}
# iPhone push when the app isn't connected: Mike's ntfy on EVO-X1 (relays to ntfy.sh for iOS).
# Subscribe to the topic once in the ntfy iPhone app. Set "ntfy": {} in conductor.json to turn it off.
NTFY = CONF.get("ntfy", {"url": os.environ.get("GB_NTFY_URL", "http://127.0.0.1:8781"), "topic": "glasses-bridge"}) or {}
LINK_SILENT = 45.0                     # no frame from the phone this long (it pings every 15 s) -> it's gone


def modules():
    mp = os.environ.get("GB_MODULES")
    m = json.loads(Path(mp).read_text(encoding="utf-8")) if mp else load_json("modules.json", {})
    m.pop("_doc", None)
    over = CONF.get("module_endpoints", {})       # local override, e.g. a test stub
    for k, v in over.items():
        if k in m:
            m[k]["endpoint"] = v
    return m


def log(msg):
    logutil.log("control", msg)


def envelope(type_, payload):
    return {"v": 1, "type": type_, "id": f"c{time.time_ns()}",
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "payload": payload}


class Conductor:
    def __init__(self):
        self.session = flow.Session(modules())
        self.writer = None
        self.photo_waiters = []      # request_photo() callers waiting for the next still
        self.phone = None            # hello payload
        self.history = []            # last 50 messages both ways, for the status page
        self.lock = asyncio.Lock()
        self.greeted = False
        self.observe = None          # bridge: fn(direction, type, payload) for the job book
        self.on_read_screen = None   # bridge: async fn() started by cmd read-screen
        self.welcome = None          # bridge: fn() -> payload for the welcome message
        self.adapters = {}           # module id -> adapter for modules without a one-call HTTP contract
        self.last_rx = 0.0           # when the phone last sent anything (a suspended iPhone goes silent, not closed)

    # ---------------------------------------------------------------- outbound
    async def dispatch(self):
        out, calls = self.session.flush()
        for m in out:
            await self.send(m["type"], m["payload"])
        for kind, module, payload in calls:
            asyncio.get_running_loop().create_task(self.run_call(kind, module, payload))

    async def send(self, type_, payload):
        self.note("out", type_, payload)
        if type_ in ("listen", "say"):
            log(f"{type_} {payload.get('mode') or repr(str(payload.get('text', ''))[:60])}")
        if type_ == "notify" and (self.writer is None or not payload.get("only_if_background", True)):
            await asyncio.get_running_loop().run_in_executor(None, push, payload)
        w = self.writer
        if w is None:
            return
        try:
            w.write(wsproto.frame(0x1, json.dumps(envelope(type_, payload)).encode()))
            await w.drain()
        except (ConnectionError, RuntimeError):
            self.writer = None

    async def request_photo(self, timeout):
        """Ask the phone for one still from the glasses and wait for it."""
        if self.writer is None:
            raise RuntimeError("The glasses app on the phone isn't connected, so no photo was taken.")
        if self.session.phase in ("capture", "choose"):   # its photos belong to that job
            raise RuntimeError("A glasses job is taking photos right now. Finish or cancel it, then ask again.")
        f = asyncio.get_running_loop().create_future()
        first = not self.photo_waiters
        self.photo_waiters.append(f)
        if first:
            await self.send("capture", {"action": "photo"})
        try:
            return await asyncio.wait_for(f, timeout)
        except asyncio.TimeoutError:
            raise RuntimeError("The glasses didn't send a photo in time. Check they are on and "
                               "connected in the Glasses Bridge app.") from None
        finally:
            if f in self.photo_waiters:
                self.photo_waiters.remove(f)

    def note(self, direction, type_, payload):
        brief = {k: v for k, v in payload.items() if k not in ("data_b64",)} if isinstance(payload, dict) else payload
        self.history.append({"t": time.strftime("%H:%M:%S"), "dir": direction, "type": type_, "p": brief})
        del self.history[:-60]
        if self.observe:
            try:
                self.observe(direction, type_, payload)
            except Exception as e:
                log(f"job book failed: {e!r}")

    # ---------------------------------------------------------------- module calls
    async def run_call(self, kind, module, payload):
        loop = asyncio.get_running_loop()
        mod = self.session.modules.get(module, {})
        if kind in ("voice_start", "voice_turn", "voice_poll", "voice_switch", "voice_end"):
            base = (mod.get("endpoint") or "").rstrip("/")
            if not base:
                ok, reply = False, {"error": "the Helios voice bridge endpoint isn't configured yet"}
            else:
                headers = await loop.run_in_executor(None, auth_headers, mod)
                if kind == "voice_poll":
                    key = payload.get("session_key") or ""
                    ok, reply = await loop.run_in_executor(None, get_json, f"{base}/poll?session_key={key}", 10, headers)
                else:
                    suffix = kind.split("_", 1)[1]
                    timeout = 180 if kind == "voice_turn" else 20
                    ok, reply = await loop.run_in_executor(None, post_json, f"{base}/{suffix}", payload, timeout, headers)
            if kind != "voice_poll" or (ok and (reply or {}).get("updates")):
                log(f"{module} {kind} -> ok={ok}")
            async with self.lock:
                self.session.on_voice_reply(kind, ok, reply)
                await self.dispatch()
            return
        if kind == "classify":
            try:
                res = await loop.run_in_executor(None, router.classify, module, mod.get("title", module),
                                                 payload["text"], payload["allowed"])
            except Exception as e:
                log(f"router failed: {e}")
                res = {"intent": "unknown"}
            async with self.lock:
                self.session.on_classified(res)
                await self.dispatch()
            return
        if kind == "submit":
            folder = DATA / time.strftime("%Y%m%d-%H%M%S")
            folder.mkdir(parents=True, exist_ok=True)
            photos = []
            for i, jpg in enumerate(payload["photos"], 1):
                name = f"glasses-{i:02d}.jpg"
                (folder / name).write_bytes(jpg)
                photos.append({"name": name, "data_b64": base64.b64encode(jpg).decode()})
            (folder / "transcript.txt").write_text(payload["transcript"], encoding="utf-8")
            body = {"photos": photos, "transcript": payload["transcript"], "hints": {"via": "glasses"}}
            if payload.get("job_id"):
                body["job_id"] = payload["job_id"]     # list-it answers a resend with the same job, not a second one
            msg_type = "job.submit"
        else:
            body, msg_type = payload, "job.decision"
            edits = payload.get("edits") or {}
            if edits.get("photos") and isinstance(edits["photos"][0], (bytes, bytearray)):
                folder = DATA / (time.strftime("%Y%m%d-%H%M%S") + "-retake")
                folder.mkdir(parents=True, exist_ok=True)
                enc = []
                for i, jpg in enumerate(edits["photos"], 1):
                    name = f"glasses-{i:02d}.jpg"
                    (folder / name).write_bytes(jpg)
                    enc.append({"name": name, "data_b64": base64.b64encode(jpg).decode()})
                body = {**payload, "edits": {**edits, "photos": enc}}
        log(f"{module} {msg_type} {'photos=%d' % len(body.get('photos', [])) if msg_type == 'job.submit' else body.get('decision')}")
        headers = await loop.run_in_executor(None, auth_headers, mod)
        adapter = self.adapter(module, mod, headers, loop)
        if adapter:
            ok, reply = await loop.run_in_executor(None, adapter.call, msg_type, body, 900)
        else:
            ok, reply = await loop.run_in_executor(None, post, mod.get("endpoint"), msg_type, body, 900, headers)
        log(f"{module} <- {reply.get('type') if ok else 'error'} "
            f"{(reply.get('payload') or {}).get('status') if ok else reply.get('error')}")
        if self.observe:
            try:
                self.observe("in", "module.reply", {"ok": ok, "reply": reply, "kind": kind})
            except Exception as e:
                log(f"job book failed: {e!r}")
        async with self.lock:
            self.session.on_job_result(kind, ok, reply)
            await self.dispatch()

    def adapter(self, module, mod, headers, loop):
        """make-a-part answers in steps (submit, then poll, then readback); its adapter hides that."""
        if mod.get("adapter") != "makepart":
            return None
        ad = self.adapters.get(module)
        if ad is None or ad.api.base != (mod.get("endpoint") or "").rstrip("/"):
            def later(reply, module=module):
                loop.call_soon_threadsafe(lambda: loop.create_task(self.on_module_event(module, reply)))
            ad = self.adapters[module] = makepart.Adapter(mod, headers, later=later)
        ad.api.headers = headers
        return ad

    async def on_module_event(self, module, reply):
        """A module reported later on its own (printing, plate not clear, finished)."""
        p = reply.get("payload") or {}
        log(f"{module} later <- {reply.get('type')} {p.get('status') or p.get('state')}")
        if self.observe:
            try:
                self.observe("in", "module.reply", {"ok": True, "reply": reply, "kind": "later"})
            except Exception as e:
                log(f"job book failed: {e!r}")
        async with self.lock:
            s = self.session
            if s.module == module and s.job_id == p.get("job_id") and s.phase in ("readback", "confirm_go", "failed"):
                s.on_job_result("decision", True, reply)
                await self.dispatch()
                return
        title = self.session.modules.get(module, {}).get("title", module)
        text = p.get("speech") or p.get("detail") or ""
        if not text:
            return
        if reply.get("type") == "job.readback":
            text += " Open it on the desk or your phone to answer."
        await self.send("say", {"text": text, "interrupt": False})
        await self.send("notify", {"title": title, "body": text[:200], "only_if_background": True})

    # ---------------------------------------------------------------- inbound
    async def on_text(self, data: bytes):
        try:
            msg = json.loads(data)
        except ValueError:
            return
        t, p = msg.get("type"), msg.get("payload") or {}
        s = self.session
        if t == "log":
            # The phone's own diagnostics (speech engine, mic, glasses link): into bridge.log, nowhere else.
            lines = p.get("lines") if isinstance(p, dict) else None
            for line in (lines if isinstance(lines, list) else [])[:50]:
                logutil.log("phone", str(line)[:300])
            return
        if t == "speech":
            text = str(p.get("text", ""))
            if s.is_echo(text):
                log(f"echo dropped ({'final' if p.get('final') else 'partial'}, {s.phase}): {text[:60]!r}")
                return
            if p.get("final"):
                log(f"heard ({s.phase}, {p.get('source') or 'glasses'}): {text[:60]!r}")
        elif t == "input":
            log(f"input {p.get('kind', '')} {p.get('press', '')} ({s.phase})")
        self.note("in", t, p)
        async with self.lock:
            if t == "hello" and self.welcome:
                await self.send("welcome", self.welcome())
            if t == "cmd" and str(p.get("name", "")).replace("_", "-") in ("read-screen", "readscreen") \
                    and self.on_read_screen:
                asyncio.get_running_loop().create_task(self.on_read_screen())
                return
            if t == "hello":
                self.phone = p
                if self.greeted:
                    s.capabilities = p.get("capabilities") or {}   # same link, just an update
                else:
                    self.greeted = True
                    s.on_hello(p.get("capabilities") or {})
            elif t == "input":
                s.on_input(p.get("kind", ""), p.get("press", ""), p.get("direction", ""))
            elif t == "speech":
                s.on_speech(p.get("text", ""), bool(p.get("final")), p.get("seq"))
            elif t == "cmd":
                s.on_cmd(p.get("name", ""), p.get("arg"))
            elif t == "ping":
                await self.send("pong", {})
            await self.dispatch()

    async def on_binary(self, data: bytes):
        if len(data) < 10 or data[0] != 3:
            return
        if self.photo_waiters:      # asked for by an AI app, so not part of any job
            for f in self.photo_waiters:
                if not f.done():
                    f.set_result(data[10:])
            self.photo_waiters = []
            return
        async with self.lock:
            took = self.session.on_photo(data[10:])
            if took and self.observe:
                try:
                    self.observe("in", "photo.jpeg", data[10:])
                except Exception as e:
                    log(f"job book failed: {e!r}")
            self.note("in", "photo", {"bytes": len(data) - 10, "used": took})
            await self.dispatch()

    async def ticker(self):
        while True:
            await asyncio.sleep(0.25)
            w = self.writer
            if w is not None and time.monotonic() - self.last_rx > LINK_SILENT:
                # iOS suspended the app (locked phone, app in background): the socket stays "open"
                # but nothing arrives. Drop it so the job is kept and alerts go by push instead.
                log("phone silent, dropping the link")
                try:
                    w.transport.abort()
                except Exception:
                    pass
            async with self.lock:
                self.session.tick()
                await self.dispatch()

    # ---------------------------------------------------------------- server
    async def route(self, reader, writer, method, path, headers, login):
        """Called by the bridge service for /control, /control/status.json and /conductor."""
        p = path.split("?")[0]
        if p == "/control" and headers.get("upgrade", "").lower() == "websocket":
            return await self.control(reader, writer, headers)
        if p == "/control/status.json":
            return await http(writer, 200, "application/json", json.dumps(self.status(), default=str))
        if p == "/conductor":
            return await http(writer, 200, "text/html; charset=utf-8", PAGE)
        return await http(writer, 404, "text/plain", "not found")

    async def handle(self, reader, writer):
        req = await wsproto.read_request(reader)
        if not req:
            writer.close(); return
        method, path, headers = req
        login = ts_peer.stream_login(writer, headers, CONF)
        if path.split("?")[0] == "/health":
            return await http(writer, 200, "application/json", json.dumps(self.health()))
        if ALLOWED and login not in ALLOWED:
            log(f"refused {path} from login={login or '-'}")
            return await http(writer, 403, "text/plain", "Not on the allowed Tailscale logins.")
        if path.split("?")[0] == "/control" and headers.get("upgrade", "").lower() == "websocket":
            return await self.control(reader, writer, headers)
        if path.split("?")[0] == "/status.json":
            return await http(writer, 200, "application/json", json.dumps(self.status(), default=str))
        if path.split("?")[0] == "/":
            return await http(writer, 200, "text/html; charset=utf-8", PAGE)
        return await http(writer, 404, "text/plain", "not found")

    async def control(self, reader, writer, headers):
        await wsproto.handshake(writer, headers)
        old, self.writer = self.writer, writer
        self.greeted = False
        if old is not None:
            try:
                old.write(wsproto.frame(0x8, b"")); old.close()
            except Exception:
                pass
        log("phone connected")
        self.last_rx = time.monotonic()
        try:
            while True:
                op, data = await reader_frame(reader)
                self.last_rx = time.monotonic()
                if op == 0x8:
                    break
                if op == 0x9:
                    writer.write(wsproto.frame(0xA, data)); await writer.drain(); continue
                if op == 0x1:
                    await self.on_text(data)
                elif op == 0x2:
                    await self.on_binary(data)
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            if self.writer is writer:
                self.writer = None
                async with self.lock:
                    log(f"phone disconnected ({self.session.phase})")
                    self.session.on_link_lost()
                    await self.dispatch()
            else:
                log("phone disconnected (replaced)")
            try:
                writer.close()
            except Exception:
                pass

    def health(self):
        return {"ok": True, "service": "glasses-conductor", "port": PORT, "phone": self.writer is not None,
                "phase": self.session.phase, "modules": {k: bool(v.get("endpoint")) for k, v in self.session.modules.items()}}

    def status(self):
        s = self.session
        return {**self.health(), "module": s.module, "photos": len(s.photos), "job_id": s.job_id,
                "readback": s.readback, "parked": bool(s.parked), "phone_hello": self.phone, "history": self.history[-40:]}


async def reader_frame(reader):
    return await wsproto.read_frame(reader)


async def http(writer, code, ctype, body):
    b = body.encode() if isinstance(body, str) else body
    reason = {200: "OK", 403: "Forbidden", 404: "Not Found"}.get(code, "OK")
    writer.write(f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(b)}\r\n"
                 f"Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + b)
    try:
        await writer.drain()
    finally:
        writer.close()


_SECRETS = {}   # vault name -> (value, fetched_at); never logged


def vault_secret(name):
    """A secret from Mike's tailnet vault (secrets-vault-client), cached 10 minutes. Never logged."""
    hit = _SECRETS.get(name)
    if hit and time.time() - hit[1] < 600:
        return hit[0]
    client = Path(os.environ.get("GB_VAULT_CLIENT") or (Path.home() / "Tools" / "secrets-vault-client"))
    try:
        if str(client) not in sys.path:
            sys.path.insert(0, str(client))
        import tailnet_vault  # noqa: E402
        val = (tailnet_vault.get_secret(name) or "").strip()
    except Exception as e:
        log(f"vault lookup for {name} failed: {type(e).__name__}")
        val = ""
    if val:
        _SECRETS[name] = (val, time.time())
    return val


def auth_headers(mod):
    """Module auth from modules.json, e.g. {"bearer_vault": "SPG_API_TOKEN"}. Secrets come only from the vault."""
    name = (mod.get("auth") or {}).get("bearer_vault")
    if not name:
        return {}
    tok = vault_secret(name)
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def post(endpoint, type_, payload, timeout=900, headers=None):
    if not endpoint:
        return False, {"error": "that module isn't connected yet"}
    req = urllib.request.Request(endpoint, data=json.dumps(envelope(type_, payload)).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        return False, {"error": f"it answered {e.code}: {detail}"}
    except Exception as e:
        return False, {"error": f"it could not be reached ({type(e).__name__})"}


def post_json(url, payload, timeout=30, headers=None):
    """Plain JSON POST (used by the Helios live voice middle layer)."""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        return False, {"error": f"it answered {e.code}: {detail}"}
    except Exception as e:
        return False, {"error": f"it could not be reached ({type(e).__name__})"}


def get_json(url, timeout=10, headers=None):
    """Plain JSON GET (used to poll the Helios live voice middle layer)."""
    req = urllib.request.Request(url, headers=dict(headers or {}), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        return False, {"error": f"it answered {e.code}: {detail}"}
    except Exception as e:
        return False, {"error": f"it could not be reached ({type(e).__name__})"}


def push(payload):
    """iPhone notification through Mike's ntfy server when the app is not connected (optional)."""
    if not NTFY.get("url") or not NTFY.get("topic"):
        return
    try:
        req = urllib.request.Request(NTFY["url"].rstrip("/") + "/" + NTFY["topic"],
                                     data=(payload.get("body") or "").encode(),
                                     headers={"Title": payload.get("title", "Glasses")})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        log(f"ntfy failed: {type(e).__name__}")


PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Glasses conductor</title><style>body{font:15px system-ui;margin:16px;background:#111;color:#eee}
td{padding:2px 8px;vertical-align:top}.in{color:#8cf}.out{color:#fc8}</style>
<h2>Glasses conductor</h2><div id=s></div><table id=h></table><script>
async function r(){const j=await (await fetch('/control/status.json')).json();
s.textContent=`phone ${j.phone?'connected':'not connected'} | phase ${j.phase} | module ${j.module||'-'} | photos ${j.photos} | job ${j.job_id||'-'}`;
h.innerHTML=j.history.slice().reverse().map(e=>`<tr class=${e.dir}><td>${e.t}<td>${e.dir}<td>${e.type}<td>${JSON.stringify(e.p).slice(0,220).replace(/</g,'&lt;')}`).join('')}
r();setInterval(r,1500)</script>"""


async def main():
    c = Conductor()
    server = await asyncio.start_server(c.handle, HOST, PORT, limit=2 ** 20)
    log(f"glasses conductor on {HOST}:{PORT}, modules: {', '.join(c.session.modules)}")
    asyncio.get_running_loop().create_task(c.ticker())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
