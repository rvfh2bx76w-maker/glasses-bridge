"""CI only: the real conductor on 127.0.0.1:8797 with a stand-in List It that drafts nothing real."""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class StandIn(BaseHTTPRequestHandler):
    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        n = len(msg["payload"].get("photos", []))
        body = json.dumps({"v": 1, "type": "job.readback", "payload": {
            "job_id": "ci-1", "status": "waiting", "speech": f"Stand-in draft with {n} photos."}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = Path(__file__).resolve().parent.parent / "server"
stub = ThreadingHTTPServer(("127.0.0.1", 9555), StandIn)
threading.Thread(target=stub.serve_forever, daemon=True).start()
os.environ["GB_MODULES"] = str(Path("test_modules.json").resolve())
mods = json.loads((server / "modules.json").read_text(encoding="utf-8"))
mods["list-it"]["endpoint"] = "http://127.0.0.1:9555/"
Path("test_modules.json").write_text(json.dumps(mods), encoding="utf-8")
sys.path.insert(0, str(server))
import asyncio, conductor  # noqa: E401,E402
conductor.NTFY.clear()
asyncio.run(conductor.main())
