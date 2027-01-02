import asyncio
import json

import conductor
import glasses_mcp

JPEG = b"\xff\xd8\xff" + b"x" * 40
TOKEN = "t" * 40


async def ask(port, body=None, token=TOKEN, path="/mcp", method="POST"):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    raw = json.dumps(body).encode() if body is not None else b""
    writer.write((f"{method} {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n"
                  f"Content-Length: {len(raw)}\r\n\r\n").encode() + raw)
    data = await reader.read()
    writer.close()
    head, _, out = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(out) if out else None


def call(name, args=None):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}}}


def run(tmp_path, fn, take=None):
    async def go():
        async def ok():
            return JPEG
        mcp = glasses_mcp.GlassesMcp(TOKEN, take or ok, lambda: [(tmp_path, "*.jpg")], tmp_path,
                                     log=lambda m: None)
        server = await mcp.serve(port=0)
        try:
            await fn(server.sockets[0].getsockname()[1])
        finally:
            server.close()
    asyncio.run(go())


def test_wrong_or_missing_token_is_refused(tmp_path):
    async def fn(port):
        for token in ("", "t" * 39, "é"):
            status, _ = await ask(port, call("take_photo"), token=token)
            assert status == 401
        assert not list(tmp_path.iterdir())
    run(tmp_path, fn)


def test_only_the_mcp_path(tmp_path):
    async def fn(port):
        assert (await ask(port, call("take_photo"), path="/logs.txt"))[0] == 404
        assert (await ask(port, method="GET"))[0] == 405
    run(tmp_path, fn)


def test_take_then_latest(tmp_path):
    async def fn(port):
        _, empty = await ask(port, call("latest_photos"))
        assert empty["result"]["content"][0]["text"] == "No photos have arrived yet."
        _, took = await ask(port, call("take_photo"))
        assert took["result"]["content"][1]["type"] == "image"
        _, latest = await ask(port, call("latest_photos", {"count": 9}))
        assert latest["result"]["content"][1]["mimeType"] == "image/jpeg"
    run(tmp_path, fn)


def test_no_photo_is_said_plainly(tmp_path):
    async def none():
        raise RuntimeError("The glasses app on the phone isn't connected, so no photo was taken.")

    async def fn(port):
        _, out = await ask(port, call("take_photo"))
        assert out["result"]["isError"] and "isn't connected" in out["result"]["content"][0]["text"]
    run(tmp_path, fn, take=none)


def test_requested_photo_goes_to_the_asker_not_a_job():
    async def go():
        c = conductor.Conductor()
        sent = []

        async def send(type_, payload):
            sent.append((type_, payload))
        c.send, c.writer = send, object()
        waiting = asyncio.get_running_loop().create_task(c.request_photo(5))
        await asyncio.sleep(0)
        await c.on_binary(bytes([3]) + b"\0" * 9 + JPEG)
        assert await waiting == JPEG
        assert sent == [("capture", {"action": "photo"})]
        assert not c.photo_waiters
    asyncio.run(go())


def test_a_job_taking_photos_keeps_the_camera():
    async def go():
        c = conductor.Conductor()
        c.writer, c.session.phase = object(), "capture"
        try:
            await c.request_photo(1)
        except RuntimeError as e:
            assert "job" in str(e)
        else:
            raise AssertionError("took a photo during a job")
    asyncio.run(go())


def test_short_token_does_not_start_it(tmp_path):
    (tmp_path / "mcp_token").write_text("short")
    assert glasses_mcp.read_token(tmp_path / "mcp_token") == ""
