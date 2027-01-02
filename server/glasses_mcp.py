"""A small MCP server so Claude (or another AI app) can see through the glasses.

Streamable HTTP, JSON answers only, on its own loopback port so that publishing it never
publishes the rest of the bridge. It starts only when data/mcp_token exists, and every
request must carry "Authorization: Bearer <that token>". See docs/CONNECTOR.md.
"""
import asyncio
import base64
import hmac
import io
import json
import time
from pathlib import Path

import wsproto

PORT = 8799
MAX_BODY = 64 * 1024
MAX_LONG_SIDE = 1568          # bigger pictures cost more and are scaled down by the model anyway
PHOTO_WAIT_S = 30

TOOLS = [
    {"name": "take_photo",
     "description": "Take a photo right now through Mike's Meta glasses and return it. "
                    "Use when Mike asks you to look at something in front of him.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},   # fires a camera
    {"name": "latest_photos",
     "description": "Return the newest photos already taken on Mike's glasses or phone and received by "
                    "the bridge. Use when Mike says he just snapped a picture. Check the time given "
                    "with each one before assuming it is the one he means.",
     "inputSchema": {"type": "object", "properties": {
         "count": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1}}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]


def read_token(path):
    try:
        t = Path(path).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""
    return t if len(t) >= 32 else ""


def shrink(data):
    """-> (bytes, mime). Scaled down when Pillow is there and the picture is large."""
    mime = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    try:
        from PIL import Image, ImageOps
        im = Image.open(io.BytesIO(data))
        if max(im.size) <= MAX_LONG_SIDE and len(data) <= 1_000_000:
            return data, mime
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((MAX_LONG_SIDE, MAX_LONG_SIDE))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return data, mime


def newest_photos(folders, count):
    found = []
    for folder, pattern in folders:
        try:
            found += [(p.stat().st_mtime, p) for p in Path(folder).glob(pattern)
                      if p.suffix.lower() in (".jpg", ".png") and "_screenshot_" not in p.name]
        except OSError:
            continue
    return [p for _, p in sorted(found, reverse=True)[:count]]


class GlassesMcp:
    def __init__(self, token, take_photo, photo_folders, keep_dir, version="0", log=print):
        """take_photo: async () -> JPEG bytes, or raises RuntimeError with words for the person.
        photo_folders: () -> [(folder, glob)]. keep_dir: where taken photos are saved."""
        self.token, self.take_photo, self.photo_folders = token, take_photo, photo_folders
        self.keep_dir, self.version, self.log = Path(keep_dir), version, log

    @staticmethod
    def _image(data, note):
        data, mime = shrink(data)
        return [{"type": "text", "text": note},
                {"type": "image", "mimeType": mime, "data": base64.b64encode(data).decode()}]

    async def call(self, name, args):
        if name == "take_photo":
            try:
                jpeg = await self.take_photo()
            except RuntimeError as e:
                return {"content": [{"type": "text", "text": str(e)}], "isError": True}
            try:
                self.keep_dir.mkdir(parents=True, exist_ok=True)
                (self.keep_dir / f"{time.strftime('%Y%m%d-%H%M%S')}.jpg").write_bytes(jpeg)
            except OSError as e:
                self.log(f"mcp: photo not kept: {e!r}")
            return {"content": self._image(jpeg, "Photo from the glasses, taken just now.")}
        if name == "latest_photos":
            try:
                count = min(4, max(1, int(args.get("count") or 1)))
            except (TypeError, ValueError):
                count = 1
            content = []
            for p in newest_photos(self.photo_folders(), count):
                age = max(0, int(time.time() - p.stat().st_mtime))
                content += self._image(p.read_bytes(), f"Photo received {age} seconds ago.")
            return {"content": content or [{"type": "text", "text": "No photos have arrived yet."}]}
        return None

    async def rpc(self, msg):
        """One JSON-RPC message -> the answer, or None for a notification."""
        if not isinstance(msg, dict) or "method" not in msg or "id" not in msg:
            return None
        mid, method = msg["id"], msg["method"]
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        def ok(result):
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        def err(code, text):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}
        if method == "initialize":
            return ok({"protocolVersion": params.get("protocolVersion") or "2025-03-26",
                       "capabilities": {"tools": {}},
                       "serverInfo": {"name": "glasses", "version": self.version}})
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": TOOLS})
        if method == "tools/call":
            name = str(params.get("name") or "")
            self.log(f"mcp: {name[:40]}")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            result = await self.call(name, args)
            return ok(result) if result is not None else err(-32602, "No tool by that name.")
        return err(-32601, "Method not found.")

    async def handle(self, reader, writer):
        async def reply(status, body=b""):
            reason = {200: "OK", 202: "Accepted", 400: "Bad Request", 401: "Unauthorized",
                      404: "Not Found", 405: "Method Not Allowed"}[status]
            head = (f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n")
            writer.write(head.encode() + body)
            await writer.drain()
        try:
            req = await asyncio.wait_for(wsproto.read_request(reader), 10)
            if not req:
                return
            method, path, headers = req
            given = headers.get("authorization", "")
            if not hmac.compare_digest(given.encode("utf-8", "replace"), f"Bearer {self.token}".encode()):
                return await reply(401)
            if path.split("?")[0].rstrip("/") not in ("", "/mcp"):   # "": a proxy may strip /mcp
                return await reply(404)
            if method != "POST":
                return await reply(405)
            try:
                n = int(headers.get("content-length") or 0)
                if not 0 < n <= MAX_BODY:
                    return await reply(400)
                msg = json.loads(await asyncio.wait_for(reader.readexactly(n), 10))
            except (ValueError, asyncio.IncompleteReadError):
                return await reply(400)
            out = await self.rpc(msg)
            if out is None:
                return await reply(202)
            await reply(200, json.dumps(out).encode())
        except (ConnectionError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    async def serve(self, host="127.0.0.1", port=PORT):
        return await asyncio.start_server(self.handle, host, port)
