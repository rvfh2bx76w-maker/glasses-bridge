"""Stand-in for the phone app on the piglass link: pair, take a photo, show a card, watch preview.

    python pi/phone_sim.py ws://glasses-pi.local:8799/link --pair 123456 photo out.jpg
    python pi/phone_sim.py ws://127.0.0.1:8799/link --token-file .pg_token say "Print started" "Bambu, 12 min"
    python pi/phone_sim.py ws://127.0.0.1:8799/link --token-file .pg_token preview 3 --fps 1
    python pi/phone_sim.py ws://127.0.0.1:8799/link --token-file .pg_token status

The token from pairing is written to --token-file (default .pg_token) and used next time.
"""
import argparse, asyncio, json, struct, sys, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import wsclient                                   # noqa: E402


class PhoneLink:
    """The phone's side of docs/PI_LINK.md. The Android app should behave the same way."""

    def __init__(self, ws):
        self.ws = ws
        self.welcome = None

    @classmethod
    async def open(cls, url, token=None, pair_code=None, name="phone_sim"):
        ws = await wsclient.connect(url)
        link = cls(ws)
        hello = {"app": "phone_sim", "version": "0.1.0", "name": name}
        if token:
            hello["token"] = token
        if pair_code:
            hello["pair_code"] = pair_code
        reply = await link.request("hello", hello)
        if reply["type"] != "welcome":
            await ws.close()
            raise PermissionError(reply["payload"].get("message", reply["type"]))
        link.welcome = reply["payload"]
        return link

    async def send(self, type_, payload=None):
        mid = str(uuid.uuid4())
        await self.ws.send_text(json.dumps({"v": 1, "type": type_, "id": mid, "ts": 0, "payload": payload or {}}))
        return mid

    async def next(self, timeout=10.0):
        """-> ('text', envelope) or ('bin', (kind, flags, pts, payload))."""
        while True:
            op, data = await asyncio.wait_for(self.ws.recv(), timeout)
            if op == 0x1:
                return "text", json.loads(data)
            if op == 0x2:
                kind, flags, pts = struct.unpack(">BBq", data[:10])
                return "bin", (kind, flags, pts, data[10:])
            if op == 0x8:
                raise ConnectionError("piglass closed the link")

    async def request(self, type_, payload=None, timeout=10.0):
        mid = await self.send(type_, payload)
        while True:
            kind, msg = await self.next(timeout)
            if kind == "text" and msg.get("id") == mid:
                return msg

    async def photo(self, **opts):
        reply = await self.request("capture", opts, timeout=30)
        if reply["type"] != "photo":
            raise RuntimeError(reply["payload"])
        while True:
            kind, msg = await self.next(30)
            if kind == "bin" and msg[0] == 3:
                return reply["payload"], msg[3]

    async def say(self, title="", *lines, ttl_ms=0):
        return await self.request("display", {"mode": "card" if lines else "text", "title": title,
                                              "lines": list(lines), "ttl_ms": ttl_ms})

    async def close(self):
        await self.ws.close()


async def amain(a):
    token_file = Path(a.token_file)
    token = token_file.read_text().strip() if token_file.exists() and not a.pair else None
    link = await PhoneLink.open(a.url, token=token, pair_code=a.pair)
    if "token" in link.welcome:
        token_file.write_text(link.welcome["token"])
        print(f"paired; token saved to {token_file}")
    print("welcome:", json.dumps({k: v for k, v in link.welcome.items() if k != "token"}))
    try:
        if a.cmd == "photo":
            meta, jpeg = await link.photo(quality=a.quality)
            Path(a.args[0] if a.args else "photo.jpg").write_bytes(jpeg)
            print("photo:", meta)
        elif a.cmd == "say":
            print(await link.say(*(a.args or ["Hello"])))
        elif a.cmd == "clear":
            print(await link.request("display", {"mode": "clear"}))
        elif a.cmd == "status":
            print(await link.request("status.get"))
        elif a.cmd == "preview":
            n = int(a.args[0]) if a.args else 3
            print(await link.request("preview", {"on": True, "fps": a.fps}))
            got = 0
            while got < n:
                kind, msg = await link.next(15)
                if kind == "bin" and msg[0] == 4:
                    got += 1
                    Path(f"preview_{got}.jpg").write_bytes(msg[3])
                    print(f"preview frame {got}: {len(msg[3])} bytes")
            await link.request("preview", {"on": False})
    finally:
        await link.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("cmd", choices=["photo", "say", "clear", "status", "preview"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--pair", help="6-digit code shown in the glasses")
    ap.add_argument("--token-file", default=".pg_token")
    ap.add_argument("--quality", type=int, default=90)
    ap.add_argument("--fps", type=float, default=1.0)
    asyncio.run(amain(ap.parse_args()))


if __name__ == "__main__":
    main()
