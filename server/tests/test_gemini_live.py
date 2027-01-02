"""Offline tests for the Gemini Live bridge: a mock Gemini BidiGenerateContent server (wsproto) and the
real bridge service in a child process, with a fake iPhone on /live. No network, no real key."""
import asyncio, base64, json, os, struct
import pytest
import gemini_live, wsclient, wsproto
from testkit import Link, Service, Stub, http_get

LOGIN = Service.LOGIN
KEY = "test-key"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


# --------------------------------------------------------------------------- mock Gemini
class MockGemini:
    """Speaks just enough of BidiGenerateContent: records what it gets, sends what a test tells it to."""

    def __init__(self):
        self.received = []                 # parsed JSON messages from the bridge
        self.headers = {}
        self.target = None
        self.close_code = None
        self.connections = 0
        self.inbox = asyncio.Queue()
        self.closed = asyncio.Event()
        self.w = None
        self.server = None
        self.auto_setup = True

    async def start(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}/mock"
        return self

    async def stop(self):
        self.server.close()
        if self.w:
            self.w.close()

    async def _handle(self, reader, writer):
        req = await wsproto.read_request(reader)
        if not req:
            return
        _, self.target, self.headers = req
        await wsproto.handshake(writer, self.headers)
        self.w = writer
        self.connections += 1
        try:
            while True:
                op, data = await wsproto.read_frame(reader)
                if op == 0x8:
                    self.close_code = int.from_bytes(data[:2], "big") if len(data) >= 2 else None
                    writer.write(wsproto.frame(0x8, data[:2]))
                    await writer.drain()
                    break
                if op in (0x1, 0x2):
                    msg = json.loads(data)
                    self.received.append(msg)
                    await self.inbox.put(msg)
                    if "setup" in msg and self.auto_setup:
                        await self.send({"setupComplete": {}}, binary=True)   # Gemini uses binary frames
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed.set()
            writer.close()

    async def send(self, obj, binary=False):
        self.w.write(wsproto.frame(0x2 if binary else 0x1, json.dumps(obj).encode()))
        await self.w.drain()

    async def expect(self, key, timeout=10):
        """The next message from the bridge that has this top-level key."""
        end = asyncio.get_running_loop().time() + timeout
        while True:
            left = end - asyncio.get_running_loop().time()
            if left <= 0:
                raise AssertionError(f"mock Gemini never got {key!r}; got {[list(m) for m in self.received]}")
            m = await asyncio.wait_for(self.inbox.get(), left)
            if key in m:
                return m


# --------------------------------------------------------------------------- fake iPhone on /live
class LiveLink(Link):
    """Link that also keeps binary frames, as {"type": "__bin__", "data": bytes}."""

    async def _pump(self):
        try:
            while True:
                op, data = await wsproto.read_frame(self.r)
                if op == 0x8:
                    break
                if op == 0x1:
                    await self.inbox.put(json.loads(data))
                elif op == 0x2:
                    await self.inbox.put({"type": "__bin__", "data": data})
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            self.closed.set()

    async def say(self, obj):
        self.w.write(wsproto.client_frame(0x1, json.dumps(obj).encode()))
        await self.w.drain()

    async def binary(self, data):
        self.w.write(wsproto.client_frame(0x2, data))
        await self.w.drain()

    async def get(self, type_, timeout=10, seen=None):
        return await self.expect(lambda m: m["type"] == type_, timeout, seen)


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.stop()


def make_service(stub, tmp_path, url, key=KEY):
    svc = Service(stub, folder=tmp_path)
    svc.env["GB_GEMINI_LIVE_URL"] = url
    if key is None:
        svc.env.pop("GEMINI_API_KEY", None)
    else:
        svc.env["GEMINI_API_KEY"] = key
    return svc.start()


async def open_ready(svc, mock, **start):
    """Phone connects, says start, and waits for ready."""
    phone = await LiveLink.open(svc.port, "/live", LOGIN)
    await phone.say({"type": "start", **start})
    ready = await phone.get("ready")
    return phone, ready


# --------------------------------------------------------------------------- the whole call
def test_live_end_to_end(stub, tmp_path):
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            # 7. welcome advertises it, health is quiet before a call
            c = await Link.open(svc.port, "/control", LOGIN)
            await c.send("hello", {"app": "test", "capabilities": {}})
            w = await c.expect(lambda m: m["type"] == "welcome")
            assert "live" in w["payload"]["features"]
            assert w["payload"]["server_version"] == "0.9.0"
            code, body = await http_get(svc.port, "/health", LOGIN)
            assert json.loads(body)["live"] == {"active": False}
            code, body = await http_get(svc.port, "/health")            # anyone: no detail
            assert "live" not in json.loads(body)

            # 1. start -> Gemini gets setup -> phone gets ready
            phone = await LiveLink.open(svc.port, "/live", LOGIN)
            await phone.say({"type": "start"})
            setup = (await mock.expect("setup"))["setup"]
            assert setup["model"] == "models/gemini-4-live"
            assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
            assert (setup["generationConfig"]["speechConfig"]["voiceConfig"]
                    ["prebuiltVoiceConfig"]["voiceName"]) == "Aoede"
            assert setup["inputAudioTranscription"] == {} and setup["outputAudioTranscription"] == {}
            assert "Mike" in setup["systemInstruction"]["parts"][0]["text"]
            names = {f["name"] for f in setup["tools"][0]["functionDeclarations"]}
            assert names == {"start_module", "read_screen", "get_status", "list_projects", "list_chats",
                             "take_photo", "ask_agy", "ask_claude", "ask_ai", "set_ai"}
            ready = await phone.get("ready")
            assert ready["model"] == "gemini-4-live" and ready["voice"] == "Aoede"
            assert mock.headers.get("x-goog-api-key") == KEY
            assert f"key={KEY}" in mock.target
            code, body = await http_get(svc.port, "/health", LOGIN)
            assert json.loads(body)["live"] == {"active": True}

            # 2. microphone audio
            pcm = bytes(range(256)) * 4
            await phone.binary(b"\x01" + pcm)
            m = (await mock.expect("realtimeInput"))["realtimeInput"]
            assert m["audio"]["mimeType"] == "audio/pcm;rate=16000"
            assert base64.b64decode(m["audio"]["data"]) == pcm

            # 3. camera still
            jpeg = b"\xff\xd8\xff\xe0fakejpeg\xff\xd9"
            await phone.binary(b"\x02" + jpeg)
            m = (await mock.expect("realtimeInput"))["realtimeInput"]
            assert m["video"]["mimeType"] == "image/jpeg"
            assert base64.b64decode(m["video"]["data"]) == jpeg

            # typed text
            await phone.say({"type": "text", "text": "what time is it"})
            assert (await mock.expect("realtimeInput"))["realtimeInput"] == {"text": "what time is it"}

            # 4. Gemini talks back: audio, both transcripts, interrupted, turn complete
            voice = struct.pack("<8h", 0, 100, -100, 32767, -32768, 5, 6, 7)
            await mock.send({"serverContent": {
                "modelTurn": {"parts": [
                    {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(voice).decode()}},
                    {"text": "ignored text part"}]},
                "inputTranscription": {"text": "what time is it"},
                "outputTranscription": {"text": "It is noon."},
                "interrupted": True, "turnComplete": True}}, binary=True)
            audio = await phone.get("__bin__")
            assert audio["data"] == b"\x03" + voice
            seen = []
            t1 = await phone.get("transcript", seen=seen)
            t2 = await phone.get("transcript", seen=seen)
            assert (t1["role"], t1["text"]) == ("user", "what time is it")
            assert (t2["role"], t2["text"]) == ("model", "It is noon.")
            await phone.get("interrupted")
            await phone.get("turn_complete")

            # 5. tool call: get_status runs here, Gemini gets the answer, the phone is told
            await mock.send({"toolCall": {"functionCalls": [{"id": "fc-1", "name": "get_status", "args": {}}]}})
            tool_seen = []
            await phone.expect(lambda m: m["type"] == "tool" and m["status"] == "running", 10, tool_seen)
            done = await phone.expect(lambda m: m["type"] == "tool" and m["status"] == "done", 10, tool_seen)
            assert done["name"] == "get_status" and done["summary"]
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"]
            assert len(resp) == 1 and resp[0]["id"] == "fc-1" and resp[0]["name"] == "get_status"
            result = resp[0]["response"]["result"]
            assert result["phase"] == "idle" and result["recent_jobs"] == []

            # gemini asks for something we don't have: an error result, not a crash
            await mock.send({"toolCall": {"functionCalls": [
                {"id": "fc-2", "name": "launch_missiles", "args": {}},
                {"id": "fc-3", "name": "start_module", "args": {"module": "nope"}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"]
            assert [r["id"] for r in resp] == ["fc-2", "fc-3"]
            assert all("error" in r["response"]["result"] for r in resp)
            err = await phone.expect(lambda m: m["type"] == "tool" and m["status"] == "error")
            assert err["name"] == "launch_missiles"

            # goAway
            await mock.send({"goAway": {"timeLeft": "30s"}})
            assert (await phone.get("go_away"))["detail"] == "30s"

            # 6. stop -> clean close (1000) -> phone told
            await phone.say({"type": "stop"})
            await phone.get("stopped")
            await asyncio.wait_for(mock.closed.wait(), 5)
            assert mock.close_code == 1000
            for _ in range(50):
                code, body = await http_get(svc.port, "/health", LOGIN)
                if json.loads(body)["live"] == {"active": False}:
                    break
                await asyncio.sleep(0.1)
            assert json.loads(body)["live"] == {"active": False}
            await phone.close()
            await c.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_start_module_tool_runs_the_conductor(stub, tmp_path):
    """Gemini asks for list-it: the conductor starts it, the control phone hears the prompt."""
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            c = await Link.open(svc.port, "/control", LOGIN)
            await c.send("hello", {"app": "test", "capabilities": {}})
            await c.expect(lambda m: m["type"] == "welcome")
            phone, _ = await open_ready(svc, mock)
            await mock.expect("setup")
            await mock.send({"toolCall": {"functionCalls": [
                {"id": "m1", "name": "start_module", "args": {"module": "list-it"}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]
            assert resp["response"]["result"]["started"] == "list-it"
            state = await c.expect(lambda m: m["type"] == "state" and m["payload"].get("module") == "list-it")
            assert state["payload"]["phase"] == "capture"
            # read_screen with no video link is an error result, and says why
            await mock.send({"toolCall": {"functionCalls": [{"id": "r1", "name": "read_screen", "args": {}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]
            assert "video link" in resp["response"]["result"]["error"]
            await phone.close(); await c.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_start_overrides_and_validation(stub, tmp_path):
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            phone, ready = await open_ready(svc, mock, voice="Puck", model="models/gemini-live-2")
            setup = (await mock.expect("setup"))["setup"]
            assert setup["model"] == "models/gemini-live-2"
            assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Puck"
            assert (ready["model"], ready["voice"]) == ("gemini-live-2", "Puck")
            # a second start on a live call only repeats ready: one connection, one setup
            await phone.say({"type": "start", "voice": "Kore"})
            again = await phone.get("ready")
            assert again["voice"] == "Puck" and mock.connections == 1
            await phone.close()
            # junk names fall back to the defaults instead of reaching Gemini
            p2 = await LiveLink.open(svc.port, "/live", LOGIN)
            await p2.say({"type": "start", "voice": 'x"}],"evil":[{"', "model": "../../etc"})
            await p2.get("ready")
            setup = (await mock.expect("setup"))["setup"]
            assert setup["model"] == "models/gemini-4-live"
            assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Aoede"
            await p2.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_input_dropped_until_ready_and_junk_ignored(stub, tmp_path):
    async def go():
        mock = await MockGemini().start()
        mock.auto_setup = False
        svc = make_service(stub, tmp_path, mock.url)
        try:
            phone = await LiveLink.open(svc.port, "/live", LOGIN)
            await phone.binary(b"\x01" + b"early")             # no call yet: dropped, not an error
            await phone.say({"type": "text", "text": "hello?"})
            await phone.say({"type": "start"})
            await mock.expect("setup")
            await phone.binary(b"\x01" + b"before-ready")       # Gemini hasn't said setupComplete yet
            await phone.binary(b"\x09" + b"unknown kind")
            await phone.binary(b"")
            await phone.w.drain()
            await mock.send({"setupComplete": {}})
            await phone.get("ready")
            await phone.binary(b"\x01" + b"after-ready")
            m = await mock.expect("realtimeInput")
            assert base64.b64decode(m["realtimeInput"]["audio"]["data"]) == b"after-ready"
            assert [k for k in mock.received if "realtimeInput" in k and "audio" in k["realtimeInput"]].__len__() == 1
            await phone.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_gemini_hangs_up_phone_is_told(stub, tmp_path):
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            phone, _ = await open_ready(svc, mock)
            mock.w.write(wsproto.frame(0x8, struct.pack(">H", 1011) + b"quota"))
            await mock.w.drain()
            err = await phone.get("error")
            assert "1011" in err["message"] and "quota" in err["message"]
            for _ in range(50):
                _, body = await http_get(svc.port, "/health", LOGIN)
                if json.loads(body)["live"] == {"active": False}:
                    break
                await asyncio.sleep(0.1)
            assert json.loads(body)["live"] == {"active": False}
            await phone.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_phone_drop_closes_gemini(stub, tmp_path):
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            phone, _ = await open_ready(svc, mock)
            phone.w.close()                                    # no goodbye: the phone just goes away
            await asyncio.wait_for(mock.closed.wait(), 10)
            assert mock.close_code == 1000
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_gemini_unreachable_and_no_key(stub, tmp_path):
    async def go():
        (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
        dead = await MockGemini().start()
        url = dead.url
        await dead.stop()                                       # nothing listens there now
        await asyncio.sleep(0.05)
        svc = make_service(stub, tmp_path / "a", url)
        try:
            phone = await LiveLink.open(svc.port, "/live", LOGIN)
            await phone.say({"type": "start"})
            err = await phone.get("error")
            assert "Gemini Live" in err["message"] and KEY not in err["message"]
            await phone.close()
        finally:
            svc.stop()
        # no key in the environment and no estate vault client: refused, nothing is sent to Gemini
        mock = await MockGemini().start()
        s2 = Service(stub, folder=tmp_path / "b")
        s2.env["GB_GEMINI_LIVE_URL"] = mock.url
        s2.env.pop("GEMINI_API_KEY", None)
        s2.env["USERPROFILE"] = str(tmp_path / "nohome")
        s2.start()
        try:
            phone = await LiveLink.open(s2.port, "/live", LOGIN)
            await phone.say({"type": "start"})
            err = await phone.get("error")
            assert "key" in err["message"].lower()
            assert mock.connections == 0
            await phone.close()
        finally:
            s2.stop()
            await mock.stop()
    run(go())

def test_live_needs_login_and_websocket(stub, tmp_path):
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            with pytest.raises(ConnectionRefusedError):
                await LiveLink.open(svc.port, "/live", "stranger@example.com")
            with pytest.raises(ConnectionRefusedError):
                await LiveLink.open(svc.port, "/live", "")
            code, _ = await http_get(svc.port, "/live", LOGIN)  # plain GET, not an upgrade
            assert code == 400
            assert mock.connections == 0
        finally:
            svc.stop()
            await mock.stop()
    run(go())


# --------------------------------------------------------------------------- wsclient itself
def test_wsclient_parse_url():
    assert wsclient.parse_url("ws://127.0.0.1:9/a?b=1") == (False, "127.0.0.1", 9, "/a?b=1", "127.0.0.1:9")
    assert wsclient.parse_url("wss://example.com/x") == (True, "example.com", 443, "/x", "example.com")
    assert wsclient.parse_url("ws://example.com")[3:] == ("/", "example.com")
    with pytest.raises(wsclient.WSError):
        wsclient.parse_url("http://example.com/")


def test_wsclient_masks_frames_pongs_and_closes():
    """Raw server: checks the handshake headers, that every client frame is masked with fresh
    random bytes, that a ping is answered with a masked pong, and that close(1000) is echoed."""
    seen = {}

    async def go():
        async def handle(reader, writer):
            _, _, h = await wsproto.read_request(reader)
            seen["headers"] = h
            await wsproto.handshake(writer, h)
            masks, ops = [], []

            async def raw_frame():
                b1, b2 = await reader.readexactly(2)
                ln = b2 & 0x7F
                assert b2 & 0x80, "client frame was not masked"
                if ln == 126:
                    ln = struct.unpack(">H", await reader.readexactly(2))[0]
                mask = await reader.readexactly(4)
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(await reader.readexactly(ln)))
                return b1 & 0x0F, mask, data
            writer.write(wsproto.frame(0x9, b"hi"))              # ping first
            await writer.drain()
            for _ in range(4):
                op, mask, data = await raw_frame()
                masks.append(mask); ops.append((op, data))
                if op == 0x8:
                    writer.write(wsproto.frame(0x8, data[:2]))
                    await writer.drain()
                    break
            seen["masks"], seen["ops"] = masks, ops
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        ws = await wsclient.connect(f"ws://127.0.0.1:{port}/p", headers={"X-Test": "1"})
        await ws.send_text("hello")
        await ws.send_bytes(b"\x00\x01\x02")
        # the ping arrives before anything else: recv answers it and then blocks, so push a text back
        task = asyncio.get_running_loop().create_task(ws.recv())
        await asyncio.sleep(0.2)
        await ws.close(1000, "bye")
        task.cancel()
        server.close()
    asyncio.run(asyncio.wait_for(go(), 20))
    h = seen["headers"]
    assert h["upgrade"].lower() == "websocket" and "upgrade" in h["connection"].lower()
    assert len(base64.b64decode(h["sec-websocket-key"])) == 16 and h["x-test"] == "1"
    assert h["host"].startswith("127.0.0.1:") and h["sec-websocket-version"] == "13"
    assert (0xA, b"hi") in seen["ops"]                           # pong carries the ping's payload
    assert (0x1, b"hello") in seen["ops"] and (0x2, b"\x00\x01\x02") in seen["ops"]
    assert seen["ops"][-1][0] == 0x8 and seen["ops"][-1][1][:2] == b"\x03\xe8"
    assert len(set(seen["masks"])) > 1                           # not one fixed mask


def test_wsclient_rejects_bad_handshakes():
    async def go():
        async def refuse(reader, writer):
            await wsproto.read_request(reader)
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            await writer.drain(); writer.close()

        async def bad_accept(reader, writer):
            await wsproto.read_request(reader)
            writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         b"Connection: Upgrade\r\nSec-WebSocket-Accept: AAAA\r\n\r\n")
            await writer.drain(); writer.close()

        for handler, text in ((refuse, "403"), (bad_accept, "Accept")):
            server = await asyncio.start_server(handler, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            with pytest.raises(wsclient.WSError, match=text):
                await wsclient.connect(f"ws://127.0.0.1:{port}/", timeout=5)
            server.close()
        with pytest.raises(wsclient.WSError):                    # nothing listening
            await wsclient.connect(f"ws://127.0.0.1:{port}/", timeout=5)
    asyncio.run(asyncio.wait_for(go(), 20))


def test_wsclient_roundtrip_with_async_context_manager():
    async def go():
        async def echo(reader, writer):
            _, _, h = await wsproto.read_request(reader)
            await wsproto.handshake(writer, h)
            try:
                while True:
                    op, data = await wsproto.read_frame(reader)
                    if op == 0x8:
                        writer.write(wsproto.frame(0x8, data[:2])); await writer.drain(); break
                    writer.write(wsproto.frame(op, data[::-1])); await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            writer.close()
        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with await wsclient.connect(f"ws://127.0.0.1:{port}/") as ws:
            await ws.send_text("abc")
            assert await ws.recv() == (0x1, b"cba")
            big = os.urandom(70000)                              # 64-bit length frames
            await ws.send_bytes(big)
            assert await ws.recv() == (0x2, big[::-1])
        assert ws.closed
        with pytest.raises(wsclient.WSError):
            await ws.send_text("late")
        server.close()
    asyncio.run(asyncio.wait_for(go(), 20))


def test_ask_agy_tool_and_hermes_retired(stub, tmp_path):
    """Gemini calls ask_agy -> POSTs to Helios /api/glasses-voice/turn (and /start if new_chat)."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    calls = []
    status_override: dict = {"code": 200, "body": None}

    class MockHelios(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            calls.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
            code = int(status_override["code"])
            if code != 200:
                raw = json.dumps(status_override["body"] or {"ok": False, "error": "boom"}).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/api/glasses-voice/start":
                resp = {"ok": True, "agent": body.get("agent"), "thread_id": "t-new"}
            else:
                agent = body.get("agent", "antigravity")
                resp = {
                    "ok": True,
                    "agent": agent,
                    "reply": f"{agent} heard: {body.get('text')}",
                    "spoken": f"{agent} heard: {body.get('text')}",
                    "thread_id": "t-123",
                    "via": "mock",
                }
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    httpd = HTTPServer(("127.0.0.1", 0), MockHelios)
    port = httpd.server_address[1]
    thr = threading.Thread(target=httpd.serve_forever, daemon=True)
    thr.start()

    async def go():
        mock = await MockGemini().start()
        svc = Service(stub, folder=tmp_path)
        svc.env["GB_GEMINI_LIVE_URL"] = mock.url
        svc.env["GEMINI_API_KEY"] = KEY
        svc.env["GB_HELIOS_VOICE_URL"] = f"http://127.0.0.1:{port}/api/glasses-voice/turn"
        svc.env["VOICE_BRIDGE_TOKEN"] = "tok-xyz"
        svc.start()
        try:
            phone, _ = await open_ready(svc, mock)
            await mock.expect("setup")

            # ask_agy with new_chat=True calls /start then /turn
            await mock.send({"toolCall": {"functionCalls": [
                {"id": "a1", "name": "ask_agy", "args": {"prompt": "status check", "new_chat": True}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]
            assert resp["id"] == "a1" and resp["name"] == "ask_agy"
            assert resp["response"]["result"]["reply"] == "antigravity heard: status check"
            assert resp["response"]["result"]["thread_id"] == "t-123"
            assert [c["path"] for c in calls] == ["/api/glasses-voice/start", "/api/glasses-voice/turn"]
            assert calls[0]["body"]["new_chat"] is True and calls[0]["body"]["agent"] == "antigravity"
            assert calls[1]["auth"] == "Bearer tok-xyz"

            # ask_hermes is retired: an unknown tool, and Helios is not called
            calls.clear()
            await mock.send({"toolCall": {"functionCalls": [
                {"id": "h1", "name": "ask_hermes", "args": {"prompt": "check queue", "profile": "ops"}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]
            assert resp["id"] == "h1" and "unknown tool" in resp["response"]["result"]["error"]
            assert calls == []

            # empty prompt returns error without hitting Helios
            calls.clear()
            await mock.send({"toolCall": {"functionCalls": [
                {"id": "e1", "name": "ask_agy", "args": {"prompt": "  "}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]
            assert "error" in resp["response"]["result"] and calls == []

            # HTTP error from Helios returns clean error result
            status_override["code"] = 502
            status_override["body"] = {"ok": False, "error": "agent offline"}
            await mock.send({"toolCall": {"functionCalls": [
                {"id": "f1", "name": "ask_agy", "args": {"prompt": "hi"}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]
            assert "502" in resp["response"]["result"]["error"]
            assert "agent offline" in resp["response"]["result"]["error"]

            await phone.close()
        finally:
            svc.stop()
            await mock.stop()
            httpd.shutdown()

    run(go())


def test_ask_agy_unreachable(monkeypatch):
    import gemini_live
    monkeypatch.setenv("GB_HELIOS_VOICE_URL", "http://127.0.0.1:1/api/glasses-voice/turn")
    res, summary = gemini_live.call_helios_voice("antigravity", "hello", timeout=2)
    assert "error" in res and "Antigravity" in res["error"]
    assert summary == "Antigravity unreachable"


def test_ask_claude_sends_fresh_frame(monkeypatch):
    seen = {}

    def fake_run(module, job, msgs, **kw):
        seen["module"], seen["job"], seen["msgs"] = module, job, msgs
        return "It's a Phillips screw.", {"provider": "openrouter", "model": "m"}

    monkeypatch.setattr(gemini_live.router, "run", fake_run)
    res, summary = gemini_live.call_claude("What screw is this?", b"\xff\xd8jpeg")
    assert res == {"answer": "It's a Phillips screw.", "saw_frame": True}
    assert (seen["module"], seen["job"]) == ("live", "ask_claude")
    parts = seen["msgs"][1]["content"]
    assert parts[0]["type"] == "image_url" and parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert parts[1] == {"type": "text", "text": "What screw is this?"}


def test_ask_claude_errors_are_plain(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(gemini_live.router, "run", boom)
    res, _ = gemini_live.call_claude("hi", None)
    assert res == {"error": "Claude didn't answer just now."}
    res, _ = gemini_live.call_claude("   ", None)
    assert "error" in res


def test_frame_goes_stale():
    lb = gemini_live.LiveBridge(bridge=None)
    assert lb.fresh_frame() is None
    lb.note_frame(b"x")
    assert lb.fresh_frame() == b"x"
    lb.last_jpeg_at -= gemini_live.FRAME_MAX_AGE_S + 1
    assert lb.fresh_frame() is None


def test_live_resumes_on_go_away_and_drop(stub, tmp_path):
    """Gemini recycles or drops the connection: the bridge reconnects with the newest resumption
    handle, the phone hears 'resumed' (not an error), and audio flows to the new connection."""
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            phone, _ = await open_ready(svc, mock)
            setup = (await mock.expect("setup"))["setup"]
            assert setup["sessionResumption"] == {}
            assert setup["contextWindowCompression"] == {"slidingWindow": {}}
            await mock.send({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})

            # goAway -> new connection carrying handle h1
            await mock.send({"goAway": {"timeLeft": "10s"}})
            setup2 = (await mock.expect("setup"))["setup"]
            assert setup2["sessionResumption"] == {"handle": "h1"}
            await phone.get("resumed")
            assert mock.connections == 2

            # an unannounced drop -> reconnect again, same conversation
            await mock.send({"sessionResumptionUpdate": {"newHandle": "h2"}})
            await asyncio.sleep(0.1)
            mock.w.close()
            setup3 = (await mock.expect("setup"))["setup"]
            assert setup3["sessionResumption"] == {"handle": "h2"}
            await phone.get("resumed")

            # audio reaches the newest connection
            await phone.binary(b"\x01" + b"\x00\x01" * 160)
            rt = (await mock.expect("realtimeInput"))["realtimeInput"]
            assert rt["audio"]["mimeType"] == "audio/pcm;rate=16000"
            await phone.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())


class RefusingGemini(MockGemini):
    """Closes the socket when setup asks for session resumption, like a model that doesn't offer it."""

    async def _handle(self, reader, writer):
        req = await wsproto.read_request(reader)
        if not req:
            return
        _, self.target, self.headers = req
        await wsproto.handshake(writer, self.headers)
        self.w = writer
        self.connections += 1
        try:
            while True:
                op, data = await wsproto.read_frame(reader)
                if op == 0x8:
                    break
                msg = json.loads(data)
                self.received.append(msg)
                await self.inbox.put(msg)
                if "setup" in msg:
                    if "sessionResumption" in msg["setup"]:
                        writer.write(wsproto.frame(0x8, (1007).to_bytes(2, "big") + b"unknown field"))
                        await writer.drain()
                        break
                    await self.send({"setupComplete": {}}, binary=True)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed.set()
            writer.close()


def test_live_falls_back_when_resumption_refused(stub, tmp_path):
    async def go():
        mock = await RefusingGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            phone, ready = await open_ready(svc, mock)
            assert ready["model"] == "gemini-4-live"
            setups = [m["setup"] for m in mock.received if "setup" in m]
            assert "sessionResumption" in setups[0] and "sessionResumption" not in setups[-1]
            assert mock.connections == 2
            await phone.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_live_closes_a_silent_phone(stub, tmp_path):
    """A phone socket that goes quiet (no audio, no pings) is closed, and its Gemini session with it."""
    async def go():
        mock = await MockGemini().start()
        svc = Service(stub, folder=tmp_path)
        svc.env["GB_GEMINI_LIVE_URL"] = mock.url
        svc.env["GEMINI_API_KEY"] = KEY
        svc.env["GB_LIVE_PHONE_IDLE_S"] = "1.5"
        svc.start()
        try:
            phone, _ = await open_ready(svc, mock)
            await asyncio.wait_for(phone.closed.wait(), 6)
            await asyncio.wait_for(mock.closed.wait(), 6)
        finally:
            svc.stop()
            await mock.stop()
    run(go())


def test_ask_ai_and_set_ai_tools(stub, tmp_path):
    """Gemini hands a question to another AI (through models.json assistants) and can switch who answers."""
    async def go():
        mock = await MockGemini().start()
        svc = make_service(stub, tmp_path, mock.url)
        try:
            phone, _ = await open_ready(svc, mock)
            await mock.expect("setup")
            await mock.send({"toolCall": {"functionCalls": [
                {"id": "q1", "name": "ask_ai", "args": {"assistant": "Chat GPT", "question": "what is this"}}]}})
            r = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]["response"]["result"]
            assert r["assistant"] == "gpt" and "answer" in r
            assert any(c[1].get("model") == "stub-gpt" for c in stub.calls)

            await mock.send({"toolCall": {"functionCalls": [
                {"id": "s1", "name": "set_ai", "args": {"assistant": "claude"}}]}})
            r = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]["response"]["result"]
            assert r["answering_ai"] == "claude" and "ask_ai" in r["note"]

            await mock.send({"toolCall": {"functionCalls": [
                {"id": "q2", "name": "ask_ai", "args": {"assistant": "nobody", "question": "hi"}}]}})
            r = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]["response"]["result"]
            assert "error" in r and "claude" in r["choices"]
            await phone.close()
        finally:
            svc.stop()
            await mock.stop()
    run(go())
