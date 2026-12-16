"""glasses-bridge receiver for EVO-X1 (test build).

Standard library only: no packages to install. Listens on 127.0.0.1 and is
published on the tailnet by `tailscale serve`, which adds the caller's
Tailscale login as a header. Only logins listed in config.json get in.

Phone protocol: docs/PROTOCOL.md (one WebSocket at /glasses).
  text   = JSON envelope {v, type, id, ts, payload}   (hello, stats)
  binary = [kind u8][flags u8][pts us i64 BE][payload]
           kind 1 = HEVC access unit (4-byte length-prefixed NALs)
           kind 2 = HEVC parameter sets (same form), kind 3 = JPEG photo

Each phone connection becomes a session folder under data/sessions with
video.h265 (Annex-B), photos/*.jpg and events.jsonl. When the phone
disconnects, ffmpeg (if found) copies the video into video.mp4.

Live view: while the phone streams, ffmpeg decodes the HEVC into JPEG frames.
  GET /            status page with the live picture and numbers
  GET /live.mjpg   live picture as MJPEG (works in an <img>, VLC, OBS)
  GET /live.jpg    newest live frame
  GET /status.json, /latest.jpg (newest photo)

Screen text capture (screenread.py): point the glasses at a screen, hold
still, and trigger it with the page's Read screen button, POST /screen/capture,
or the phone's {"type": "screen.capture"} envelope. The receiver keeps the
next ~2 s of video, lines the frames up, averages them to wipe out moiré,
and runs Tesseract OCR. Results go to the session's screens/ folder, the page,
/screen/status.json, and back to the phone as a "screen.result" envelope.
  GET /screen/stack.png, /screen/single.png, /screen/text.txt  newest result
"""
import asyncio, base64, hashlib, html, json, os, queue, shutil, struct, subprocess, sys, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import logutil, wsproto, ts_peer  # noqa: E402

ROOT = HERE.parent
DATA_ROOT = logutil.data_dir()
CONFIG_PATH = Path(os.environ.get("GB_CONFIG") or (HERE / "config.json"))
CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
HOST = CONFIG.get("host", "127.0.0.1")
PORT = int(CONFIG.get("port", 8796))
ALLOWED = {s.lower() for s in CONFIG.get("allowed_logins", [])}
DATA = DATA_ROOT / "sessions"
DATA.mkdir(parents=True, exist_ok=True)
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
START = b"\x00\x00\x00\x01"

SCREEN = {"state": "idle", "id": None, "text": None, "error": None, "result": None,
          "folder": None, "started": None}
current = {"sess": None}
state = {"connected": False, "session": None, "hello": None, "stats": None,
         "frames": 0, "bytes": 0, "photos": 0, "since": None, "last_error": None}


def log(msg):
    logutil.log("media", msg)


# Hooks the bridge service sets so media events reach the control link and the job book.
# Called on the event loop thread: screen_started(cap_id, source), screen_result(cap_id, payload, folder),
# phone(connected: bool)
HOOKS = {"screen_started": None, "screen_result": None, "phone": None}


def _hook(name, *args):
    fn = HOOKS.get(name)
    if fn:
        try:
            fn(*args)
        except Exception as e:
            log(f"hook {name} failed: {e!r}")


def annexb(length_prefixed: bytes) -> bytes:
    """4-byte length-prefixed NAL units -> Annex-B start codes."""
    out, i, n = bytearray(), 0, len(length_prefixed)
    while i + 4 <= n:
        size = int.from_bytes(length_prefixed[i:i + 4], "big")
        i += 4
        if size <= 0 or i + size > n:
            break
        out += START + length_prefixed[i:i + size]
        i += size
    return bytes(out)


def find_ffmpeg():
    return CONFIG.get("ffmpeg") or shutil.which("ffmpeg")


class LiveDecoder:
    """Feeds Annex-B HEVC to ffmpeg and keeps the newest decoded JPEG frame.

    Never blocks the WebSocket: if ffmpeg falls behind, whole access units are
    dropped until the next keyframe.
    """
    latest = None          # newest JPEG bytes
    seq = 0                # bumps on every new frame
    lock = threading.Lock()

    def __init__(self, ff):
        self.q = queue.Queue(maxsize=60)
        self.skip_to_key = False
        self.proc = subprocess.Popen(
            [ff, "-loglevel", "error",
             "-probesize", "32", "-analyzeduration", "0", "-blocksize", "2048",
             "-f", "hevc", "-i", "pipe:0",
             "-an", "-vf", "scale=-2:720", "-q:v", "5", "-f", "mjpeg", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._writer, daemon=True).start()
        threading.Thread(target=self._reader, daemon=True).start()

    def feed(self, data: bytes, keyframe: bool):
        if self.skip_to_key and not keyframe:
            return
        try:
            self.q.put_nowait(data)
            self.skip_to_key = False
        except queue.Full:
            self.skip_to_key = True

    def _writer(self):
        try:
            while True:
                data = self.q.get()
                if data is None:
                    break
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

    def _reader(self):
        buf = bytearray()
        out = self.proc.stdout
        while True:
            chunk = out.read1(65536) if hasattr(out, "read1") else out.read(4096)
            if not chunk:
                break
            buf += chunk
            while True:
                start = buf.find(b"\xff\xd8")
                end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                if start < 0 or end < 0:
                    if start > 0:
                        del buf[:start]
                    break
                jpg = bytes(buf[start:end + 2])
                del buf[:end + 2]
                with LiveDecoder.lock:
                    LiveDecoder.latest = jpg
                    LiveDecoder.seq += 1

    def close(self):
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def unique_dir(base: Path, name: str) -> Path:
    """Make a new folder; a second link in the same second gets name-2, name-3 ..."""
    base.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        d = base / (name if n == 1 else f"{name}-{n}")
        try:
            d.mkdir()
            return d
        except FileExistsError:
            continue
    raise RuntimeError("no free session folder")


class Session:
    def __init__(self, peer):
        self.dir = unique_dir(DATA, time.strftime("%Y%m%d-%H%M%S"))
        (self.dir / "photos").mkdir(parents=True, exist_ok=True)
        self.video = open(self.dir / "video.h265", "wb")
        self.events = open(self.dir / "events.jsonl", "a", encoding="utf-8")
        self.have_params = False
        self.params = b""      # newest parameter sets (Annex-B)
        self.gop = []          # access units since the newest keyframe
        self.cap = None        # screen capture in progress
        self.loop = None       # set by websocket(): lets the worker reply to the phone
        self.writer = None
        self.live = None
        self.live_failed = False
        self.frames = 0
        self.photos = 0
        self.screens = 0
        self.last_frame = None   # time.time() of the newest video frame
        self.fps = 15
        self.event({"type": "open", "peer": peer})

    def to_live(self, data: bytes, keyframe: bool):
        if self.live is None and not self.live_failed:
            ff = find_ffmpeg()
            if not ff:
                self.live_failed = True
                log("no ffmpeg found, so no live view; set \"ffmpeg\" in config.json")
                return
            try:
                self.live = LiveDecoder(ff)
            except OSError as e:
                self.live_failed = True
                log(f"live view could not start ffmpeg: {e}")
                return
        if self.live:
            self.live.feed(data, keyframe)

    def event(self, obj):
        obj.setdefault("at", time.time())
        self.events.write(json.dumps(obj) + "\n")
        self.events.flush()

    def binary(self, data: bytes):
        if len(data) < 10:
            return
        kind, flags = data[0], data[1]
        payload = data[10:]
        if kind == 2:
            nal = annexb(payload)
            self.video.write(nal)
            self.have_params = True
            self.params = nal
            self.to_live(nal, True)
        elif kind == 1:
            if not self.have_params and not (flags & 1):
                return
            nal = annexb(payload)
            self.video.write(nal)
            if self.have_params:
                self.to_live(nal, bool(flags & 1))
            if flags & 1:
                self.gop = [nal]
            elif self.gop and len(self.gop) < 900:
                self.gop.append(nal)
            if self.cap is not None:
                self.cap["aus"].append(nal)
                if time.time() >= self.cap["until"] or len(self.cap["aus"]) > 600:
                    self.finish_capture()
            state["frames"] += 1
            state["bytes"] += len(payload)
            self.frames += 1
            self.last_frame = time.time()
        elif kind == 3:
            state["photos"] += 1
            self.photos += 1
            p = self.dir / "photos" / f"{time.strftime('%H%M%S')}-{state['photos']}.jpg"
            p.write_bytes(payload)
            shutil.copyfile(p, DATA_ROOT / "latest.jpg")
            self.event({"type": "photo", "file": p.name, "bytes": len(payload)})

    def start_capture(self, seconds=None, source="page"):
        """Keep the next few seconds of video for a screen text capture."""
        if self.cap is not None or SCREEN["state"] in ("capturing", "working"):
            return False, "A screen capture is already running."
        if not self.params or not self.gop:
            return False, "No video yet. Start video in the app first."
        seconds = float(seconds or CONFIG.get("screen_seconds", 2.0))
        seconds = max(0.5, min(seconds, 8.0))
        cid = time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        # decode from the newest keyframe, skip the frames from before the trigger
        self.cap = {"id": cid, "skip": len(self.gop), "aus": list(self.gop),
                    "until": time.time() + seconds, "source": source}
        SCREEN.update(state="capturing", id=cid, text=None, error=None, result=None,
                      folder=None, started=time.time())
        self.event({"type": "screen.capture", "id": cid, "seconds": seconds, "source": source})
        log(f"screen capture {cid} started from {source} ({seconds:.1f} s)")
        self.screens += 1
        if self.loop is not None:
            # Finish on time even if the stream pauses and no more frames arrive.
            self.loop.call_later(seconds + 1.0, self._capture_deadline, cid)
        _hook("screen_started", cid, source)
        return True, cid

    def _capture_deadline(self, cid):
        if self.cap is not None and self.cap["id"] == cid:
            log(f"screen capture {cid}: stream paused, finishing with what came in")
            self.finish_capture()

    async def capture_when_ready(self, seconds, source, wait=8.0):
        """Start a capture; if video isn't running yet, ask for it and wait for a keyframe."""
        if not (self.params and self.gop):
            _hook("need_video")
            end = time.time() + wait
            while time.time() < end and not (self.params and self.gop):
                await asyncio.sleep(0.1)
        ok_, info = self.start_capture(seconds, source)
        if not ok_:
            if not (self.params and self.gop):
                info = "The glasses video didn't start, so I couldn't read the screen."
            payload = {"state": "failed", "text": "", "error": info}
            _hook("screen_result", None, payload, None)
            self.reply_phone("screen.result", payload)
        return ok_, info

    def finish_capture(self):
        cap, self.cap = self.cap, None
        folder = self.dir / "screens" / cap["id"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "clip.h265").write_bytes(self.params + b"".join(cap["aus"]))
        count = len(cap["aus"]) - cap["skip"]
        SCREEN.update(state="working", folder=str(folder))
        threading.Thread(target=self._screen_worker, args=(cap, folder, count),
                         daemon=True).start()

    def _screen_worker(self, cap, folder, count):
        try:
            import screenread  # numpy + Pillow; only needed for this feature
            ff = find_ffmpeg()
            if not ff:
                raise RuntimeError("ffmpeg not found")
            tess = screenread.find_tesseract(CONFIG.get("tesseract"))
            first = cap["skip"]
            if count < 5:
                # Few or no new frames arrived after the tap (the stream paused).
                # Use the last second or so that was already buffered instead.
                total = len(cap["aus"])
                if total < 5:
                    raise RuntimeError(f"only {total} frames came in; hold still a bit longer")
                first = max(0, total - 30)
                count = total - first
                log(f"screen capture {cap['id']}: no new frames, using the {count} buffered ones")
            res = screenread.process(ff, folder / "clip.h265", folder, first, count, tess)
            for name in ("stack.png", "single.png", "text.txt"):
                if (folder / name).exists():
                    shutil.copyfile(folder / name, DATA_ROOT / f"screen_{name}")
            SCREEN.update(state="done", text=res.get("text"), result=res,
                          error=None if res.get("text") is not None else res.get("ocr_error"))
            log(f"screen capture {cap['id']}: {res['aligned']}/{res['frames']} frames lined up, "
                f"{len(res.get('text') or '')} characters read by {res.get('ocr')}, "
                f"{res['stack_seconds']} s + {res.get('ocr_seconds')} s"
                + (f" (vision failed: {res['vision_error']})" if res.get("vision_error") else ""))
        except Exception as e:
            SCREEN.update(state="failed", error=str(e))
            log(f"screen capture {cap['id']} failed: {e!r}")
        self.event({"type": "screen.result", "id": cap["id"], "state": SCREEN["state"],
                    "chars": len(SCREEN.get("text") or ""), "error": SCREEN["error"]})
        payload = {"id": cap["id"], "state": SCREEN["state"], "text": SCREEN.get("text") or "",
                   "error": SCREEN["error"]}
        loop = self.loop
        if loop is not None and not loop.is_closed():
            def deliver():
                _hook("screen_result", cap["id"], payload, folder)
                self.reply_phone("screen.result", payload)
            try:
                loop.call_soon_threadsafe(deliver)
            except RuntimeError:
                pass
        else:
            _hook("screen_result", cap["id"], payload, folder)

    def reply_phone(self, typ, payload):
        if not (self.loop and self.writer):
            return
        msg = json.dumps({"v": 1, "type": typ, "id": f"srv-{time.time():.3f}", "ts": time.time(),
                          "payload": payload}).encode()
        w = self.writer
        try:
            self.loop.call_soon_threadsafe(lambda: None if w.is_closing() else w.write(frame(0x1, msg)))
        except RuntimeError:
            pass  # phone already gone

    def close(self):
        if self.cap is not None:
            self.finish_capture()
        if self.live:
            self.live.close()
        self.video.close()
        self.event({"type": "close", "frames": self.frames})
        self.events.close()
        if self.frames == 0 and self.photos == 0 and self.screens == 0:
            shutil.rmtree(self.dir, ignore_errors=True)   # a link that never carried anything
            return
        src = self.dir / "video.h265"
        ff = find_ffmpeg()
        if ff and src.stat().st_size > 0:
            fps = str(self.fps)
            try:
                mp4 = self.dir / "video.mp4"
                r = subprocess.run([ff, "-y", "-loglevel", "error", "-r", fps, "-i", str(src),
                                    "-c", "copy", "-tag:v", "hvc1", str(mp4)], capture_output=True,
                                   timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if r.returncode != 0:
                    mp4.unlink(missing_ok=True)
                    log("ffmpeg could not make video.mp4; video.h265 is kept")
            except Exception as e:  # keep the raw file either way
                log(f"ffmpeg failed: {e}")


async def read_frame(reader):
    """Read one complete WebSocket message. Returns (opcode, data)."""
    message, first_op = bytearray(), None
    while True:
        b1, b2 = await reader.readexactly(2)
        fin, op = b1 & 0x80, b1 & 0x0F
        masked, ln = b2 & 0x80, b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", await reader.readexactly(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", await reader.readexactly(8))[0]
        if ln > 32 * 1024 * 1024:
            raise ValueError("frame too large")
        mask = await reader.readexactly(4) if masked else None
        data = await reader.readexactly(ln)
        if mask:
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(data)) if ln < 4096 else _unmask(data, mask)
        if op >= 0x8:  # control frame, never fragmented
            return op, data
        if first_op is None:
            first_op = op
        message += data
        if fin:
            return first_op, bytes(message)


def _unmask(data, mask):
    n = len(data)
    m = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
    return (int.from_bytes(data, "big") ^ m).to_bytes(n, "big")


def frame(op, data=b""):
    n = len(data)
    if n < 126:
        head = struct.pack(">BB", 0x80 | op, n)
    elif n < 65536:
        head = struct.pack(">BBH", 0x80 | op, 126, n)
    else:
        head = struct.pack(">BBQ", 0x80 | op, 127, n)
    return head + data


async def read_request(reader):
    raw = await reader.readuntil(b"\r\n\r\n")
    lines = raw.decode("latin-1").split("\r\n")
    method, path, _ = lines[0].split(" ", 2)
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return method, path, headers


def http(writer, status, ctype, body: bytes):
    writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                 "Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + body)


def login_of(writer, headers):
    """Caller's Tailscale login, believed only when it came through Tailscale's own proxy."""
    return ts_peer.stream_login(writer, headers, CONFIG)


def allowed(headers, writer=None):
    login = login_of(writer, headers) if writer is not None else ""
    return login in ALLOWED, login


def status_page():
    sessions = sorted([p.name for p in DATA.iterdir() if p.is_dir()], reverse=True)[:10]
    rows = "".join(f"<li>{html.escape(n)}</li>" for n in sessions) or "<li>none yet</li>"
    return f"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Glasses Bridge live</title>
<link rel=manifest href="/manifest.webmanifest">
<link rel=icon type="image/png" sizes=192x192 href="/static/icon-192.png">
<link rel=apple-touch-icon href="/static/apple-touch-icon.png">
<meta name=apple-mobile-web-app-capable content=yes>
<meta name=mobile-web-app-capable content=yes>
<meta name=apple-mobile-web-app-title content="Glasses">
<meta name=theme-color content="#111827">
<body style="font-family:system-ui;max-width:960px;margin:1.5em auto;padding:0 1em">
<h2>Glasses Bridge live</h2>
<p id=line>Loading...</p>
<div style="background:#111;min-height:200px;display:flex;align-items:center;justify-content:center">
<img id=live src="/live.mjpg" style="max-width:100%;max-height:80vh" alt="Live picture shows here while the glasses stream">
</div>
<p><a href="/live.mjpg">Live picture alone</a> (also opens in VLC or OBS)</p>
<h3>Read a screen</h3>
<p>Look at the screen, hold your head still, then press the button. It keeps about 2 seconds
of video, lines the frames up and averages them so the moiré fades, then reads the text.</p>
<p><button id=read style="font-size:1.1em;padding:.5em 1.2em" onclick="readScreen()">Read screen</button>
<span id=sline style="margin-left:1em"></span></p>
<div id=sres style="display:none">
<pre id=stext style="white-space:pre-wrap;background:#f4f4f4;padding:.8em;border-radius:6px"></pre>
<button onclick="navigator.clipboard.writeText(document.getElementById('stext').textContent)">Copy text</button>
<p><a id=slink href="/screen/stack.png" target=_blank><img id=simg style="max-width:100%;max-height:60vh"></a><br>
<small>Stacked picture (tap for full size). <a href="/screen/single.png" target=_blank>One frame, for comparison</a></small></p>
</div>
<h3>Newest photo</h3><img id=photo style="max-width:100%;max-height:360px">
<h3>Recent sessions</h3><ul>{rows}</ul>
<p style="color:#888">Files: {html.escape(str(DATA))}</p>
<script>
let lastSeq = -1;
async function tick() {{
  try {{
    const s = await (await fetch('/status.json', {{cache:'no-store'}})).json();
    const st = s.stats || {{}};
    document.getElementById('line').textContent =
      (s.connected ? 'Phone connected' : 'Phone not connected') +
      ' | frames ' + s.frames + ' | phone fps ' + (st.fps ?? '-') +
      ' | ' + Math.round((st.bytesPerSecond || 0) / 1024) + ' KB/s | photos ' + s.photos;
    if (s.photos !== lastSeq) {{ lastSeq = s.photos; document.getElementById('photo').src = '/latest.jpg?' + Date.now(); }}
    const img = document.getElementById('live');
    if (s.connected && s.live_seq > 0 && img.dataset.on !== '1') {{ img.dataset.on = '1'; img.src = '/live.mjpg?' + Date.now(); }}
    if (!s.connected) img.dataset.on = '0';
  }} catch (e) {{ document.getElementById('line').textContent = 'Receiver not answering'; }}
}}
async function readScreen() {{
  const line = document.getElementById('sline');
  const r = await fetch('/screen/capture', {{method:'POST'}});
  const j = await r.json();
  line.textContent = j.ok ? 'Hold still...' : j.error;
}}
let lastScreen = null;
async function screenTick() {{
  try {{
    const s = await (await fetch('/screen/status.json', {{cache:'no-store'}})).json();
    const line = document.getElementById('sline');
    const btn = document.getElementById('read');
    btn.disabled = s.state === 'capturing' || s.state === 'working';
    if (s.state === 'capturing') line.textContent = 'Hold still...';
    else if (s.state === 'working') line.textContent = 'Lining up frames and reading...';
    else if (s.state === 'failed') line.textContent = 'Did not work: ' + s.error;
    else if (s.state === 'done') {{
      const r = s.result || {{}};
      line.textContent = 'Done: ' + (r.aligned ?? '?') + ' of ' + (r.frames ?? '?') + ' frames lined up' +
        (s.error ? ' (' + s.error + ')' : '');
      if (lastScreen !== s.id) {{
        lastScreen = s.id;
        document.getElementById('sres').style.display = '';
        document.getElementById('stext').textContent = s.text || '(no text found)';
        document.getElementById('simg').src = '/screen/stack.png?' + Date.now();
      }}
    }}
  }} catch (e) {{}}
}}
tick(); setInterval(tick, 2000); screenTick(); setInterval(screenTick, 700);
</script></body>""".encode()


async def mjpeg(writer):
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\n"
                 b"Cache-Control: no-store\r\nConnection: close\r\n\r\n")
    await writer.drain()
    last, idle = -1, 0.0
    while idle < 30:  # end after 30 s with no new frame; the page reopens it
        with LiveDecoder.lock:
            seq, jpg = LiveDecoder.seq, LiveDecoder.latest
        if jpg is not None and seq != last:
            last, idle = seq, 0.0
            writer.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " +
                         str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
            await writer.drain()
        else:
            idle += 0.03
        await asyncio.sleep(0.03)


async def handle(reader, writer):
    """Standalone entry (old receiver task). The bridge service calls route() instead."""
    try:
        method, path, headers = await read_request(reader)
    except Exception:
        writer.close()
        return
    ok, login = allowed(headers, writer)
    if not ok:
        log(f"refused {path} from login={login or '(none)'}")
        http(writer, "403 Forbidden", "text/plain", b"Not allowed.\n")
        await writer.drain()
        writer.close()
        return
    await route(reader, writer, method, path, headers, login)


async def route(reader, writer, method, path, headers, login):
    try:
        if path.split("?")[0] == "/glasses" and headers.get("upgrade", "").lower() == "websocket":
            await websocket(reader, writer, headers, login)
            return
        route = path.split("?")[0]
        if route == "/status.json":
            body = dict(state, live_seq=LiveDecoder.seq)
            http(writer, "200 OK", "application/json", json.dumps(body, default=str).encode())
        elif route == "/live.mjpg":
            await mjpeg(writer)
        elif route == "/live.jpg" and LiveDecoder.latest:
            http(writer, "200 OK", "image/jpeg", LiveDecoder.latest)
        elif route == "/latest.jpg" and (DATA_ROOT / "latest.jpg").exists():
            http(writer, "200 OK", "image/jpeg", (DATA_ROOT / "latest.jpg").read_bytes())
        elif route == "/screen/capture" and method in ("POST", "GET"):
            sess = current["sess"]
            if sess is None:
                ok_, msg = False, "Phone not connected."
            else:
                secs = None
                if "seconds=" in path:
                    try:
                        secs = float(path.split("seconds=")[1].split("&")[0])
                    except ValueError:
                        pass
                ok_, msg = sess.start_capture(secs, "page")
            http(writer, "200 OK" if ok_ else "409 Conflict", "application/json",
                 json.dumps({"ok": ok_, "id" if ok_ else "error": msg}).encode())
        elif route == "/screen/status.json":
            http(writer, "200 OK", "application/json", json.dumps(SCREEN, default=str).encode())
        elif route in ("/screen/stack.png", "/screen/single.png", "/screen/text.txt") and \
                (DATA_ROOT / ("screen_" + route.rsplit("/", 1)[1])).exists():
            name = route.rsplit("/", 1)[1]
            ctype = "text/plain; charset=utf-8" if name.endswith(".txt") else "image/png"
            http(writer, "200 OK", ctype, (DATA_ROOT / ("screen_" + name)).read_bytes())
        elif route in ("/", "/index.html"):
            http(writer, "200 OK", "text/html; charset=utf-8", status_page())
        else:
            http(writer, "404 Not Found", "text/plain", b"Not found.\n")
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    except Exception as e:
        state["last_error"] = repr(e)
        log(f"error: {e!r}")
    finally:
        try:
            await writer.drain()
            writer.close()
        except Exception:
            pass


async def websocket(reader, writer, headers, login):
    key = headers.get("sec-websocket-key", "")
    accept = base64.b64encode(hashlib.sha1(key.encode() + GUID).digest()).decode()
    writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
    await writer.drain()
    sess = Session(login)
    sess.loop, sess.writer = asyncio.get_running_loop(), writer
    current["sess"] = sess
    state.update(connected=True, session=sess.dir.name, frames=0, bytes=0, photos=0,
                 since=time.time(), stats=None, hello=None)
    log(f"phone connected ({login}) -> {sess.dir.name}")
    _hook("phone", True)
    try:
        while True:
            op, data = await read_frame(reader)
            if op == 0x8:
                writer.write(frame(0x8, data[:2]))
                break
            if op == 0x9:
                writer.write(frame(0xA, data))
            elif op == 0x2:
                sess.binary(data)
            elif op == 0x1:
                try:
                    msg = json.loads(data.decode("utf-8"))
                except ValueError:
                    continue
                t = msg.get("type")
                if t == "hello":
                    state["hello"] = msg.get("payload")
                    try:
                        sess.fps = int(((msg.get("payload") or {}).get("video") or {}).get("fps", 15))
                    except (TypeError, ValueError):
                        pass
                elif t == "stats":
                    state["stats"] = msg.get("payload")
                elif t == "screen.capture":
                    asyncio.get_running_loop().create_task(
                        sess.capture_when_ready((msg.get("payload") or {}).get("seconds"), "phone"))
                sess.event({"type": t, "payload": msg.get("payload")})
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        state["connected"] = False
        if current["sess"] is sess:
            current["sess"] = None
        sess.writer = None
        log(f"phone disconnected: {sess.frames} frames, {sess.photos} photos")
        _hook("phone", False)
        await asyncio.get_running_loop().run_in_executor(None, sess.close)


async def main():
    server = await asyncio.start_server(handle, HOST, PORT)
    log(f"listening on {HOST}:{PORT}; allowed logins: {len(ALLOWED)}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
