"""End-to-end tests: the real bridge service in a child process, a fake phone, stub models and list-it."""
import asyncio, json, shutil, time
import pytest
import testkit
from testkit import Link, Service, Stub, http_get

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
LOGIN = Service.LOGIN


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    return testkit.make_screen_clip(folder=tmp_path_factory.mktemp("clip"))


@pytest.fixture
def svc(tmp_path):
    stub = Stub()
    s = Service(stub, folder=tmp_path).start()
    yield s
    s.stop()
    stub.stop()


async def seek(link, pred, timeout, seen):
    """Match against what already came in, then wait for more."""
    for m in list(seen):
        if pred(m):
            return m
    return await link.expect(pred, timeout, seen)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


def test_health_open_and_full(svc):
    async def go():
        code, body = await http_get(svc.port, "/health")
        h = json.loads(body)
        assert code == 200 and h["ok"] and h["allowed"] is False and "phone" not in h
        code, body = await http_get(svc.port, "/health", LOGIN)
        h = json.loads(body)
        assert h["allowed"] and h["phone"] == {"media": False, "control": False}
        assert h["modules"]["list-it"] is True and h["modules"]["make-a-part"] is False
    run(go())


def test_refuses_unknown_login(svc):
    async def go():
        for path in ("/", "/jobs.json", "/status.json", "/control/status.json", "/logs.txt"):
            code, _ = await http_get(svc.port, path, "stranger@example.com")
            assert code == 403, path
        with pytest.raises(ConnectionRefusedError):
            await Link.open(svc.port, "/control", "stranger@example.com")
        with pytest.raises(ConnectionRefusedError):
            await Link.open(svc.port, "/glasses", "")
    run(go())


def test_pages_answer(svc):
    async def go():
        for path in ("/", "/conductor", "/status.json", "/control/status.json", "/screen/status.json",
                     "/jobs.json", "/logs.txt"):
            code, _ = await http_get(svc.port, path, LOGIN)
            assert code == 200, path
        code, _ = await http_get(svc.port, "/jobs/../config.json", LOGIN)
        assert code == 404
    run(go())


def test_welcome_after_hello(svc):
    async def go():
        c = await Link.open(svc.port, "/control", LOGIN)
        await c.send("hello", {"app": "test", "capabilities": {"inputs": True}})
        w = await c.expect(lambda m: m["type"] == "welcome")
        ids = [m["id"] for m in w["payload"]["modules"]]
        assert "list-it" in ids and "read-screen" in ids
        assert w["payload"]["server_version"]
        await c.close()
    run(go())


@needs_ffmpeg
def test_read_screen_end_to_end(svc, clip):
    """Video in, capture, stack, vision model, result back to the phone, spoken, and kept as a job."""
    async def go():
        c = await Link.open(svc.port, "/control", LOGIN)
        await c.send("hello", {"app": "test", "capabilities": {}})
        g = await Link.open(svc.port, "/glasses", LOGIN)
        await g.send("hello", {"app": "test", "video": {"fps": 15}})
        streamer = asyncio.get_running_loop().create_task(testkit.stream_clip(g, clip, loop_for=6))
        await asyncio.sleep(1.0)
        await g.send("screen.capture", {"seconds": 2})
        res = await g.expect(lambda m: m["type"] == "screen.result", timeout=60)
        p = res["payload"]
        assert p["state"] == "done", p
        assert "HELLO GLASSES 42" in p["text"]
        assert p["spoken"] is True
        seen = []
        say = await c.expect(lambda m: m["type"] == "say" and "screen says" in m["payload"]["text"], 10, seen)
        assert "HELLO GLASSES 42" in say["payload"]["text"]
        job = await seek(c, lambda m: m["type"] == "job" and m["payload"]["module"] == "read-screen"
                         and m["payload"]["status"] == "done", 10, seen)
        img = [s["image"] for s in job["payload"]["steps"] if s.get("image")]
        assert img
        code, body = await http_get(svc.port, img[0], LOGIN)
        assert code == 200 and body[:4] == b"\x89PNG"
        code, body = await http_get(svc.port, "/jobs.json", LOGIN)
        assert json.loads(body)["jobs"][0]["module"] == "read-screen"
        streamer.cancel()
        await g.close(); await c.close()
    run(go())


@needs_ffmpeg
def test_capture_finishes_when_stream_pauses(svc, clip):
    """Regression: a capture used to wait until the phone disconnected if no more frames came."""
    async def go():
        g = await Link.open(svc.port, "/glasses", LOGIN)
        await testkit.stream_clip(g, clip)          # 3 s of video, then the stream stops
        t0 = time.time()
        await g.send("screen.capture", {"seconds": 2})
        res = await g.expect(lambda m: m["type"] == "screen.result", timeout=40)
        assert time.time() - t0 < 30
        assert res["payload"]["state"] in ("done", "failed")
        await g.close()
    run(go())


def test_capture_without_video_asks_for_stream_and_explains(svc):
    async def go():
        c = await Link.open(svc.port, "/control", LOGIN)
        await c.send("hello", {"app": "test", "capabilities": {}})
        g = await Link.open(svc.port, "/glasses", LOGIN)
        await g.send("screen.capture", {"seconds": 2})
        await c.expect(lambda m: m["type"] == "stream" and m["payload"].get("on") is True, 5)
        res = await g.expect(lambda m: m["type"] == "screen.result", timeout=20)
        assert res["payload"]["state"] == "failed"
        assert "video" in res["payload"]["error"].lower()
        await c.expect(lambda m: m["type"] == "say" and "couldn't read" in m["payload"]["text"], 5)
        await g.close(); await c.close()
    run(go())


def test_list_it_job_timeline(svc):
    """Wake, list it, 3 photos, describe, readback, go, yes: every step lands in one job."""
    async def go():
        c = await Link.open(svc.port, "/control", LOGIN)
        seen = []
        await c.send("hello", {"app": "test", "capabilities": {"inputs": True, "speech": True}})
        await c.send("input", {"kind": "capture", "press": "doublePress"})
        await c.expect(lambda m: m["type"] == "state" and m["payload"]["phase"] == "choose", 5, seen)
        await c.send("speech", {"text": "list it", "final": True, "seq": 1})
        await c.expect(lambda m: m["type"] == "state" and m["payload"]["phase"] == "capture", 5, seen)
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (200, 40, 40)).save(buf, "JPEG")
        jpg = buf.getvalue()
        for _ in range(3):
            await c.send_binary(3, jpg, flags=1)
        await c.expect(lambda m: m["type"] == "state" and m["payload"].get("photos") == 3, 5, seen)
        await c.send("speech", {"text": "done", "final": True, "seq": 2})
        await c.expect(lambda m: m["type"] == "state" and m["payload"]["phase"] == "describe", 5, seen)
        await c.send("speech", {"text": "a blue coffee mug, no chips. done", "final": True, "seq": 3})
        await c.expect(lambda m: m["type"] == "state" and m["payload"]["phase"] == "readback", 20, seen)
        await c.send("speech", {"text": "go", "final": True, "source": "tap"})   # app button: no seq
        await c.expect(lambda m: m["type"] == "state" and m["payload"]["phase"] == "confirm_go", 5, seen)
        await c.send("speech", {"text": "yes", "final": True, "source": "tap"})
        job = await seek(c, lambda m: m["type"] == "job" and m["payload"]["status"] == "done", 15, seen)
        j = job["payload"]
        kinds = [s["kind"] for s in j["steps"]]
        assert j["module"] == "list-it" and j["title"] == "List it"
        assert kinds.count("photo") == 3 and "heard" in kinds and "readback" in kinds
        assert "Ready to post" in j["result"]["text"]
        code, body = await http_get(svc.port, j["steps"][[s["kind"] for s in j["steps"]].index("photo")]["image"], LOGIN)
        assert code == 200 and body[:2] == b"\xff\xd8"
        await c.close()
    run(go())


def test_jobs_survive_restart(tmp_path):
    stub = Stub()
    s = Service(stub, folder=tmp_path).start()
    try:
        async def go():
            c = await Link.open(s.port, "/control", LOGIN)
            await c.send("hello", {"app": "test", "capabilities": {}})
            await c.send("input", {"kind": "capture", "press": "doublePress"})
            await c.send("speech", {"text": "list it", "final": True, "seq": 1})
            await c.expect(lambda m: m["type"] == "job", 5)
            await c.close()
        run(go())
        s.stop()
        s.start()
        code, body = run(http_get(s.port, "/jobs.json", LOGIN))
        jobs = json.loads(body)["jobs"]
        assert jobs and jobs[0]["module"] == "list-it" and jobs[0]["status"] == "stopped"
    finally:
        s.stop(); stub.stop()


def test_reconnect_churn_leaves_no_empty_sessions(svc):
    async def go():
        for _ in range(25):
            g = await Link.open(svc.port, "/glasses", LOGIN)
            c = await Link.open(svc.port, "/control", LOGIN)
            await g.close(); await c.close()
        await asyncio.sleep(1.5)
        code, body = await http_get(svc.port, "/health", LOGIN)
        assert json.loads(body)["ok"]
    run(go())
    sessions = svc.dir / "data" / "sessions"
    assert not any(sessions.iterdir()), list(sessions.iterdir())
    assert "error" not in svc.log().lower()


def test_new_control_link_replaces_old(svc):
    async def go():
        a = await Link.open(svc.port, "/control", LOGIN)
        b = await Link.open(svc.port, "/control", LOGIN)
        await asyncio.wait_for(a.closed.wait(), 5)
        await b.send("hello", {"app": "test", "capabilities": {}})
        await b.expect(lambda m: m["type"] == "welcome", 5)
        await b.close()
    run(go())


@needs_ffmpeg
def test_soak_reconnects_with_video(svc, clip):
    """200 reconnects, a third of them with video, plus Read screen now and then: memory stays flat."""
    async def go():
        base = None
        for i in range(200):
            g = await Link.open(svc.port, "/glasses", LOGIN)
            c = await Link.open(svc.port, "/control", LOGIN)
            await c.send("hello", {"app": "soak", "capabilities": {}})
            if i % 3 == 0:
                await testkit.stream_clip(g, clip, pace=False)
            if i % 40 == 0:
                await g.send("screen.capture", {"seconds": 1})
                await g.expect(lambda m: m["type"] == "screen.result", timeout=40)
            await g.close(); await c.close()
            if i == 20:
                await asyncio.sleep(0.5); base = svc.rss_mb()
        await asyncio.sleep(1.0)
        end = svc.rss_mb()
        code, body = await http_get(svc.port, "/health", LOGIN)
        assert json.loads(body)["ok"]
        return base, end
    base, end = asyncio.run(asyncio.wait_for(go(), 400))
    assert end is not None and base is not None
    assert end - base < 40, (base, end)
    assert "Traceback" not in svc.log()


def test_retention_removes_old_sessions(tmp_path):
    stub = Stub()
    s = Service(stub, folder=tmp_path, extra_config={"keep_days": 1})
    old = tmp_path / "data" / "sessions" / "20200101-000000"
    old.mkdir(parents=True)
    (old / "video.h265").write_bytes(b"x" * 10)
    import os
    os.utime(old, (0, 0))
    s.start()
    try:
        deadline = time.time() + 10
        while old.exists() and time.time() < deadline:
            time.sleep(0.2)
        assert not old.exists()
    finally:
        s.stop(); stub.stop()


@needs_ffmpeg
def test_read_screen_by_voice_after_wake(svc, clip):
    """Hands-free: double-press to wake, say "read the screen", hear the text back."""
    async def go():
        c = await Link.open(svc.port, "/control", LOGIN)
        await c.send("hello", {"app": "test", "capabilities": {}})
        g = await Link.open(svc.port, "/glasses", LOGIN)
        await g.send("hello", {"app": "test", "video": {"fps": 15}})
        streamer = asyncio.get_running_loop().create_task(testkit.stream_clip(g, clip, loop_for=8))
        seen = []
        await c.send("input", {"kind": "capture", "press": "doublePress"})
        ready = await seek(c, lambda m: m["type"] == "say" and m["payload"]["text"].startswith("Ready"), 10, seen)
        assert "read the screen" in ready["payload"]["text"]
        await asyncio.sleep(1.0)
        await c.send("speech", {"text": "Read the screen, please.", "final": True})
        say = await seek(c, lambda m: m["type"] == "say" and "screen says" in m["payload"]["text"], 60, seen)
        assert "HELLO GLASSES 42" in say["payload"]["text"]
        states = [m["payload"]["phase"] for m in seen if m["type"] == "state"]
        assert states and states[-1] == "idle"
        streamer.cancel()
        await g.close(); await c.close()
    run(go())


def test_home_screen_web_app(svc):
    async def go():
        code, body = await http_get(svc.port, "/manifest.webmanifest")   # no login needed
        assert code == 200
        m = json.loads(body)
        assert m["display"] == "standalone" and m["start_url"] == "/"
        for icon in m["icons"]:
            code, png = await http_get(svc.port, icon["src"])
            assert code == 200 and png[:8] == b"\x89PNG\r\n\x1a\n", icon["src"]
        code, png = await http_get(svc.port, "/apple-touch-icon.png")
        assert code == 200 and png[:4] == b"\x89PNG"
        code, page = await http_get(svc.port, "/", LOGIN)
        assert code == 200 and b'rel=manifest href="/manifest.webmanifest"' in page
        assert b"apple-touch-icon" in page
        code, _ = await http_get(svc.port, "/static/../config.json")
        assert code == 403
    run(go())
