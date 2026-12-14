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
"""
import asyncio, base64, hashlib, html, json, os, queue, shutil, struct, subprocess, sys, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "server" / "config.json").read_text(encoding="utf-8"))
HOST = CONFIG.get("host", "127.0.0.1")
PORT = int(CONFIG.get("port", 8796))
ALLOWED = {s.lower() for s in CONFIG.get("allowed_logins", [])}
DATA = ROOT / "data" / "sessions"
DATA.mkdir(parents=True, exist_ok=True)
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
START = b"\x00\x00\x00\x01"

state = {"connected": False, "session": None, "hello": None, "stats": None,
         "frames": 0, "bytes": 0, "photos": 0, "since": None, "last_error": None}


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    print(line, flush=True)
    with open(ROOT / "data" / "receiver.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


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


class Session:
    def __init__(self, peer):
        self.dir = DATA / time.strftime("%Y%m%d-%H%M%S")
        (self.dir / "photos").mkdir(parents=True, exist_ok=True)
        self.video = open(self.dir / "video.h265", "wb")
        self.events = open(self.dir / "events.jsonl", "a", encoding="utf-8")
        self.have_params = False
        self.live = None
        self.live_failed = False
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
            self.to_live(nal, True)
        elif kind == 1:
            if not self.have_params and not (flags & 1):
                return
            nal = annexb(payload)
            self.video.write(nal)
            if self.have_params:
                self.to_live(nal, bool(flags & 1))
            state["frames"] += 1
            state["bytes"] += len(payload)
        elif kind == 3:
            state["photos"] += 1
            p = self.dir / "photos" / f"{time.strftime('%H%M%S')}-{state['photos']}.jpg"
            p.write_bytes(payload)
            shutil.copyfile(p, ROOT / "data" / "latest.jpg")
            self.event({"type": "photo", "file": p.name, "bytes": len(payload)})

    def close(self):
        if self.live:
            self.live.close()
        self.video.close()
        self.event({"type": "close", "frames": state["frames"]})
        self.events.close()
        src = self.dir / "video.h265"
        ff = find_ffmpeg()
        if ff and src.stat().st_size > 0:
            fps = str((state.get("hello") or {}).get("video", {}).get("fps", 15))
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


def allowed(headers):
    login = headers.get("tailscale-user-login", "").lower()
    return login in ALLOWED, login


def status_page():
    sessions = sorted([p.name for p in DATA.iterdir() if p.is_dir()], reverse=True)[:10]
    rows = "".join(f"<li>{html.escape(n)}</li>" for n in sessions) or "<li>none yet</li>"
    return f"""<!doctype html><meta name=viewport content="width=device-width">
<title>Glasses Bridge live</title>
<body style="font-family:system-ui;max-width:960px;margin:1.5em auto;padding:0 1em">
<h2>Glasses Bridge live</h2>
<p id=line>Loading...</p>
<div style="background:#111;min-height:200px;display:flex;align-items:center;justify-content:center">
<img id=live src="/live.mjpg" style="max-width:100%;max-height:80vh" alt="Live picture shows here while the glasses stream">
</div>
<p><a href="/live.mjpg">Live picture alone</a> (also opens in VLC or OBS)</p>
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
tick(); setInterval(tick, 2000);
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
    peer = writer.get_extra_info("peername")
    try:
        method, path, headers = await read_request(reader)
        ok, login = allowed(headers)
        if not ok:
            log(f"refused {path} from login={login or '(none)'}")
            http(writer, "403 Forbidden", "text/plain", b"Not allowed.\n")
            return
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
        elif route == "/latest.jpg" and (ROOT / "data" / "latest.jpg").exists():
            http(writer, "200 OK", "image/jpeg", (ROOT / "data" / "latest.jpg").read_bytes())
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
    state.update(connected=True, session=sess.dir.name, frames=0, bytes=0, photos=0,
                 since=time.time(), stats=None, hello=None)
    log(f"phone connected ({login}) -> {sess.dir.name}")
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
                elif t == "stats":
                    state["stats"] = msg.get("payload")
                sess.event({"type": t, "payload": msg.get("payload")})
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        state["connected"] = False
        log(f"phone disconnected: {state['frames']} frames, {state['photos']} photos")
        await asyncio.get_running_loop().run_in_executor(None, sess.close)


async def main():
    server = await asyncio.start_server(handle, HOST, PORT)
    log(f"listening on {HOST}:{PORT}; allowed logins: {len(ALLOWED)}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
