"""Tests for the glasses conductor. Run:  python -m unittest server/test_conductor.py -v"""
import asyncio, json, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import flow, intents, wsproto  # noqa: E402

MODS = {"list-it": {"title": "List it", "say": "list it", "default": True, "phrases": ["list it", "sell this"],
                    "endpoint": "http://stub", "photos": {"min": 3, "max": 5}, "needs_transcript": True,
                    "go_confirm": "Mark ready? Say yes."},
        "make-a-part": {"title": "Make a part", "say": "make a part", "phrases": ["make a part"], "endpoint": None,
                        "photos": {"min": 1, "max": 6}}}


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def says(out):
    return [m["payload"]["text"] for m in out if m["type"] == "say"]


def kinds(out):
    return [m["type"] for m in out]


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.s = flow.Session(json.loads(json.dumps(MODS)), clock=self.clock)

    def step(self):
        return self.s.flush()

    def advance(self, secs):
        self.clock.t += secs
        self.s.tick()
        return self.step()

    def test_signing_warning_once_a_day_after_wake(self):
        import time as _t
        self.s.on_hello({"signing_expires": _t.time() + 20 * 3600})
        self.step()
        self.s.on_input("capture", "doublePress")
        lines = says(self.step()[0])
        self.assertTrue(lines[0].startswith("Ready"))
        self.assertTrue(any("stops opening tomorrow" in x and "iloader" in x for x in lines))
        self.s.on_input("back"); self.step()
        self.s.on_input("capture", "doublePress")
        self.assertFalse(any("stops opening" in x for x in says(self.step()[0])))

    def test_no_signing_warning_with_days_left(self):
        import time as _t
        self.s.on_hello({"signing_expires": _t.time() + 5 * 86400})
        self.step()
        self.s.on_input("capture", "doublePress")
        self.assertFalse(any("stops opening" in x for x in says(self.step()[0])))

    def to_readback(self, question=None, options=None):
        s = self.s
        s.on_input("capture", "doublePress"); self.step()
        s.on_speech("list it", True, 1); self.step()
        for _ in range(3):
            s.on_cmd("photo"); s.on_photo(b"jpg")
        self.step()
        s.on_speech("done", True, 2); self.step()
        s.on_speech("Sony headphones, used, minor scuffs. That's it.", True, 3); self.step()
        out, calls = self.advance(3.1)
        self.assertEqual(calls[0][0], "submit")
        self.assertEqual(calls[0][2]["transcript"], "Sony headphones, used, minor scuffs")
        rb = {"type": "job.readback", "payload": {"job_id": "J1", "status": "needs-input" if question else "drafted",
              "speech": "Sony WH-1000XM4, list at 140 dollars, free shipping.", "question": question,
              "options": options or [], "summary": {}}}
        self.s.on_job_result("submit", True, rb)
        return self.step()

    def test_wake_choose_capture(self):
        s = self.s
        s.on_input("capture", "doublePress")
        out, _ = self.step()
        self.assertEqual(s.phase, "choose")
        self.assertIn("list it or make a part", says(out)[0])
        s.on_speech("sell this", True, 1)
        out, _ = self.step()
        self.assertEqual(s.phase, "capture")
        self.assertIn({"type": "stream", "payload": {"on": True}}, out)
        s.on_speech("photo", False, 2)                  # partial acts at once
        out, _ = self.step()
        self.assertIn("capture", kinds(out))
        s.on_speech("photo", True, 2)                   # the final of the same utterance is ignored
        out, _ = self.step()
        self.assertNotIn("capture", kinds(out))

    def test_done_needs_min_photos(self):
        s = self.s
        s.on_cmd("module", "list-it"); self.step()
        s.on_photo(b"a"); self.step()
        s.on_input("capture", "hold")
        out, _ = self.step()
        self.assertEqual(s.phase, "capture")
        self.assertIn("at least 3", says(out)[0])

    def test_max_photos_moves_to_describe(self):
        s = self.s
        s.on_cmd("module", "list-it"); self.step()
        for _ in range(5):
            s.on_photo(b"a")
        out, _ = self.step()
        self.assertEqual(s.phase, "describe")
        self.assertFalse(s.on_photo(b"a"))

    def test_undo_photo(self):
        s = self.s
        s.on_cmd("module", "list-it"); self.step()
        s.on_photo(b"a"); s.on_photo(b"b"); self.step()
        s.on_speech("scratch that", True, 1)
        out, _ = self.step()
        self.assertEqual(len(s.photos), 1)

    def test_describe_ends_on_silence(self):
        s = self.s
        s.on_cmd("module", "list-it"); self.step()
        for _ in range(3): s.on_photo(b"a")
        s.on_cmd("done"); self.step()
        s.on_speech("a blue kettle", False, 5); self.step()
        out, _ = self.advance(2.0)
        self.assertEqual(s.phase, "describe")
        s.on_speech("a blue kettle with a chipped handle", True, 5); self.step()
        out, _ = self.advance(4.1)
        self.assertEqual(s.phase, "sending")
        self.assertEqual(s.text_parts, ["a blue kettle with a chipped handle"])

    def test_wait_during_send_grace(self):
        s = self.s
        s.on_cmd("module", "list-it"); self.step()
        for _ in range(3): s.on_photo(b"a")
        s.on_cmd("done"); self.step()
        s.on_speech("kettle. done", True, 1); self.step()
        self.assertEqual(s.phase, "sending")
        s.on_speech("wait", True, 2); self.step()
        self.assertEqual(s.phase, "describe")
        s.on_speech("also the lid is missing, that's it", True, 3)
        out, _ = self.step()
        _, calls = self.advance(3.1)
        self.assertEqual(calls[0][2]["transcript"], "kettle also the lid is missing")

    def test_heartbeat_while_working(self):
        self.s.on_cmd("module", "list-it"); self.step()
        for _ in range(3): self.s.on_photo(b"a")
        self.s.on_cmd("done"); self.step()
        self.s.on_speech("kettle, done", True, 1); self.step()
        self.advance(3.1)
        out, _ = self.advance(15.1)
        self.assertTrue(any("Still working" in t for t in says(out)))

    def test_go_needs_spoken_yes(self):
        self.to_readback()
        s = self.s
        s.on_speech("looks good", True, 10)
        out, calls = self.step()
        self.assertEqual(s.phase, "confirm_go")
        self.assertEqual(calls, [])
        s.on_speech("yes", True, 11)
        out, calls = self.step()
        self.assertEqual(calls[0][0], "decision")
        self.assertEqual(calls[0][2]["decision"], "go")
        self.assertEqual(calls[0][2]["job_id"], "J1")

    def test_go_times_out_without_yes(self):
        self.to_readback()
        self.s.on_speech("go", True, 10); self.step()
        out, calls = self.advance(15.1)
        self.assertEqual(self.s.phase, "readback")
        self.assertEqual(calls, [])

    def test_go_blocked_by_open_question(self):
        self.to_readback("Is it 128 or 256 gigabytes?", ["128GB", "256GB"])
        self.s.on_speech("go", True, 10)
        out, calls = self.step()
        self.assertEqual(calls, [])
        self.assertIn("128 or 256", says(out)[0])

    def test_answer_by_option_and_ordinal(self):
        self.to_readback("Is it 128 or 256 gigabytes?", ["128GB", "256GB"])
        self.s.on_speech("the second one", True, 10)
        _, calls = self.step()
        self.assertEqual(calls[0][2]["edits"], {"answer": "256GB"})

    def test_price_edit(self):
        self.to_readback()
        self.s.on_speech("change the price to forty five dollars", True, 10)
        _, calls = self.step()
        self.assertEqual(calls[0][2], {"job_id": "J1", "decision": "edit", "via": "voice", "edits": {"price": 45}})

    def test_free_speech_goes_to_router(self):
        self.to_readback()
        self.s.on_speech("hmm knock a few bucks off", True, 10)
        _, calls = self.step()
        self.assertEqual(calls[0][0], "classify")
        self.s.on_classified({"intent": "edit", "edits": {"price": 130}})
        _, calls = self.step()
        self.assertEqual(calls[0][2]["edits"], {"price": 130})

    def test_stop(self):
        self.to_readback()
        self.s.on_speech("stop", True, 10)
        _, calls = self.step()
        self.assertEqual(calls[0][2]["decision"], "stop")
        self.s.on_job_result("decision", True, {"type": "job.status", "payload": {
            "job_id": "J1", "status": "drafted", "detail": "Stopped by Mike. Draft kept, nothing posted."}})
        out, _ = self.step()
        self.assertEqual(self.s.phase, "idle")
        self.assertIn("Nothing was posted", says(out)[0])

    def test_ready_after_go(self):
        self.to_readback()
        self.s.on_speech("go", True, 10); self.step()
        self.s.on_speech("yes", True, 11); self.step()
        self.s.on_job_result("decision", True, {"type": "job.status", "payload": {
            "job_id": "J1", "status": "ready", "detail": "Ready to post. Nothing has been posted."}})
        out, _ = self.step()
        self.assertEqual(self.s.phase, "idle")
        self.assertIn("notify", kinds(out))

    def test_park_and_resume(self):
        self.to_readback()
        out, _ = self.advance(90.1)
        self.assertEqual(self.s.phase, "idle")
        self.assertTrue(self.s.parked)
        self.s.on_input("capture", "doublePress")
        out, _ = self.step()
        self.assertEqual(self.s.phase, "readback")
        self.assertIn("Sony", says(out)[0])

    def test_reconnect_replays_readback(self):
        self.to_readback()
        self.s.on_hello({})
        out, _ = self.step()
        self.assertIn("Sony", " ".join(says(out)))

    def test_module_not_connected(self):
        self.s.on_input("capture", "doublePress"); self.step()
        self.s.on_speech("make a part", True, 1)
        out, _ = self.step()
        self.assertIn("isn't connected", says(out)[0])

    def test_module_error_then_retry(self):
        s = self.s
        s.on_cmd("module", "list-it"); self.step()
        for _ in range(3): s.on_photo(b"a")
        s.on_cmd("done"); self.step()
        s.on_speech("kettle, done", True, 1); self.step()
        self.advance(3.1)
        s.on_job_result("submit", False, {"error": "it could not be reached"})
        out, _ = self.step()
        self.assertEqual(s.phase, "failed")
        s.on_speech("try again", True, 2)
        _, calls = self.step()
        self.assertEqual(calls[0][0], "submit")

    def test_retake_sends_new_photos(self):
        self.to_readback(question="4 of the 7 photos are too blurry. Can you retake them?", options=["Retake photos"])
        self.s.on_speech("retake", True, 10)
        out, calls = self.step()
        self.assertEqual(self.s.phase, "capture")
        self.assertIn("stream", kinds(out))
        for _ in range(3):
            self.s.on_cmd("photo"); self.s.on_photo(b"new")
        self.step()
        self.s.on_speech("done", True, 11)
        out, calls = self.step()
        self.assertEqual(calls[-1][0], "decision")
        p = calls[-1][2]
        self.assertEqual(p["decision"], "edit")
        self.assertEqual(p["edits"]["photos"], [b"new"] * 3)
        self.assertEqual(p["job_id"], "J1")
        self.assertFalse(self.s.retake)

    def test_back_cancels(self):
        self.s.on_cmd("module", "list-it"); self.step()
        self.s.on_input("back")
        out, _ = self.step()
        self.assertEqual(self.s.phase, "idle")


class EndToEnd(unittest.TestCase):
    """Real sockets: a stub list-it over HTTP and the conductor over WebSocket."""

    def test_full_listing_over_sockets(self):
        got = []

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                got.append(msg)
                p = msg["payload"]
                if msg["type"] == "job.submit":
                    out = {"type": "job.readback", "payload": {"job_id": "J9", "status": "drafted",
                           "speech": "Kettle, list at 20 dollars.", "question": None, "options": [], "summary": {}}}
                else:
                    out = {"type": "job.status", "payload": {"job_id": "J9", "status": "ready",
                           "detail": "Ready to post. Nothing has been posted."}}
                b = json.dumps({"v": 1, "id": "x", "ts": "", **out}).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers()
                self.wfile.write(b)

        http = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        import conductor
        conductor.ALLOWED = {"tester@example.com"}

        async def run():
            c = conductor.Conductor()
            c.session.modules["list-it"]["endpoint"] = f"http://127.0.0.1:{http.server_port}/v1/messages"
            c.session.s.send_grace = 0.2
            srv = await asyncio.start_server(c.handle, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            asyncio.get_running_loop().create_task(c.ticker())
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"GET /control HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n"
                    b"Tailscale-User-Login: tester@example.com\r\n\r\n")
            await r.readuntil(b"\r\n\r\n")
            heard = []

            async def pump(until, timeout=5):
                end = asyncio.get_running_loop().time() + timeout
                while asyncio.get_running_loop().time() < end:
                    try:
                        op, data = await asyncio.wait_for(wsproto.read_frame(r), 0.5)
                    except asyncio.TimeoutError:
                        continue
                    m = json.loads(data)
                    heard.append(m)
                    if until(m):
                        return m
                raise AssertionError("timed out; heard " + json.dumps([h["type"] for h in heard]))

            def send(t, p):
                w.write(wsproto.client_frame(0x1, json.dumps({"v": 1, "type": t, "id": "1", "ts": "", "payload": p}).encode()))

            send("hello", {"app": "test", "capabilities": {"inputs": True, "speech": True}})
            send("input", {"kind": "capture", "press": "doublePress"})
            await pump(lambda m: m["type"] == "state" and m["payload"]["phase"] == "choose")
            send("speech", {"text": "list it", "final": True, "seq": 1})
            await pump(lambda m: m["type"] == "state" and m["payload"]["phase"] == "capture")
            for i in range(3):
                send("cmd", {"name": "photo"})
                await pump(lambda m: m["type"] == "capture")
                w.write(wsproto.client_frame(0x2, bytes([3, 1]) + b"\0" * 8 + b"\xff\xd8JPEG\xff\xd9"))
                await pump(lambda m: m["type"] == "chime" and m["payload"]["name"] == "shutter")
            send("input", {"kind": "capture", "press": "hold"})
            await pump(lambda m: m["type"] == "state" and m["payload"]["phase"] == "describe")
            send("speech", {"text": "Blue kettle, works fine, that's it", "final": True, "seq": 2})
            m = await pump(lambda m: m["type"] == "say" and "Kettle, list at" in m["payload"]["text"])
            send("speech", {"text": "go", "final": True, "seq": 3})
            await pump(lambda m: m["type"] == "state" and m["payload"]["phase"] == "confirm_go")
            send("speech", {"text": "yes", "final": True, "seq": 4})
            await pump(lambda m: m["type"] == "say" and "Ready to post" in m["payload"]["text"])
            w.close(); srv.close()

        asyncio.run(run())
        http.shutdown()
        self.assertEqual([g["type"] for g in got], ["job.submit", "job.decision"])
        self.assertEqual(len(got[0]["payload"]["photos"]), 3)
        self.assertEqual(got[0]["payload"]["transcript"], "Blue kettle, works fine")
        self.assertEqual(got[1]["payload"]["decision"], "go")


if __name__ == "__main__":
    unittest.main()
