"""Minimal async WebSocket client (RFC 6455, standard library only).

Counterpart of wsproto.py (which holds the server-side pieces and the frame codec): the bridge
uses it to dial out to Gemini Live (wss://generativelanguage.googleapis.com/...).

    async with await wsclient.connect("wss://host/path", headers={"x-goog-api-key": key}) as ws:
        await ws.send_text('{"setup": {...}}')
        op, data = await ws.recv()          # (0x1 text | 0x2 binary | 0x8 close, payload)

Client frames are always masked with fresh random bytes. Pings are answered inside recv().
"""
import asyncio, base64, os, ssl
from urllib.parse import urlsplit

import wsproto


class WSError(ConnectionError):
    """The handshake failed or the link is closed."""


def parse_url(url: str):
    """-> (secure, host, port, request_target, host_header)."""
    u = urlsplit(url)
    if u.scheme not in ("ws", "wss") or not u.hostname:
        raise WSError(f"not a ws:// or wss:// URL: {u.scheme or '?'}://...")
    secure = u.scheme == "wss"
    port = u.port or (443 if secure else 80)
    target = (u.path or "/") + (f"?{u.query}" if u.query else "")
    host = u.hostname
    shown = f"[{host}]" if ":" in host else host
    default = 443 if secure else 80
    return secure, host, port, target, shown if port == default else f"{shown}:{port}"


class WSClient:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer
        self.closed = False              # the link is finished (close seen or sent, or EOF)
        self.close_code = None           # code from the peer's close frame
        self.close_reason = ""
        self._send_lock = asyncio.Lock()
        self._close_sent = False
        self._peer_closed = asyncio.Event()
        self._in_recv = False

    # ---------------------------------------------------------------- send
    async def _send(self, op: int, payload: bytes):
        if self.closed and op != 0x8:
            raise WSError("websocket is closed")
        async with self._send_lock:
            try:
                self.w.write(wsproto.client_frame(op, payload, os.urandom(4)))
                await self.w.drain()
            except (ConnectionError, RuntimeError) as e:
                self.closed = True
                raise WSError(f"send failed: {e!r}") from e

    async def send_text(self, text: str):
        await self._send(0x1, text.encode("utf-8"))

    async def send_bytes(self, data: bytes):
        await self._send(0x2, bytes(data))

    # ---------------------------------------------------------------- receive
    async def recv(self):
        """One complete message as (opcode, payload). Pings are answered; pongs are skipped.
        A close frame is returned as (0x8, payload) once (then recv raises WSError)."""
        if self.closed and self._peer_closed.is_set():
            raise WSError("websocket is closed")
        self._in_recv = True
        try:
            while True:
                try:
                    op, data = await wsproto.read_frame(self.r)
                except (asyncio.IncompleteReadError, ConnectionError) as e:
                    self.closed = True
                    self._peer_closed.set()
                    raise WSError("connection lost") from e
                if op == 0x9:
                    try:
                        await self._send(0xA, data)
                    except WSError:
                        pass
                    continue
                if op == 0xA:
                    continue
                if op == 0x8:
                    self.close_code = int.from_bytes(data[:2], "big") if len(data) >= 2 else None
                    self.close_reason = data[2:].decode("utf-8", "replace") if len(data) > 2 else ""
                    if not self._close_sent:
                        try:
                            await self._send(0x8, data[:2])
                        except WSError:
                            pass
                        self._close_sent = True
                    self.closed = True
                    self._peer_closed.set()
                    return 0x8, data
                return op, data
        finally:
            self._in_recv = False

    # ---------------------------------------------------------------- close
    async def close(self, code: int = 1000, reason: str = "", wait: float = 2.0):
        """Send a close frame, give the peer a moment to answer, drop the socket."""
        if not self._close_sent:
            self._close_sent = True
            body = code.to_bytes(2, "big") + reason.encode("utf-8")[:123]
            try:
                await self._send(0x8, body)
            except WSError:
                pass
            self.closed = True
        if not self._peer_closed.is_set():
            try:
                if self._in_recv:               # someone else is reading: they will see the answer
                    await asyncio.wait_for(self._peer_closed.wait(), wait)
                else:
                    async def drain():
                        while not self._peer_closed.is_set():
                            await self.recv()
                    await asyncio.wait_for(drain(), wait)
            except (asyncio.TimeoutError, WSError):
                pass
        self._peer_closed.set()
        try:
            self.w.close()
            await asyncio.wait_for(self.w.wait_closed(), 2)
        except Exception:
            pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


async def connect(url: str, headers: dict | None = None, timeout: float = 15.0) -> WSClient:
    secure, host, port, target, host_header = parse_url(url)
    ctx = ssl.create_default_context() if secure else None

    async def go():
        r, w = await asyncio.open_connection(host, port, ssl=ctx,
                                             server_hostname=host if secure else None)
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            lines = [f"GET {target} HTTP/1.1", f"Host: {host_header}", "Upgrade: websocket",
                     "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
            lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
            w.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            await w.drain()
            head = await r.readuntil(b"\r\n\r\n")
            rows = head.decode("latin-1").split("\r\n")
            parts = rows[0].split(" ", 2)
            if len(parts) < 2 or parts[1] != "101":
                raise WSError(f"handshake refused: {rows[0][:80]}")
            got = {}
            for ln in rows[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    got[k.strip().lower()] = v.strip()
            if got.get("upgrade", "").lower() != "websocket":
                raise WSError("handshake: no Upgrade: websocket")
            if got.get("sec-websocket-accept") != wsproto.accept_key(key):
                raise WSError("handshake: bad Sec-WebSocket-Accept")
            return WSClient(r, w)
        except BaseException:
            w.close()
            raise

    try:
        return await asyncio.wait_for(go(), timeout)
    except WSError:
        raise
    except asyncio.TimeoutError as e:
        raise WSError(f"timed out connecting to {host}:{port}") from e
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ssl.SSLError) as e:
        raise WSError(f"could not connect to {host}:{port}: {type(e).__name__}") from e
