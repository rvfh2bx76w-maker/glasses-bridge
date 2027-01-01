"""Test kit: a fake phone, a synthetic or recorded glasses clip, and stub module/model servers.

Used by the automated tests (server/tests), the soak test (scripts/soak.py) and the replay
harness (scripts/replay.py). Standard library, plus ffmpeg and Pillow to make a test clip.
"""
import asyncio, json, os, re, socket, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import wsproto  # noqa: E402

KEY = "dGhlIHNhbXBsZSBub25jZQ=="


# --------------------------------------------------------------------------- phone side
class Link:
    """One WebSocket from the fake phone (/glasses or /control)."""

    def __init__(self):
        self.r = self.w = None
        self.inbox = asyncio.Queue()
        self.closed = asyncio.Event()
        self._task = None

    @classmethod
    async def open(cls, port, path, login, host="127.0.0.1"):
        self = cls()
        self.r, self.w = await asyncio.open_connection(host, port, limit=2 ** 24)
        self.w.write((f"GET {path} HTTP/1.1\r\nHost: test\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {KEY}\r\nSec-WebSocket-Version: 13\r\n"
                      f"Tailscale-User-Login: {login}\r\n\r\n").encode())
        await self.w.drain()
        head = await self.r.readuntil(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionRefusedError(head.split(b"\r\n")[0].decode())
        self._task = asyncio.get_running_loop().create_task(self._pump())
        return self

    async def _pump(self):
        try:
            while True:
                op, data = await wsproto.read_frame(self.r)
                if op == 0x8:
                    break
                if op == 0x1:
                    await self.inbox.put(json.loads(data))
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            self.closed.set()

    async def send(self, type_, payload=None):
        env = {"v": 1, "type": type_, "id": str(time.time_ns()), "ts": int(time.time() * 1000),
               "payload": payload or {}}
        self.w.write(wsproto.client_frame(0x1, json.dumps(env).encode()))
        await self.w.drain()

    async def send_binary(self, kind, payload, flags=0, pts=None):
        pts = int((pts if pts is not None else time.time()) * 1e6)
        self.w.write(wsproto.client_frame(0x2, bytes([kind, flags]) + pts.to_bytes(8, "big", signed=True) + payload))
        await self.w.drain()

    async def expect(self, pred, timeout=10.0, seen=None):
        """Wait for a message matching pred(msg); returns it. seen collects everything read."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError("timed out; got " + json.dumps([m["type"] for m in (seen or [])][-30:]))
            try:
                m = await asyncio.wait_for(self.inbox.get(), left)
            except asyncio.TimeoutError:
                continue
            if seen is not None:
                seen.append(m)
            if pred(m):
                return m

    async def close(self):
        try:
            self.w.write(wsproto.client_frame(0x8, b"\x03\xe8"))
            await self.w.drain()
            self.w.close()
        except Exception:
            pass
        if self._task:
            self._task.cancel()


async def http_get(port, path, login="", host="127.0.0.1"):
    r, w = await asyncio.open_connection(host, port)
    w.write(f"GET {path} HTTP/1.1\r\nHost: test\r\nTailscale-User-Login: {login}\r\nConnection: close\r\n\r\n".encode())
    await w.drain()
    raw = await r.read()
    w.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    return int(head.split()[1]), body


# --------------------------------------------------------------------------- video
def nal_units(annexb: bytes):
    parts = re.split(b"\x00\x00\x00\x01|\x00\x00\x01", annexb)
    return [p for p in parts if p]


def length_prefixed(nals):
    return b"".join(len(n).to_bytes(4, "big") + n for n in nals)


def access_units(annexb: bytes):
    """Split an Annex-B HEVC stream into (params, [(nals, keyframe)]).

    A new picture starts at an access unit delimiter or at a slice whose
    first_slice_segment_in_pic_flag is set (the phone's recordings have no delimiters).
    """
    params, aus, cur, pending = [], [], [], []
    for n in nal_units(annexb):
        t = (n[0] >> 1) & 0x3F
        if t == 35:                                  # access unit delimiter
            if cur:
                aus.append(cur)
            cur = []
        elif t in (32, 33, 34):
            if len(params) < 3:
                params.append(n)
        elif t <= 31:                                # a slice
            if len(n) > 2 and n[2] & 0x80 and cur:   # first slice of a new picture
                aus.append(cur)
                cur = []
            cur += pending + [n]
            pending = []
        else:                                        # SEI and the like go with the next slice
            pending.append(n)
    if cur:
        aus.append(cur)
    out = []
    for au in aus:
        key = any(16 <= ((n[0] >> 1) & 0x3F) <= 21 for n in au)
        out.append((au, key))
    return params, out


def make_screen_clip(text="HELLO GLASSES 42", seconds=3, fps=15, folder=None):
    """A clip of a 'screen' with text that wobbles a little, like a head that is nearly still."""
    from PIL import Image, ImageDraw, ImageFont
    folder = Path(folder or tempfile.mkdtemp(prefix="gbclip-"))
    try:
        font = ImageFont.load_default(size=48)
    except TypeError:
        font = ImageFont.load_default()
    base = Image.new("RGB", (900, 500), "white")
    d = ImageDraw.Draw(base)
    for i, line in enumerate([text, "Line two of the screen", "Price 19.99"]):
        d.text((40, 60 + i * 110), line, fill="black", font=font)
    n = int(seconds * fps)
    for i in range(n):
        dx, dy = int(3 * ((i * 7) % 5 - 2) / 2), int(2 * ((i * 3) % 5 - 2) / 2)
        frame = Image.new("RGB", (960, 540), (30, 30, 30))
        frame.paste(base, (30 + dx, 20 + dy))
        frame.save(folder / f"f{i:03d}.png")
    out = folder / "clip.h265"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(folder / "f%03d.png"),
                    "-c:v", "libx265", "-pix_fmt", "yuv420p", "-x265-params",
                    f"aud=1:keyint={fps}:min-keyint={fps}:bframes=0:log-level=error", "-f", "hevc", str(out)],
                   check=True)
    return out


async def stream_clip(link, clip: Path, fps=15, loop_for=None, pace=True):
    """Send a clip over /glasses the way the app does (kind 2 params, kind 1 access units)."""
    params, aus = access_units(Path(clip).read_bytes())
    await link.send_binary(2, length_prefixed(params), flags=1)
    t0 = time.time()
    i = 0
    while True:
        for nals, key in aus:
            if key:
                await link.send_binary(2, length_prefixed(params), flags=1)
            await link.send_binary(1, length_prefixed(nals), flags=1 if key else 0, pts=t0 + i / fps)
            i += 1
            if pace:
                await asyncio.sleep(1 / fps)
        if loop_for is None or time.time() - t0 > loop_for:
            return i


# --------------------------------------------------------------------------- stubs
class Stub:
    """HTTP stub: OpenAI-style chat (vision and intents) and the list-it hub contract."""

    def __init__(self, screen_text="HELLO GLASSES 42", readback="Blue mug, list at 12 dollars.",
                 fail_module=False, delay=0.0):
        self.calls = []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                stub.calls.append((self.path, body))
                if delay:
                    time.sleep(delay)
                if self.path.endswith("/chat/completions"):
                    has_image = "image_url" in json.dumps(body)
                    out = {"choices": [{"message": {"content": screen_text if has_image else
                                                    '{"intent": "unknown"}'}}]}
                elif fail_module:
                    self.send_response(500); self.end_headers(); self.wfile.write(b"boom"); return
                elif body.get("type") == "job.submit":
                    out = {"v": 1, "type": "job.readback", "payload": {
                        "job_id": "J1", "status": "drafted", "speech": readback, "question": None,
                        "options": [], "summary": {}}}
                else:
                    d = (body.get("payload") or {}).get("decision")
                    out = {"v": 1, "type": "job.status", "payload": {
                        "job_id": "J1", "status": "ready" if d == "go" else "drafted",
                        "detail": "Ready to post. Nothing has been posted." if d == "go" else "Kept as a draft."}}
                b = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.http.server_port
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def stop(self):
        self.http.shutdown()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Service:
    """Runs server/bridge.py in a child process with its own data folder and stub endpoints."""

    LOGIN = "tester@example.com"

    def __init__(self, stub: Stub, folder=None, extra_config=None):
        self.dir = Path(folder or tempfile.mkdtemp(prefix="gbsvc-"))
        self.port = free_port()
        # Tests talk to the bridge directly, not through tailscale serve, so they turn the proxy check
        # off; tests/test_ts_peer.py covers the check itself.
        cfg = {"host": "127.0.0.1", "port": self.port, "allowed_logins": [self.LOGIN],
               "ts_header_trust": "any", **(extra_config or {})}
        (self.dir / "config.json").write_text(json.dumps(cfg))
        mods = json.loads((HERE / "modules.json").read_text(encoding="utf-8"))
        mods["list-it"]["endpoint"] = f"http://127.0.0.1:{stub.port}/v1/messages"
        mods["make-a-part"]["endpoint"] = None        # never reach a real make-a-part on port 8790
        (self.dir / "modules.json").write_text(json.dumps(mods))
        models = json.loads((HERE / "models.json").read_text(encoding="utf-8"))
        models["providers"] = {"estate": {"base": f"http://127.0.0.1:{stub.port}/v1", "timeout": 10}}
        for m in models["modules"].values():
            for job, targets in m.items():
                m[job] = [t for t in targets if t["provider"] == "estate"]
        for name, a in models.get("assistants", {}).items():       # every AI answers from the stub
            if isinstance(a, dict):
                a["models"] = [{"provider": "estate", "model": f"stub-{name}"}]
        (self.dir / "models.json").write_text(json.dumps(models))
        self.env = {**os.environ, "GB_DATA": str(self.dir / "data"), "GB_CONFIG": str(self.dir / "config.json"),
                    "GB_MODULES": str(self.dir / "modules.json"), "GB_MODELS": str(self.dir / "models.json"),
                    "GB_FAST": "1", "PYTHONUNBUFFERED": "1",
                    # Linux glibc keeps one malloc arena per thread and rarely gives pages back, so RSS
                    # creeps with no Python leak (tracemalloc shows flat). Two arenas make the soak
                    # measure real leaks. Windows (EVO-X1) uses a different allocator.
                    "MALLOC_ARENA_MAX": "2"}
        self.proc = None

    def start(self, timeout=15):
        self.proc = subprocess.Popen([sys.executable, str(HERE / "bridge.py")], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=open(self.dir / "stderr.txt", "wb"))
        end = time.time() + timeout
        while time.time() < end:
            if self.proc.poll() is not None:
                raise RuntimeError("bridge exited: " + (self.dir / "stderr.txt").read_text(errors="replace"))
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return self
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("bridge did not start")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def log(self):
        p = self.dir / "data" / "bridge.log"
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""

    def rss_mb(self):
        try:
            for line in open(f"/proc/{self.proc.pid}/status"):
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
        except OSError:
            pass
        return None
