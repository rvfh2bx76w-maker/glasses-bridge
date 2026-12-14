"""Replay recorded glasses sessions into a running bridge and check Read screen and reconnects.

Usage (on EVO-X1, against a second copy so the live one is untouched):
  python scripts\\replay.py --sessions "C:\\Users\\Michael Bever\\Tools\\glasses-bridge\\data\\sessions" --spawn
  python scripts\\replay.py --port 8796 --login you@example.com --sessions ...   (an existing bridge)
  An existing bridge only believes the login from tailscale serve, so start that copy with
  GB_TS_HEADER_TRUST=any (never the live one); --spawn does this for you.

--spawn starts a throwaway bridge on a free port with its own data folder and the real models.json,
so Read screen uses the real vision models. Prints one line per session and a summary.
"""
import argparse, asyncio, json, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "server"
sys.path.insert(0, str(HERE))
import testkit  # noqa: E402


async def replay_one(port, login, folder: Path, fps, capture):
    clip = folder / "video.h265"
    g = await testkit.Link.open(port, "/glasses", login)
    await g.send("hello", {"app": "replay", "video": {"fps": fps}})
    t0 = time.time()
    task = asyncio.get_running_loop().create_task(testkit.stream_clip(g, clip, fps=fps))
    result = None
    if capture:
        await asyncio.sleep(1.5)
        await g.send("screen.capture", {"seconds": 2})
        try:
            m = await g.expect(lambda m: m["type"] == "screen.result", timeout=120)
            result = m["payload"]
        except AssertionError:
            result = {"state": "no answer in 120 s"}
    await task
    await g.close()
    return time.time() - t0, result


async def main(a):
    svc = stub = None
    port, login = a.port, a.login
    if a.spawn:
        stub = testkit.Stub()
        svc = testkit.Service(stub, folder=tempfile.mkdtemp(prefix="gb-replay-"))
        # real models for Read screen, but list-it stays on the stub
        svc.env["GB_MODELS"] = str(HERE / "models.json")
        svc.env.pop("GB_FAST", None)
        svc.start()
        port, login = svc.port, svc.LOGIN
        print(f"throwaway bridge on 127.0.0.1:{port}, data in {svc.dir}")
    folders = sorted(d for d in Path(a.sessions).iterdir() if (d / "video.h265").is_file()
                     and (d / "video.h265").stat().st_size > 50_000)[-a.limit:]
    ok = 0
    for d in folders:
        took, res = await replay_one(port, login, d, a.fps, not a.no_capture)
        state = (res or {}).get("state", "-")
        text = ((res or {}).get("text") or (res or {}).get("error") or "")[:70].replace("\n", " ")
        ok += state in ("done", "-")
        print(f"{d.name:24} {took:5.1f}s  {state:8} {text}")
    for i in range(a.churn):
        g = await testkit.Link.open(port, "/glasses", login)
        c = await testkit.Link.open(port, "/control", login)
        await g.close(); await c.close()
    _, body = await testkit.http_get(port, "/health", login)
    h = json.loads(body)
    rss = svc.rss_mb() if svc else None
    print(f"\n{ok}/{len(folders)} sessions ok; {a.churn} reconnects; health ok={h.get('ok')}"
          + (f"; memory {rss:.0f} MB" if rss else ""))
    if svc:
        svc.stop(); stub.stop()
    return 0 if ok == len(folders) and h.get("ok") else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--sessions", required=True)
    p.add_argument("--port", type=int, default=8796)
    p.add_argument("--login", default="")
    p.add_argument("--spawn", action="store_true")
    p.add_argument("--limit", type=int, default=6)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--churn", type=int, default=100)
    p.add_argument("--no-capture", action="store_true")
    sys.exit(asyncio.run(main(p.parse_args())))
