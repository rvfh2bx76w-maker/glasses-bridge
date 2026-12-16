"""Audit fixes, Dec 16: presses never confirm, zero-photo hint, retry by press, dropped link keeps the job."""
import json, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow  # noqa: E402
from test_conductor import MODS, Clock, says  # noqa: E402


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.s = flow.Session(json.loads(json.dumps(MODS)), clock=self.clock)

    def step(self):
        return self.s.flush()

    def advance(self, secs):
        self.clock.t += secs
        self.s.tick()
        return self.step()

    def to_capture(self, n=0):
        s = self.s
        s.on_input("capture", "doublePress"); self.step()
        s.on_speech("list it", True, 1); self.step()
        for _ in range(n):
            s.on_photo(b"jpg")
        self.step()

    def to_confirm(self):
        self.to_capture(3)
        s = self.s
        s.on_speech("done", True, 2); self.step()
        s.on_speech("Sony headphones, used. That's it.", True, 3); self.step()
        self.advance(3.1)
        s.on_job_result("submit", True, {"type": "job.readback",
                                         "payload": {"job_id": "J1", "speech": "Sony headphones, 40 dollars."}})
        self.step()
        s.on_speech("go", True, 4); self.step()
        self.assertEqual(s.phase, "confirm_go")

    def test_press_never_confirms_go(self):
        self.to_confirm()
        for kind in ("capture", "select"):
            self.s.on_input(kind, "shortPress")
            out, calls = self.step()
            self.assertEqual(calls, [])
            self.assertEqual(self.s.phase, "confirm_go")
            self.assertTrue(any("Say yes" in t for t in says(out)))

    def test_double_press_with_no_photos_explains(self):
        self.to_capture(0)
        self.s.on_input("capture", "doublePress")
        out, _ = self.step()
        self.assertTrue(any(t.startswith("No photos yet. Press the capture button once") for t in says(out)))
        self.assertEqual(self.s.phase, "capture")

    def test_press_retries_after_failure(self):
        self.to_capture(3)
        s = self.s
        s.on_speech("done", True, 2); self.step()
        s.on_speech("kettle. That's it.", True, 3); self.step()
        _, calls = self.advance(3.1)
        first_id = calls[0][2]["job_id"]
        s.on_job_result("submit", False, {"error": "it could not be reached"})
        out, _ = self.step()
        self.assertTrue(any("press capture" in t for t in says(out)))
        s.on_input("capture", "shortPress")
        _, calls = self.step()
        self.assertEqual(calls[0][0], "submit")
        self.assertEqual(calls[0][2]["job_id"], first_id)   # same item, no second job

    def test_dropped_link_keeps_photos_and_resumes(self):
        self.to_capture(2)
        self.s.on_link_lost()
        self.step()
        self.assertEqual(self.s.phase, "idle")
        self.advance(400)                                   # nothing talks into the void meanwhile
        self.s.on_hello({})
        out, _ = self.step()
        self.assertEqual(self.s.phase, "capture")
        self.assertEqual(len(self.s.photos), 2)
        self.assertTrue(any("2 photos so far" in t for t in says(out)))

    def test_dropped_link_mid_description_keeps_words(self):
        self.to_capture(3)
        s = self.s
        s.on_speech("done", True, 2); self.step()
        s.on_speech("blue kettle with a", False, 3); self.step()
        s.on_link_lost(); self.step()
        s.on_hello({})
        self.step()
        self.assertEqual(s.phase, "describe")
        s.on_speech("dent. That's it.", True, 4); self.step()
        _, calls = self.advance(3.1)
        self.assertIn("blue kettle with a", calls[0][2]["transcript"])

    def test_old_dropped_link_waits_for_a_wake(self):
        self.to_capture(2)
        self.s.on_link_lost(); self.step()
        self.clock.t += flow.Session.LINK_RESUME + 1
        self.s.on_hello({}); self.step()
        self.assertEqual(self.s.phase, "idle")
        self.assertIsNotNone(self.s.parked)

    def test_dropped_link_during_confirm_needs_fresh_yes(self):
        self.to_confirm()
        self.s.on_link_lost(); self.step()
        self.assertEqual(self.s.phase, "readback")
        self.s.on_hello({})
        out, _ = self.step()
        self.assertTrue(any("Sony headphones" in t for t in says(out)))
        self.s.on_speech("yes", True, 9)
        _, calls = self.step()
        self.assertFalse(any(c[2].get("decision") == "go" for c in calls))

    def test_dropped_link_at_readback_pushes(self):
        self.to_confirm()
        self.s.on_speech("no", True, 8); self.step()
        self.s.on_link_lost()
        out, _ = self.step()
        n = [m for m in out if m["type"] == "notify"]
        self.assertTrue(n and "Sony headphones" in n[0]["payload"]["body"])


class SilentLinkTests(unittest.TestCase):
    def test_silent_phone_is_dropped_and_job_kept(self):
        import asyncio, importlib, os, tempfile
        os.environ["GB_DATA"] = tempfile.mkdtemp()
        os.environ["GB_NTFY_URL"] = "http://127.0.0.1:9"
        import conductor
        importlib.reload(conductor)
        conductor.LINK_SILENT = 0.3

        async def run():
            c = conductor.Conductor()
            c.session = flow.Session(json.loads(json.dumps(MODS)))
            r, w = asyncio.StreamReader(), None

            class T:
                aborted = False
                def abort(self): self.aborted = True; r.feed_eof()

            class W:
                transport = T()
                def write(self, b): pass
                async def drain(self): pass
                def close(self): pass
            w = W()
            c.session.on_input("capture", "doublePress"); c.session.on_speech("list it", True, 1)
            c.session.on_photo(b"x"); c.session.flush()
            loop = asyncio.get_running_loop()
            c.writer = w; c.last_rx = loop.time()

            async def reader_task():
                try:
                    await r.readexactly(2)
                except asyncio.IncompleteReadError:
                    pass
                finally:
                    if c.writer is w:
                        c.writer = None
                        async with c.lock:
                            c.session.on_link_lost(); await c.dispatch()
            rt = loop.create_task(reader_task())
            tk = loop.create_task(c.ticker())
            await asyncio.sleep(0.9)
            tk.cancel()
            await rt
            return w.transport.aborted, c.session.phase, c.session.parked

        aborted, phase, parked = asyncio.run(run())
        self.assertTrue(aborted)
        self.assertEqual(phase, "idle")
        self.assertEqual(len(parked["photos"]), 1)


if __name__ == "__main__":
    unittest.main()
