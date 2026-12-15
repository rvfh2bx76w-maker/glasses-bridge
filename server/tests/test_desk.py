"""The desk API the SPG Glasses tab uses: state, CORS for SPG only, and actions on the live job."""
import asyncio, io, json
import pytest
import desk
from testkit import Link, Service, Stub, http_get

LOGIN = Service.LOGIN
SPG = "https://evo-x1.taild0def2.ts.net:8780"


# --------------------------------------------------------------------------- pure parts
def test_parse_actions():
    mods = {"list-it": {}, "make-a-part": {}}
    assert desk.parse(b'{"action":"cmd","name":"Go"}', mods) == ("message", {"type": "cmd", "payload": {"name": "go"}})
    assert desk.parse(b'{"action":"answer","text":"  Use   mine "}', mods) == \
        ("message", {"type": "speech", "payload": {"text": "Use mine", "final": True}})
    assert desk.parse(b'{"action":"module","name":"list-it"}', mods) == \
        ("message", {"type": "cmd", "payload": {"name": "module", "arg": "list-it"}})
    assert desk.parse(b'{"action":"say","text":"hi"}', mods) == ("say", "hi")
    assert desk.parse(b'{"action":"read-screen"}', mods) == ("read-screen", None)
    for bad in (b'{"action":"cmd","name":"format-disk"}', b'{"action":"module","name":"nope"}',
                b'{"action":"answer","text":"   "}', b'{"action":"say","text":"' + b"x" * 400 + b'"}',
                b'not json', b'[1]', b'{"action":"post-it"}'):
        with pytest.raises(ValueError):
            desk.parse(bad, mods)


def test_cors_only_for_listed_origins():
    allowed = desk.origins({})
    assert desk.cors_headers(SPG, allowed)["Access-Control-Allow-Origin"] == SPG
    assert desk.cors_headers(SPG + "/", allowed)["Access-Control-Allow-Origin"] == SPG
    assert desk.cors_headers("https://evil.example", allowed) == {}
    assert desk.cors_headers("", allowed) == {}
    assert desk.origins({"desk_origins": ["https://a:1/"]}) == ("https://a:1",)


# --------------------------------------------------------------------------- service
@pytest.fixture
def svc(tmp_path):
    stub = Stub()
    s = Service(stub, folder=tmp_path).start()
    yield s
    s.stop()
    stub.stop()


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


async def request(port, method, path, login=LOGIN, origin=None, body=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    b = json.dumps(body).encode() if isinstance(body, dict) else (body or b"")
    head = f"{method} {path} HTTP/1.1\r\nHost: test\r\nTailscale-User-Login: {login}\r\nConnection: close\r\n"
    if origin:
        head += f"Origin: {origin}\r\n"
    if b or method == "POST":
        head += f"Content-Type: application/json\r\nContent-Length: {len(b)}\r\n"
    w.write(head.encode() + b"\r\n" + b)
    await w.drain()
    raw = await r.read()
    w.close()
    h, _, payload = raw.partition(b"\r\n\r\n")
    lines = h.decode().split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:] if ":" in ln)}
    return int(lines[0].split()[1]), headers, payload


def jpeg():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (40, 90, 200)).save(buf, "JPEG")
    return buf.getvalue()


def test_state_and_cors(svc):
    async def go():
        code, h, body = await request(svc.port, "GET", "/desk/state.json", origin=SPG)
        st = json.loads(body)
        assert code == 200 and h["access-control-allow-origin"] == SPG
        assert st["phase"] == "idle" and st["phone"]["control"] is False and st["jobs"] == []
        assert {m["id"] for m in st["modules"]} >= {"list-it", "make-a-part", "read-screen"}
        code, h, _ = await request(svc.port, "GET", "/desk/state.json", origin="https://evil.example")
        assert code == 200 and "access-control-allow-origin" not in h     # the browser can't read it
        code, _, _ = await request(svc.port, "GET", "/desk/state.json", login="stranger@example.com", origin=SPG)
        assert code == 403
        code, h, _ = await request(svc.port, "OPTIONS", "/desk/cmd", login="", origin=SPG)
        assert code == 204 and "POST" in h["access-control-allow-methods"]
        code, _, _ = await request(svc.port, "OPTIONS", "/desk/cmd", login="", origin="https://evil.example")
        assert code == 403
    run(go())


def test_cmd_refusals(svc):
    async def go():
        code, _, body = await request(svc.port, "POST", "/desk/cmd", origin="https://evil.example",
                                      body={"action": "cmd", "name": "go"})
        assert code == 403 and "can't send" in json.loads(body)["error"]
        code, _, _ = await request(svc.port, "GET", "/desk/cmd", origin=SPG)
        assert code == 405
        code, _, body = await request(svc.port, "POST", "/desk/cmd", origin=SPG, body={"action": "cmd", "name": "rm"})
        assert code == 400 and "don't know" in json.loads(body)["error"]
        code, _, body = await request(svc.port, "POST", "/desk/cmd", origin=SPG, body={"action": "say", "text": "hi"})
        assert code == 409 and "phone isn't connected" in json.loads(body)["error"]
        code, _, body = await request(svc.port, "POST", "/desk/cmd", origin=SPG, body={"action": "read-screen"})
        assert code == 409 and "video link" in json.loads(body)["error"]
        code, _, _ = await request(svc.port, "POST", "/desk/cmd", origin=SPG, body=b"x" * 5000)
        assert code == 413
    run(go())


def test_desk_finishes_a_glasses_job(svc):
    """The glasses start a list-it job; the desk answers go and yes; the glasses hear the result."""
    async def go():
        c = await Link.open(svc.port, "/control", LOGIN)
        seen = []
        await c.send("hello", {"app": "test", "version": "0.4.1",
                               "capabilities": {"inputs": True, "speech": True, "signing_expires": 1.9e9}})
        await c.expect(lambda m: m["type"] == "welcome", 5, seen)

        async def cmd(body):
            code, h, b = await request(svc.port, "POST", "/desk/cmd", origin=SPG, body=body)
            assert code == 200 and h["access-control-allow-origin"] == SPG, b
            return json.loads(b)

        r = await cmd({"action": "module", "name": "list-it"})
        assert r["phase"] == "capture" and r["module"] == "list-it"
        for _ in range(3):
            await c.send_binary(3, jpeg(), flags=1)
        await c.expect(lambda m: m["type"] == "state" and m["payload"].get("photos") == 3, 5, seen)
        await cmd({"action": "cmd", "name": "done"})
        await cmd({"action": "answer", "text": "a blue coffee mug, no chips. done"})
        await c.expect(lambda m: m["type"] == "state" and m["payload"]["phase"] == "readback", 20, seen)

        st = json.loads((await request(svc.port, "GET", "/desk/state.json", origin=SPG))[2])
        assert st["phase"] == "readback" and "Blue mug" in st["readback"]["speech"]
        assert st["phone"]["app_version"] == "0.4.1" and st["phone"]["signing_expires"] == 1.9e9
        assert st["jobs"][0]["status"] == "waiting" and st["jobs"][0]["module"] == "list-it"
        assert [w["id"] for w in st["waiting"]] == [st["jobs"][0]["id"]]
        assert st["current"] == st["jobs"][0]["id"]
        summary = svc.dir / "data" / "desk_summary.json"
        for _ in range(40):
            sm = json.loads(summary.read_text()) if summary.exists() else {}
            if sm.get("waiting"):
                break
            await asyncio.sleep(0.1)
        assert sm["phone"]["control"] is True and sm["waiting"][0]["module"] == "list-it" and sm["at"] > 0

        r = await cmd({"action": "cmd", "name": "go"})
        assert r["phase"] == "confirm_go"
        await cmd({"action": "answer", "text": "yes"})
        done = await c.expect(lambda m: m["type"] == "job" and m["payload"]["status"] == "done", 15, seen)
        assert "Ready to post" in done["payload"]["result"]["text"]
        st = json.loads((await request(svc.port, "GET", "/desk/state.json", origin=SPG))[2])
        assert st["waiting"] == [] and st["phase"] == "idle"

        await cmd({"action": "say", "text": "Desk says hello"})
        await c.expect(lambda m: m["type"] == "say" and m["payload"]["text"] == "Desk says hello", 5, seen)
        await c.close()
    run(go())
