"""The concierge on the glasses: voice only, exact readback, approve with go + yes, auth from the vault."""
import json, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import conductor, flow  # noqa: E402

MODS = json.loads((Path(__file__).resolve().parent.parent / "modules.json").read_text(encoding="utf-8"))
MODS.pop("_doc", None)


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def says(out):
    return [m["payload"]["text"] for m in out if m["type"] == "say"]


class ConciergeFlowTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.s = flow.Session(json.loads(json.dumps(MODS)), clock=self.clock)

    def step(self):
        return self.s.flush()

    def to_readback(self):
        s = self.s
        s.on_input("capture", "doublePress"); self.step()
        s.on_speech("concierge", True, 1)
        out, _ = self.step()
        self.assertEqual(s.phase, "describe")                      # no photos asked for
        self.assertTrue(any("Tell me what you want done" in x for x in says(out)))
        self.assertNotIn({"type": "stream", "payload": {"on": True}}, out)
        s.on_speech("Email my landlord that the sink is leaking. That's it.", True, 2); self.step()
        self.clock.t += 3.1; s.tick()
        _, calls = self.step()
        self.assertEqual(calls[0][0], "submit")
        self.assertEqual(calls[0][1], "concierge")
        self.assertEqual(calls[0][2]["photos"], [])
        s.on_job_result("submit", True, {"type": "job.readback", "payload": {
            "job_id": "con-1~abc",
            "speech": "Here's exactly what I'll do. Email to landlord@example.com. Say go to approve exactly this."}})
        return self.step()

    def test_go_then_yes_approves_the_heard_job(self):
        out, _ = self.to_readback()
        self.assertIn("landlord@example.com", says(out)[0])
        self.s.on_speech("go", True, 10)
        out, calls = self.step()
        self.assertEqual(calls, [])                                  # go alone approves nothing
        self.assertTrue(any("Nothing else will be sent" in x for x in says(out)))
        self.s.on_speech("yes", True, 11)
        _, calls = self.step()
        self.assertEqual(calls[0][2], {"job_id": "con-1~abc", "decision": "go", "via": "voice"})
        self.s.on_job_result("decision", True, {"type": "job.status", "payload": {
            "status": "queued", "detail": "Approved. I'll do exactly that and tell you when it's done."}})
        out, _ = self.step()
        self.assertEqual(self.s.phase, "idle")

    def test_change_is_sent_as_said(self):
        self.to_readback()
        self.s.on_speech("make it shorter and say it's urgent", True, 10)
        _, calls = self.step()
        self.assertEqual(calls[0][2]["decision"], "edit")
        self.assertEqual(calls[0][2]["edits"], {"answer": "make it shorter and say it's urgent"})

    def test_stop_says_nothing_was_sent(self):
        self.to_readback()
        self.s.on_speech("stop", True, 10)
        _, calls = self.step()
        self.assertEqual(calls[0][2]["decision"], "stop")
        self.s.on_job_result("decision", True, {"type": "job.status", "payload": {"status": "stopped", "detail": "x"}})
        out, _ = self.step()
        self.assertIn("Nothing was sent", says(out)[0])

    def test_no_retake_for_voice_only(self):
        self.to_readback()
        self.s.on_speech("retake", True, 10)
        out, calls = self.step()
        self.assertEqual(calls, [])
        self.assertIn("doesn't use photos", says(out)[0])


class AuthHeaderTests(unittest.TestCase):
    def test_bearer_comes_from_the_vault_and_reaches_the_module(self):
        seen = {}

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["auth"] = self.headers.get("Authorization")
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.dumps({"type": "job.status", "payload": {"status": "queued"}}).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = conductor.vault_secret
        conductor.vault_secret = lambda name: "tok-123" if name == "SPG_API_TOKEN" else ""
        try:
            h = conductor.auth_headers(MODS["concierge"])
            ok, reply = conductor.post(f"http://127.0.0.1:{srv.server_address[1]}/", "job.submit", {}, 10, h)
            self.assertTrue(ok)
            self.assertEqual(seen["auth"], "Bearer tok-123")
            self.assertEqual(conductor.auth_headers(MODS["list-it"]), {})
        finally:
            conductor.vault_secret = old
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
