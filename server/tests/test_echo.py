"""Our own voice coming back through the glasses mic must not count as his words (Dec 16 glasses test)."""
import json, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow  # noqa: E402
from test_conductor import MODS, Clock, says  # noqa: E402


class EchoTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.s = flow.Session(json.loads(json.dumps(MODS)), clock=self.clock)

    def test_real_echoes_from_the_glasses_are_caught(self):
        self.s.say("I didn't hear a description. Tell me about it, then say done.")
        self.assertTrue(self.s.is_echo("Tell me about. I didn't care description. Tell me about it."))
        self.s.say("List it. Take 3 to 5 photos: say photo, or press the capture button. Say done when you have them all.")
        self.assertTrue(self.s.is_echo("Listen. Take free to make photos, save photo or press the capture button."))

    def test_his_words_are_kept(self):
        self.s.say("8. That's the most I take. Now tell me about it, then say done.")
        for his in ("Cancel.", "done", "Blue Nike running shoe size ten, worn twice",
                    "it's a vintage camera lens with the cap"):
            self.assertFalse(self.s.is_echo(his), his)

    def test_a_command_from_the_menu_is_his(self):
        self.s.say("Ready. Say list it, or read the screen.")
        for his in ("Read the screen, please.", "list it", "read the screen"):
            self.assertFalse(self.s.is_echo(his), his)

    def test_echo_window_runs_out(self):
        self.s.say("I didn't hear a description. Tell me about it, then say done.")
        self.clock.t += 13
        self.assertFalse(self.s.is_echo("Tell me about it, then say done."))

    def test_second_empty_done_says_check_the_app(self):
        self.s.on_cmd("module", "list-it")
        for _ in range(3):
            self.s.on_photo(b"x")
        self.s.on_cmd("done", None)
        self.s.flush()
        self.s.on_cmd("done", None)
        first = says(self.s.flush()[0])
        self.s.on_cmd("done", None)
        second = says(self.s.flush()[0])
        self.assertIn("I didn't hear a description", " ".join(first))
        self.assertIn("I'm not hearing you", " ".join(second))


if __name__ == "__main__":
    unittest.main()


class ConductorEchoTests(unittest.TestCase):
    def test_echo_is_dropped_and_phone_log_lands_in_bridge_log(self):
        import asyncio, os, tempfile
        os.environ["GB_DATA"] = tempfile.mkdtemp()
        import importlib, logutil, conductor
        logutil._logger = None
        importlib.reload(conductor)
        c = conductor.Conductor()
        c.session.say("I didn't hear a description. Tell me about it, then say done.")
        before = list(c.session.text_parts)

        async def run():
            await c.on_text(json.dumps({"type": "speech", "payload": {
                "text": "Tell me about. I didn't care description. Tell me about it.", "final": True}}).encode())
            await c.on_text(json.dumps({"type": "log", "payload": {"lines": ["speech: glasses started", "x" * 500]}}).encode())
        asyncio.run(run())
        self.assertEqual(c.session.text_parts, before)
        self.assertFalse(any(h["type"] == "speech" for h in c.history))
        for h in logutil._get().handlers:
            h.flush()
        text = (Path(os.environ["GB_DATA"]) / "bridge.log").read_text(encoding="utf-8")
        self.assertIn("echo dropped", text)
        self.assertIn("[phone] speech: glasses started", text)
        self.assertNotIn("x" * 301, text)
