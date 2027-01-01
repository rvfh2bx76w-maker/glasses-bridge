"""piglass: the DIY glasses' own program, on the Raspberry Pi Zero 2 W in the frame.

It gives the phone app one WebSocket (ws://<pi>:8799/link) to the glasses' camera and
one-eye display. The phone does everything else (speech, Tailscale, the bridge on EVO-X1).
Protocol: docs/PI_LINK.md. Standard library plus Pillow (and Picamera2 on the Pi).

    python3 piglass.py                      # on the Pi: Camera Module 3 + /dev/fb0
    python3 piglass.py --fake --port 8799   # anywhere: test camera, PNG display in ./frames
"""
import argparse, asyncio, hashlib, json, os, secrets, struct, sys, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wsproto                                    # vendored copy of server/wsproto.py
import display as disp
import camera as cam

VERSION = "0.1.0"
KIND_PHOTO, KIND_PREVIEW = 3, 4
DEFAULTS = {
    "bind": "0.0.0.0", "port": 8799,
    "pair_window_s": 600,          # after start, pairing is open this long (always open if none paired)
    "flip": "h",                   # the 45-degree half-mirror mirrors left-right
    "margin": 48,
    "ping_s": 15, "idle_drop_s": 45,
    "preview_max_fps": 5.0,
    "devices": [],                 # paired phones: {name, token_sha256, paired_at}
}


def now_ms():
    return int(time.time() * 1000)


def envelope(type_, payload=None, id_=None):
    return json.dumps({"v": 1, "type": type_, "id": id_ or str(uuid.uuid4()), "ts": now_ms(),
                       "payload": payload or {}})


def binary(kind, payload, flags=0, pts_us=None):
    return struct.pack(">BBq", kind, flags, int(pts_us if pts_us is not None else time.time() * 1e6)) + payload


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Config:
    def __init__(self, path):
        self.path = Path(path)
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.data = {**DEFAULTS, **data}

    def __getitem__(self, k):
        return self.data[k]

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)


class Link:
    """One phone connection."""

    def __init__(self, reader, writer):
        self.r, self.w = reader, writer
        self.lock = asyncio.Lock()
        self.closed = False
        self.last_rx = time.monotonic()
        self.name = "?"

    async def send_raw(self, op, data):
        if self.closed:
            return
        async with self.lock:
            try:
                self.w.write(wsproto.frame(op, data))
                await self.w.drain()
            except (ConnectionError, RuntimeError):
                self.closed = True

    async def text(self, type_, payload=None, id_=None):
        await self.send_raw(0x1, envelope(type_, payload, id_).encode())

    async def bin(self, data):
        await self.send_raw(0x2, data)

    async def close(self, code=1000, reason=""):
        if not self.closed:
            await self.send_raw(0x8, struct.pack(">H", code) + reason.encode()[:100])
            self.closed = True
        try:
            self.w.close()
        except Exception:
            pass


class Glasses:
    def __init__(self, config, camera, screen, log=print):
        self.cfg = config
        self.camera = camera
        self.screen = screen
        self.log = log
        self.started = time.monotonic()
        self.pair_code = f"{secrets.randbelow(10**6):06d}"
        self.pair_fails = 0
        self.link = None
        self.preview_task = None
        self.preview_fps = 0.0
        self.preview_opts = {}
        self.cam_lock = asyncio.Lock()
        self.card_task = None
        self.server = None

    # ---------------------------------------------------------------- pairing
    def pairing_open(self):
        if self.pair_fails >= 5:
            return False
        return not self.cfg["devices"] or time.monotonic() - self.started < self.cfg["pair_window_s"]

    def known_token(self, token):
        h = sha(token or "")
        return next((d for d in self.cfg["devices"] if secrets.compare_digest(d["token_sha256"], h)), None)

    def show(self, card):
        try:
            self.screen.show(disp.render(card, self.screen.size, self.cfg["flip"], self.cfg["margin"]))
        except Exception as e:                              # the link must outlive a display fault
            self.screen.ok = False
            self.log(f"display error: {e!r}")

    def idle_card(self):
        if self.link:
            return {"mode": "clear"}
        if self.pairing_open():
            return {"mode": "card", "title": "Pair code", "lines": [self.pair_code, "Enter it in Glasses Bridge"]}
        return {"mode": "status", "lines": ["Waiting for the phone"]}

    # ---------------------------------------------------------------- server
    async def start(self, host=None, port=None):
        self.server = await asyncio.start_server(self.handle, host or self.cfg["bind"], port or self.cfg["port"])
        self.show(self.idle_card())
        self.log(f"piglass {VERSION} on {self.port()}; pair code {self.pair_code}" if self.pairing_open()
                 else f"piglass {VERSION} on {self.port()}")
        return self.server

    def port(self):
        return self.server.sockets[0].getsockname()[1]

    async def handle(self, reader, writer):
        req = await wsproto.read_request(reader)
        if not req:
            writer.close()
            return
        method, path, headers = req
        if path.split("?")[0] == "/health":
            body = json.dumps(self.health()).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            await writer.drain()
            writer.close()
            return
        if path.split("?")[0] != "/link" or headers.get("upgrade", "").lower() != "websocket":
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        await wsproto.handshake(writer, headers)
        link = Link(reader, writer)
        bearer = headers.get("authorization", "")
        pre_token = bearer[7:].strip() if bearer.lower().startswith("bearer ") else None
        await self.run_link(link, pre_token)

    def health(self):
        return {"ok": True, "service": "piglass", "version": VERSION, "phone": bool(self.link),
                "camera_ok": getattr(self.camera, "ok", False), "display_ok": getattr(self.screen, "ok", False),
                "pairing": self.pairing_open()}

    async def run_link(self, link, pre_token):
        authed = False
        pinger = asyncio.create_task(self.keepalive(link))
        try:
            while not link.closed:
                try:
                    op, data = await wsproto.read_frame(link.r, max_size=256 * 1024)
                except (asyncio.IncompleteReadError, ConnectionError, ValueError):
                    break
                link.last_rx = time.monotonic()
                if op == 0x8:
                    break
                if op == 0x9:
                    await link.send_raw(0xA, data)
                    continue
                if op != 0x1:
                    if op == 0x2:
                        await link.text("error", {"code": "bad_message", "message": "the phone sends text only"})
                    continue
                try:
                    msg = json.loads(data.decode("utf-8"))
                    type_, mid, payload = msg["type"], msg.get("id"), msg.get("payload") or {}
                except Exception:
                    await link.text("error", {"code": "bad_message", "message": "not a v1 envelope"})
                    continue
                if not authed:
                    if type_ != "hello":
                        await link.text("error", {"code": "hello_first", "message": "send hello first"}, mid)
                        continue
                    authed = await self.hello(link, payload, pre_token, mid)
                    if not authed:
                        break
                    continue
                await self.dispatch(link, type_, mid, payload)
        finally:
            pinger.cancel()
            if self.link is link:
                self.link = None
                await self.stop_preview()
                self.show(self.idle_card())
            await link.close()

    async def keepalive(self, link):
        try:
            while not link.closed:
                await asyncio.sleep(self.cfg["ping_s"])
                if time.monotonic() - link.last_rx > self.cfg["idle_drop_s"]:
                    self.log("phone link silent, dropping it")
                    await link.close(1001, "idle")
                    return
                await link.send_raw(0x9, b"pg")
        except asyncio.CancelledError:
            pass

    async def hello(self, link, p, pre_token, mid):
        token = p.get("token") or pre_token
        dev = self.known_token(token) if token else None
        new_token = None
        if not dev:
            code = str(p.get("pair_code") or "")
            if not code or not self.pairing_open():
                await link.text("error", {"code": "unauthorized",
                                          "message": "unknown token" if token else "pairing is closed"}, mid)
                return False
            if not secrets.compare_digest(code, self.pair_code):
                self.pair_fails += 1
                await link.text("error", {"code": "bad_pair_code", "message": "wrong pair code",
                                          "tries_left": max(0, 5 - self.pair_fails)}, mid)
                return False
            new_token = secrets.token_urlsafe(32)
            dev = {"name": str(p.get("name") or p.get("app") or "phone")[:40],
                   "token_sha256": sha(new_token), "paired_at": int(time.time())}
            self.cfg.data["devices"] = [*self.cfg["devices"], dev]
            self.cfg.save()
            self.pair_code = f"{secrets.randbelow(10**6):06d}"   # one code, one phone
        old, self.link = self.link, link
        link.name = dev["name"]
        if old and old is not link:
            await old.close(4000, "replaced by a newer link")
        out = {"device": "piglass", "version": VERSION,
               "camera": {"model": getattr(self.camera, "model", "?"), "still": list(self.camera.still_size),
                          "ok": getattr(self.camera, "ok", False)},
               "display": {"width": self.screen.size[0], "height": self.screen.size[1],
                           "ok": getattr(self.screen, "ok", False), "flip": self.cfg["flip"]},
               "features": ["photo", "preview", "display"],
               "preview_max_fps": self.cfg["preview_max_fps"]}
        if new_token:
            out["token"] = new_token
        await link.text("welcome", out, mid)
        self.show({"mode": "clear"})
        self.log(f"phone link up: {dev['name']}")
        return True

    # ---------------------------------------------------------------- messages
    async def dispatch(self, link, type_, mid, p):
        if type_ == "ping":
            await link.text("pong", {}, mid)
        elif type_ == "capture":
            await self.capture(link, mid, p)
        elif type_ == "preview":
            await self.set_preview(link, mid, p)
        elif type_ == "display":
            await self.display(link, mid, p)
        elif type_ == "status.get":
            await link.text("status", self.status(), mid)
        else:
            await link.text("error", {"code": "unknown_type", "message": f"unknown type {type_!r}"}, mid)

    async def capture(self, link, mid, p):
        quality = int(p.get("quality", 90))
        af = p.get("af", "auto") if p.get("af", "auto") in ("auto", "continuous", "off") else "auto"
        async with self.cam_lock:
            try:
                jpeg, w, h, focus_ok = await asyncio.to_thread(self.camera.photo, p.get("width"), p.get("height"),
                                                               quality, af)
            except Exception as e:
                await link.text("error", {"code": "camera", "message": repr(e)[:200]}, mid)
                return
        await link.text("photo", {"width": w, "height": h, "bytes": len(jpeg), "focus_ok": focus_ok}, mid)
        await link.bin(binary(KIND_PHOTO, jpeg, flags=1))

    async def set_preview(self, link, mid, p):
        await self.stop_preview()
        if p.get("on"):
            fps = max(0.2, min(float(p.get("fps", 1.0)), self.cfg["preview_max_fps"]))
            self.preview_fps = fps
            self.preview_opts = {"width": int(max(160, min(int(p.get("width", 640)), 1280))),
                                 "quality": int(p.get("quality", 70))}
            self.preview_task = asyncio.create_task(self.preview_loop(link, fps))
        await link.text("preview.state", {"on": bool(self.preview_task), "fps": self.preview_fps if self.preview_task else 0,
                                          **(self.preview_opts if self.preview_task else {})}, mid)

    async def stop_preview(self):
        t, self.preview_task = self.preview_task, None
        self.preview_fps = 0.0
        if t:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

    async def preview_loop(self, link, fps):
        period = 1.0 / fps
        try:
            while not link.closed:
                t0 = time.monotonic()
                if not self.cam_lock.locked():                  # a photo in progress wins
                    async with self.cam_lock:
                        jpeg, _, _ = await asyncio.to_thread(self.camera.preview, **self.preview_opts)
                    await link.bin(binary(KIND_PREVIEW, jpeg))
                await asyncio.sleep(max(0.0, period - (time.monotonic() - t0)))
        except asyncio.CancelledError:
            pass
        except Exception as e:
            await link.text("error", {"code": "camera", "message": f"preview stopped: {e!r}"[:200]})

    async def display(self, link, mid, p):
        mode = p.get("mode", "text")
        if mode not in ("text", "card", "status", "clear"):
            await link.text("error", {"code": "bad_display", "message": f"unknown mode {mode!r}"}, mid)
            return
        if self.card_task:
            self.card_task.cancel()
            self.card_task = None
        await asyncio.to_thread(self.show, p)
        ttl = int(p.get("ttl_ms") or 0)
        if ttl > 0 and mode != "clear":
            self.card_task = asyncio.create_task(self._clear_after(ttl / 1000))
        await link.text("display.state", {"mode": mode, "ok": getattr(self.screen, "ok", False)}, mid)

    async def _clear_after(self, s):
        try:
            await asyncio.sleep(s)
            await asyncio.to_thread(self.show, {"mode": "clear"})
        except asyncio.CancelledError:
            pass

    def status(self):
        temp = None
        try:
            temp = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000, 1)
        except Exception:
            pass
        return {"version": VERSION, "uptime_s": int(time.monotonic() - self.started), "cpu_temp_c": temp,
                "camera_ok": getattr(self.camera, "ok", False), "display_ok": getattr(self.screen, "ok", False),
                "preview": {"on": bool(self.preview_task), "fps": self.preview_fps}}


def build(args):
    cfg = Config(args.config)
    if args.fake:
        camera, screen = cam.FakeCamera(), disp.ImageDisplay(args.frames)
    else:
        camera = cam.PiCamera()
        try:
            screen = disp.FramebufferDisplay(args.fb)
        except Exception as e:
            print(f"no framebuffer ({e!r}); running without a display", file=sys.stderr)
            screen = disp.NullDisplay()
            screen.ok = False
    return Glasses(cfg, camera, screen)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.path.expanduser("~/.config/piglass/config.json"))
    ap.add_argument("--port", type=int)
    ap.add_argument("--bind")
    ap.add_argument("--fb", default="/dev/fb0")
    ap.add_argument("--fake", action="store_true", help="test camera and PNG display; no hardware")
    ap.add_argument("--frames", default="frames", help="with --fake: folder for display PNGs")
    args = ap.parse_args(argv)
    g = build(args)

    async def run():
        srv = await g.start(args.bind, args.port)
        async with srv:
            await srv.serve_forever()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    finally:
        g.camera.close()


if __name__ == "__main__":
    main()
