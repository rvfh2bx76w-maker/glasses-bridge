"""piglass with no hardware: fake camera, PNG display, a real WebSocket on localhost."""
import asyncio, io, json, sys
from pathlib import Path

import pytest
from PIL import Image

PI = Path(__file__).resolve().parent.parent
ROOT = PI.parent
sys.path.insert(0, str(PI))
import piglass, display, camera                    # noqa: E402
from phone_sim import PhoneLink                    # noqa: E402


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


async def start(tmp_path, **cfg):
    conf = piglass.Config(tmp_path / "config.json")
    conf.data.update({"ping_s": 0.2, "idle_drop_s": 5, **cfg})
    g = piglass.Glasses(conf, camera.FakeCamera(), display.ImageDisplay(tmp_path / "frames"), log=lambda *_: None)
    await g.start("127.0.0.1", 0)
    return g, f"ws://127.0.0.1:{g.port()}/link"


def test_vendored_wsproto_matches_server():
    assert (PI / "wsproto.py").read_bytes() == (ROOT / "server" / "wsproto.py").read_bytes()


def test_pairing_then_token(tmp_path):
    async def go():
        g, url = await start(tmp_path)
        code = g.pair_code
        with pytest.raises(PermissionError):
            await PhoneLink.open(url, pair_code="000000" if code != "000000" else "111111")
        link = await PhoneLink.open(url, pair_code=code, name="OnePlus 7 Pro")
        token = link.welcome["token"]
        assert link.welcome["device"] == "piglass" and link.welcome["camera"]["still"] == [4608, 2592]
        await link.close()
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["devices"][0]["name"] == "OnePlus 7 Pro"
        assert token not in json.dumps(saved)                 # only the hash is kept
        with pytest.raises(PermissionError):                  # one code, one phone
            await PhoneLink.open(url, pair_code=code)
        again = await PhoneLink.open(url, token=token)
        assert "token" not in again.welcome
        await again.close()
        g.server.close()
    run(go())


def test_pairing_closes_after_window_when_paired(tmp_path):
    async def go():
        g, url = await start(tmp_path, pair_window_s=0,
                             devices=[{"name": "x", "token_sha256": piglass.sha("t"), "paired_at": 0}])
        with pytest.raises(PermissionError, match="pairing is closed"):
            await PhoneLink.open(url, pair_code=g.pair_code)
        link = await PhoneLink.open(url, token="t")
        await link.close()
        g.server.close()
    run(go())


def test_five_wrong_codes_lock_pairing(tmp_path):
    async def go():
        g, url = await start(tmp_path)
        wrong = "000000" if g.pair_code != "000000" else "111111"
        for _ in range(5):
            with pytest.raises(PermissionError):
                await PhoneLink.open(url, pair_code=wrong)
        with pytest.raises(PermissionError, match="pairing is closed"):
            await PhoneLink.open(url, pair_code=g.pair_code)
        g.server.close()
    run(go())


async def paired(tmp_path):
    g, url = await start(tmp_path)
    link = await PhoneLink.open(url, pair_code=g.pair_code)
    return g, url, link


def test_photo_is_a_jpeg_of_the_asked_size(tmp_path):
    async def go():
        g, _, link = await paired(tmp_path)
        meta, jpeg = await link.photo(width=800, height=600, quality=80)
        img = Image.open(io.BytesIO(jpeg))
        assert img.format == "JPEG" and img.size == (800, 600)
        assert meta["bytes"] == len(jpeg) and meta["focus_ok"] is True
        await link.close()
        g.server.close()
    run(go())


def test_preview_streams_and_stops(tmp_path):
    async def go():
        g, _, link = await paired(tmp_path)
        st = await link.request("preview", {"on": True, "fps": 50, "width": 320})
        assert st["payload"]["on"] and st["payload"]["fps"] == 5.0        # capped at preview_max_fps
        frames = 0
        while frames < 3:
            kind, msg = await link.next(5)
            if kind == "bin" and msg[0] == 4:
                assert Image.open(io.BytesIO(msg[3])).size[0] == 320
                frames += 1
        # a photo in the middle of preview still works
        meta, jpeg = await link.photo(width=640, height=360)
        assert Image.open(io.BytesIO(jpeg)).size == (640, 360)
        off = await link.request("preview", {"on": False})
        assert off["payload"]["on"] is False and g.preview_task is None
        await link.close()
        g.server.close()
    run(go())


def test_display_card_draws_light_on_black_and_clears(tmp_path):
    async def go():
        g, _, link = await paired(tmp_path)
        r = await link.say("Print started", "Bambu X1C", "12 min")
        assert r["type"] == "display.state" and r["payload"]["ok"]
        img = g.screen.last
        assert img.size == (1024, 768)
        lit = img.convert("L").point(lambda v: 255 if v > 128 else 0).histogram()[255]
        assert 0 < lit < 1024 * 768 * 0.3                       # mostly black, so see-through
        r = await link.request("display", {"mode": "text", "body": "gone soon", "ttl_ms": 150})
        await asyncio.sleep(0.5)
        assert g.screen.last.getbbox() is None                  # cleared back to all black
        bad = await link.request("display", {"mode": "hologram"})
        assert bad["type"] == "error" and bad["payload"]["code"] == "bad_display"
        await link.close()
        g.server.close()
    run(go())


def test_bad_messages_get_errors_not_a_crash(tmp_path):
    async def go():
        g, _, link = await paired(tmp_path)
        r = await link.request("teleport")
        assert r["type"] == "error" and r["payload"]["code"] == "unknown_type"
        await link.ws.send_text("not json")
        kind, msg = await link.next(5)
        assert msg["type"] == "error" and msg["payload"]["code"] == "bad_message"
        assert (await link.request("ping"))["type"] == "pong"
        st = await link.request("status.get")
        assert st["payload"]["camera_ok"] and st["payload"]["version"] == piglass.VERSION
        await link.close()
        g.server.close()
    run(go())


def test_hello_is_required_first(tmp_path):
    async def go():
        g, url = await start(tmp_path)
        import wsclient
        ws = await wsclient.connect(url)
        await ws.send_text(json.dumps({"v": 1, "type": "capture", "id": "a", "ts": 0, "payload": {}}))
        op, data = await asyncio.wait_for(ws.recv(), 5)
        assert json.loads(data)["payload"]["code"] == "hello_first"
        await ws.close()
        g.server.close()
    run(go())


def test_newer_link_replaces_older(tmp_path):
    async def go():
        g, url, first = await paired(tmp_path)
        token = first.welcome["token"]
        second = await PhoneLink.open(url, token=token)
        with pytest.raises(ConnectionError):
            for _ in range(5):
                await first.next(2)
        assert (await second.request("ping"))["type"] == "pong"
        await second.close()
        g.server.close()
    run(go())


def test_health_endpoint(tmp_path):
    async def go():
        g, _ = await start(tmp_path)
        r, w = await asyncio.open_connection("127.0.0.1", g.port())
        w.write(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
        await w.drain()
        body = (await r.read()).split(b"\r\n\r\n", 1)[1]
        h = json.loads(body)
        assert h["service"] == "piglass" and h["pairing"] is True and h["phone"] is False
        w.close()
        g.server.close()
    run(go())


def test_idle_screen_shows_pair_code(tmp_path):
    async def go():
        g, _ = await start(tmp_path)
        assert g.screen.last.getbbox() is not None              # the code is on the display
        g.server.close()
    run(go())


# ---------------------------------------------------------------- display encoding

def test_flip_mirrors_for_the_half_mirror():
    card = {"mode": "text", "body": "Left"}
    plain = display.render(card, (320, 240), flip="")
    flipped = display.render(card, (320, 240), flip="h")
    assert flipped.tobytes() == plain.transpose(Image.FLIP_LEFT_RIGHT).tobytes()
    assert plain.tobytes() != flipped.tobytes()


def test_rgb565_packing():
    px = lambda c: display.to_rgb565(Image.new("RGB", (1, 1), c))
    assert px((255, 0, 0)) == bytes([0x00, 0xF8])
    assert px((0, 255, 0)) == bytes([0xE0, 0x07])
    assert px((0, 0, 255)) == bytes([0x1F, 0x00])
    assert px((255, 255, 255)) == bytes([0xFF, 0xFF])


@pytest.mark.parametrize("bpp,stride", [(16, 8), (32, 16), (16, 12)])
def test_framebuffer_writes_the_right_bytes(tmp_path, bpp, stride):
    sysfs = tmp_path / "fb0"
    sysfs.mkdir()
    (sysfs / "virtual_size").write_text("4,2\n")
    (sysfs / "bits_per_pixel").write_text(f"{bpp}\n")
    (sysfs / "stride").write_text(f"{stride}\n")
    dev = tmp_path / "fbdev"
    dev.write_bytes(b"\x00" * (stride * 2))
    fb = display.FramebufferDisplay(str(dev), sysfs)
    img = Image.new("RGB", (4, 2), (255, 0, 0))
    fb.show(img)
    out = dev.read_bytes()
    assert len(out) == stride * 2
    red = bytes([0x00, 0xF8]) if bpp == 16 else bytes([0x00, 0x00, 0xFF, 0xFF])
    assert out[:len(red)] == red
    row = 4 * bpp // 8
    assert out[stride:stride + len(red)] == red                 # second row starts at the stride
    assert out[row:stride] == b"\x00" * (stride - row)          # padding left alone as zeros
