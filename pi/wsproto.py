"""Minimal WebSocket server pieces for asyncio streams (RFC 6455, standard library only)."""
import asyncio, base64, hashlib, struct

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


async def read_request(reader):
    """Returns (method, path, headers{lowercase}) or None."""
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        return None
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 2:
        return None
    headers = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return parts[0], parts[1], headers


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1(key.encode() + GUID).digest()).decode()


async def handshake(writer, headers):
    key = headers.get("sec-websocket-key", "")
    writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n").encode())
    await writer.drain()


async def read_frame(reader, max_size=32 * 1024 * 1024):
    """Returns (opcode, payload) for one complete message; handles continuation frames."""
    chunks, first_op = [], None
    while True:
        b1, b2 = await reader.readexactly(2)
        fin, op = b1 & 0x80, b1 & 0x0F
        masked, ln = b2 & 0x80, b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", await reader.readexactly(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", await reader.readexactly(8))[0]
        if ln > max_size:
            raise ValueError("frame too large")
        mask = await reader.readexactly(4) if masked else b""
        data = await reader.readexactly(ln)
        if masked:
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(data)) if ln < 4096 else _unmask(data, mask)
        if op >= 0x8:                    # control frames are never fragmented
            return op, data
        if first_op is None:
            first_op = op
        chunks.append(data)
        if fin:
            return first_op, b"".join(chunks)


def _unmask(data: bytes, mask: bytes) -> bytes:
    n = len(data)
    m = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
    return (int.from_bytes(data, "big") ^ m).to_bytes(n, "big")


def frame(op: int, payload: bytes) -> bytes:
    n = len(payload)
    if n < 126:
        head = bytes([0x80 | op, n])
    elif n < 65536:
        head = bytes([0x80 | op, 126]) + struct.pack(">H", n)
    else:
        head = bytes([0x80 | op, 127]) + struct.pack(">Q", n)
    return head + payload


def client_frame(op: int, payload: bytes, mask=b"\x01\x02\x03\x04") -> bytes:
    """Masked frame, as a client must send (used by the tests)."""
    n = len(payload)
    if n < 126:
        head = bytes([0x80 | op, 0x80 | n])
    elif n < 65536:
        head = bytes([0x80 | op, 0x80 | 126]) + struct.pack(">H", n)
    else:
        head = bytes([0x80 | op, 0x80 | 127]) + struct.pack(">Q", n)
    return head + mask + _unmask(payload, mask)
