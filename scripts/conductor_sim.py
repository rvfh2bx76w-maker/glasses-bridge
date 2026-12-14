"""Plays the phone against a running conductor, to check each step end to end.

Run on EVO-X1 (the conductor listens on 127.0.0.1). The conductor only believes the login
from tailscale serve, so run this against a test copy started with GB_TS_HEADER_TRUST=any:
  python scripts\\conductor_sim.py --photos <folder of 3+ JPEGs> --say "Sony WH-1000XM4 headphones, used, works, black, with case"

Steps, each by a glasses button or by voice, the same way the phone sends them:
  wake (capture double press) -> "list it" -> photos (binary, like the glasses) -> "done"
  -> the description -> silence -> wait for the readback -> a decision.
The decision defaults to "stop" (the draft is kept and nothing is posted). With --decision go
it sends go and then answers the confirmation with "no", so nothing is marked ready either.
Nothing here can post a listing.
"""
import argparse, asyncio, json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import wsproto  # noqa: E402

T0 = time.time()


def show(direction, t, p):
    brief = json.dumps(p)[:200]
    print(f"{time.time() - T0:7.1f}s {direction} {t:8} {brief}", flush=True)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8797)
    ap.add_argument("--login", default="")
    ap.add_argument("--photos", required=True)
    ap.add_argument("--say", required=True)
    ap.add_argument("--decision", choices=["stop", "go"], default="stop")
    ap.add_argument("--by", choices=["voice", "buttons"], default="buttons")
    ap.add_argument("--retake", default="", help="folder of JPEGs to send after saying 'retake' at the readback")
    ap.add_argument("--wait", type=int, default=900, help="seconds to wait for the readback")
    a = ap.parse_args()

    login = a.login
    if not login:
        cfg = Path(__file__).resolve().parent.parent / "server" / "config.json"
        if cfg.exists():
            login = (json.loads(cfg.read_text(encoding="utf-8")).get("allowed_logins") or [""])[0]

    r, w = await asyncio.open_connection("127.0.0.1", a.port, limit=2 ** 24)
    w.write(("GET /control HTTP/1.1\r\nHost: sim\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n"
             f"Tailscale-User-Login: {login}\r\n\r\n").encode())
    await w.drain()
    head = await r.readuntil(b"\r\n\r\n")
    if b" 101 " not in head.split(b"\r\n")[0]:
        sys.exit("conductor refused the link: " + head.split(b"\r\n")[0].decode())

    state = {}
    said = []

    async def send(t, p):
        show(">>", t, p)
        w.write(wsproto.client_frame(0x1, json.dumps({"v": 1, "type": t, "id": str(time.time_ns()),
                                                       "ts": int(time.time() * 1000), "payload": p}).encode()))
        await w.drain()

    async def reader():
        while True:
            op, data = await wsproto.read_frame(r)
            if op == 0x8:
                return
            if op != 0x1:
                continue
            m = json.loads(data)
            t, p = m["type"], m["payload"]
            if t == "state":
                state.update(p)
                show("<<", t, {k: p.get(k) for k in ("phase", "module", "photos", "status", "question", "hint")})
            else:
                show("<<", t, p)
            if t == "say":
                said.append(p.get("text", ""))

    async def until(pred, seconds, what):
        end = time.time() + seconds
        while time.time() < end:
            if pred():
                return True
            await asyncio.sleep(0.2)
        sys.exit(f"FAILED: no {what} within {seconds}s (phase {state.get('phase')})")

    seq = 0

    async def speak(text):
        nonlocal seq
        await send("speech", {"text": text, "final": True, "seq": seq, "source": "sim"})
        seq += 1

    task = asyncio.create_task(reader())
    await send("hello", {"app": "conductor-sim", "version": "1", "capabilities": {"inputs": True, "speech": "sim", "tts": True}})
    await asyncio.sleep(0.5)

    # 1. Wake and pick list-it.
    if a.by == "buttons":
        await send("input", {"kind": "capture", "press": "doublePress"})
    else:
        await send("cmd", {"name": "wake"})
    await until(lambda: state.get("phase") == "choose", 5, "choose step")
    await speak("list it")
    await until(lambda: state.get("phase") == "capture", 5, "capture step")

    # 2. Photos, as the glasses send them.
    async def send_photos(folder):
        jpgs = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in (".jpg", ".jpeg"))[:8]
        if len(jpgs) < 3:
            sys.exit(f"need at least 3 JPEGs in {folder}")
        for p in jpgs:
            hdr = bytes([3, 1]) + int(time.time() * 1e6).to_bytes(8, "big")
            w.write(wsproto.client_frame(0x2, hdr + p.read_bytes()))
            await w.drain()
            show(">>", "photo", {"file": p.name})
            await asyncio.sleep(0.4)
        await until(lambda: state.get("photos") == len(jpgs), 5, "photo count")

    await send_photos(a.photos)

    # 3. End of photos.
    if a.by == "buttons":
        await send("input", {"kind": "capture", "press": "hold"})
    else:
        await speak("done")
    await until(lambda: state.get("phase") == "describe", 5, "describe step")

    # 4. The description, then silence until the conductor sends it.
    await speak(a.say)
    await until(lambda: state.get("phase") in ("sending", "working"), 30, "end of description")
    await until(lambda: state.get("phase") in ("readback", "failed"), a.wait, "readback")
    if state.get("phase") == "failed":
        sys.exit("FAILED: the module reported a problem")
    await asyncio.sleep(1)

    # 4b. Optional retake: new photos for the same job, no new description.
    if a.retake:
        await speak("retake")
        await until(lambda: state.get("phase") == "capture", 5, "capture step for retake")
        await send_photos(a.retake)
        await speak("done")
        await until(lambda: state.get("phase") in ("working", "sending", "readback", "failed"), 10, "retake sent")
        await until(lambda: state.get("phase") in ("readback", "failed"), a.wait, "readback after retake")
        if state.get("phase") == "failed":
            sys.exit("FAILED: the module reported a problem after the retake")
        await asyncio.sleep(1)

    # 5. A safe decision.
    if a.decision == "stop":
        await speak("stop")
        await until(lambda: state.get("phase") == "idle", 60, "return to idle after stop")
    else:
        await speak("go")
        await until(lambda: state.get("phase") in ("confirm_go", "readback"), 20, "go confirmation")
        if state.get("phase") == "confirm_go":
            await speak("no")
            await until(lambda: state.get("phase") == "readback", 10, "back to readback after no")
        await speak("stop")
        await until(lambda: state.get("phase") == "idle", 60, "return to idle after stop")

    print("\nPASSED. Spoken lines:")
    for s in said:
        print(" -", s)
    task.cancel()
    w.close()


if __name__ == "__main__":
    asyncio.run(main())
