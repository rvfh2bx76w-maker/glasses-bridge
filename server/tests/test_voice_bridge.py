"""Tests for the Helios live 2-way voice bridge and glasses-bridge converse flow."""
import asyncio
import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import conductor
import flow
import helios_voice_bridge as hvb
import intents


class FakeClock:
    def __init__(self, start=100.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, secs):
        self.t += secs


def test_speakable_strips_markdown_and_truncates():
    raw = "## Status\n- **Build passed** on `main`.\nSee [logs](https://example.com).\n```python\nprint(1)\n```"
    out = hvb.speakable(raw)
    assert "##" not in out
    assert "**" not in out
    assert "https://example.com" not in out
    assert "code omitted" in out
    assert "Build passed on main." in out

    long_text = "First sentence here. " * 40
    cut = hvb.speakable(long_text, limit=120)
    assert len(cut) <= 160
    assert cut.endswith("More is in the thread.")


def test_intents_voice_helpers():
    assert intents.voice_exit("hang up")
    assert intents.voice_exit("okay bye please")
    assert intents.voice_exit("End conversation.")
    assert not intents.voice_exit("tell me how to hang up a picture")

    assert intents.voice_new_chat("new chat")
    assert intents.voice_new_chat("start a new conversation")
    assert not intents.voice_new_chat("what is new")

    assert intents.voice_switch("switch to hermes") is None   # Hermes is retired
    assert intents.voice_switch("hey talk to AGY") == "antigravity"
    assert intents.voice_switch("tell me about the weather") is None


def test_agy_agentapi_primary_and_transcript_poll(tmp_path):
    cid = "conv-123"
    log_dir = tmp_path / cid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    transcript = log_dir / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"type": "PLANNER_RESPONSE", "content": "Old message"}) + "\n",
        encoding="utf-8",
    )

    sent = []

    def fake_agentapi(target_cid, text):
        sent.append((target_cid, text))
        # Simulate the open AGY desktop thread writing a reply to transcript.jsonl
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Got it, **checking** now."}) + "\n")
        return True, "ok"

    voice_log = []
    fake_agy = SimpleNamespace(
        discover_ls=lambda: ("127.0.0.1:49878", "tok"),
        list_conversations=lambda project_id=None, page_size=20: [{"id": cid, "title": "Main GUI Thread"}],
        append_voice_message=lambda c, role, text, model="": voice_log.append((c, role, text)),
    )

    mgr = hvb.VoiceBridgeManager(
        agy_bridge_mod=fake_agy,
        agentapi_sender=fake_agentapi,
        brain_dir=tmp_path,
        reply_wait_s=2.0,
        poll_interval_s=0.05,
    )

    st = mgr.start(agent="antigravity", session_key="s1")
    assert st["ok"] is True
    assert st["thread_id"] == cid
    assert st["thread_title"] == "Main GUI Thread"

    res = mgr.turn("s1", "What is failing in pytest?")
    assert res["ok"] is True
    assert res["via"] == "agentapi"
    assert sent == [(cid, "What is failing in pytest?")]
    assert "checking now" in res["spoken"]
    assert ("conv-123", "user", "What is failing in pytest?") in voice_log

    # Async update arrives later in the same open AGY transcript
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "All 12 tests are green."}) + "\n")
    polled = mgr.poll("s1")
    assert len(polled["updates"]) == 1
    assert "12 tests are green" in polled["updates"][0]["spoken"]


def test_agy_fallback_when_agentapi_fails(tmp_path):
    async def fake_run(prompt, conversation_id=None):
        return {"ok": True, "conversation_id": conversation_id, "reply": "Fallback reply ready."}

    fake_agy = SimpleNamespace(
        discover_ls=lambda: ("127.0.0.1:49878", "tok"),
        list_conversations=lambda project_id=None, page_size=20: [{"id": "c-fb", "title": "Fallback"}],
        run_agy_turn=fake_run,
    )
    mgr = hvb.VoiceBridgeManager(
        agy_bridge_mod=fake_agy,
        agentapi_sender=lambda cid, text: (False, "unavailable"),
        brain_dir=tmp_path,
    )
    mgr.start(agent="antigravity", session_key="s-fb")
    res = mgr.turn("s-fb", "hello")
    assert res["ok"] is True
    assert res["via"] == "agy_cli"
    assert "Fallback reply ready." in res["spoken"]


def test_hermes_turn_and_job_poll():
    calls = []
    voice_log = []

    async def fake_run_hermes(prompt, profile="default", session_id=None, title=None):
        calls.append((profile, session_id, prompt))
        return {
            "ok": True,
            "session_id": "sess-99",
            "reply": "Dispatched job 20261218T205418Z-abcdef to code-build.",
        }

    async def fake_job_status(job_id):
        return {"ok": True, "job_id": job_id, "output": "Status: done\nResult: Patched cleanly."}

    fake_hermes = SimpleNamespace(
        list_sessions=lambda profile=None, limit=5: [{"id": "sess-99", "title": "Orchestrator Main"}],
        run_hermes_turn=fake_run_hermes,
        append_hermes_voice_message=lambda prof, sid, role, text, model="": voice_log.append((prof, sid, role, text)),
        job_status=fake_job_status,
    )

    mgr = hvb.VoiceBridgeManager(hermes_bridge_mod=fake_hermes)
    st = mgr.start(agent="hermes", session_key="sh", profile="orchestrator")
    assert st["ok"] is True
    assert st["thread_id"] == "sess-99"

    res = mgr.turn("sh", "Fix the failing unit test")
    assert res["ok"] is True
    assert res["via"] == "hermes_cli"
    assert calls == [("orchestrator", "sess-99", "Fix the failing unit test")]
    assert "20261218T205418Z-abcdef" in res["tracked_jobs"]

    polled = mgr.poll("sh")
    assert len(polled["updates"]) == 1
    assert "Patched cleanly" in polled["updates"][0]["spoken"]


def test_auth_header_check(monkeypatch):
    monkeypatch.setenv(hvb.AUTH_TOKEN_ENV, "test-token-123")
    assert not hvb._check_auth({})
    assert not hvb._check_auth({"Authorization": "Bearer wrong"})
    assert hvb._check_auth({"Authorization": "Bearer test-token-123"})
    assert hvb._check_auth({"X-Voice-Bridge-Token": "test-token-123"})


def _voice_modules(endpoint="http://127.0.0.1:9999/api/glasses-voice"):
    return {
        "voice-agy": {
            "title": "Talk to AGY",
            "say": "talk to Antigravity",
            "mode": "live_voice",
            "agent": "antigravity",
            "phrases": ["talk to antigravity", "antigravity", "agy"],
            "endpoint": endpoint,
            "photos": {"min": 0, "max": 0},
        },
    }


def test_flow_converse_full_lifecycle():
    clock = FakeClock()
    s = flow.Session(_voice_modules(), clock=clock)
    s.on_hello({})
    s.flush()

    # Wake and choose Talk to AGY
    s.on_cmd("wake")
    s.on_speech("talk to antigravity", True, seq=1)
    out, calls = s.flush()
    assert s.phase == "converse"
    assert calls[0][0] == "voice_start"
    assert calls[0][2]["agent"] == "antigravity"
    assert any(m["type"] == "listen" and m["payload"]["mode"] == "dictation" for m in out)

    s.on_voice_reply("voice_start", True, {"agent": "antigravity", "thread_title": "AGY Main"})
    s.flush()

    # Spoken turn goes immediately (no 3s send grace)
    s.on_speech("Check git status on Helios", True, seq=2)
    out, calls = s.flush()
    assert len(calls) == 1
    assert calls[0][0] == "voice_turn"
    assert calls[0][2]["text"] == "Check git status on Helios"
    assert s.phase == "converse"

    s.on_voice_reply("voice_turn", True, {"agent": "antigravity", "spoken": "Clean working tree."})
    out, _ = s.flush()
    assert any(m["type"] == "say" and "Clean working tree." in m["payload"]["text"] for m in out)

    # "Switch to Hermes" is now just words for Antigravity (Hermes is retired)
    s.on_speech("switch to hermes", True, seq=3)
    out, calls = s.flush()
    assert calls[0][0] == "voice_turn" and calls[0][2]["text"] == "switch to hermes"
    s.on_voice_reply("voice_turn", True, {"agent": "antigravity", "spoken": "Hermes is retired."})
    s.flush()

    # Re-pick Antigravity mid-conversation
    s.on_speech("switch to agy", True, seq=4)
    out, calls = s.flush()
    assert calls[0][0] == "voice_switch"
    assert calls[0][2]["agent"] == "antigravity"
    assert any(m["type"] == "say" and "Switching to Antigravity." in m["payload"]["text"] for m in out)
    s.on_voice_reply("voice_switch", True, {"agent": "antigravity", "thread_title": "AGY Main", "spoken": "Connected to Antigravity."})
    out, _ = s.flush()
    assert any(m["type"] == "say" and "Connected to Antigravity." in m["payload"]["text"] for m in out)

    # Poll speaks async updates
    clock.advance(s.s.converse_poll + 0.1)
    s.tick()
    _, calls = s.flush()
    assert calls[0][0] == "voice_poll"
    s.on_voice_reply("voice_poll", True, {"updates": [{"spoken": "Background job finished."}]})
    out, _ = s.flush()
    assert any(m["type"] == "say" and "Background job finished." in m["payload"]["text"] for m in out)

    # Hang up ends cleanly
    s.on_speech("hang up", True, seq=4)
    out, calls = s.flush()
    assert s.phase == "idle"
    assert calls[0][0] == "voice_end"
    assert any(m["type"] == "listen" and m["payload"]["mode"] == "off" for m in out)


def test_conductor_end_to_end_with_helios_http_server(tmp_path):
    cid = "e2e-conv"
    log_dir = tmp_path / cid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    transcript = log_dir / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")

    def fake_agentapi(target_cid, text):
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "PLANNER_RESPONSE", "content": f"Heard: {text}"}) + "\n")
        return True, "ok"

    fake_agy = SimpleNamespace(
        discover_ls=lambda: ("127.0.0.1:49878", "tok"),
        list_conversations=lambda project_id=None, page_size=20: [{"id": cid, "title": "E2E Thread"}],
    )
    mgr = hvb.VoiceBridgeManager(
        agy_bridge_mod=fake_agy,
        agentapi_sender=fake_agentapi,
        brain_dir=tmp_path,
        reply_wait_s=2.0,
        poll_interval_s=0.05,
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), hvb.make_handler(mgr))
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    try:
        async def run():
            c = conductor.Conductor()
            c.session = flow.Session(_voice_modules(f"http://127.0.0.1:{port}/api/glasses-voice"))
            spoken = []

            async def fake_send(type_, payload):
                if type_ == "say":
                    spoken.append(payload["text"])

            c.send = fake_send
            await c.on_text(json.dumps({"type": "cmd", "payload": {"name": "module", "arg": "voice-agy"}}).encode())
            await asyncio.sleep(0.25)
            await c.on_text(json.dumps({"type": "speech", "payload": {"text": "test live bridge", "final": True, "seq": 1}}).encode())
            for _ in range(30):
                if any("Heard: test live bridge" in s for s in spoken):
                    break
                await asyncio.sleep(0.05)
            assert any("Heard: test live bridge" in s for s in spoken), f"spoken={spoken}"
            await c.on_text(json.dumps({"type": "speech", "payload": {"text": "hang up", "final": True, "seq": 2}}).encode())
            await asyncio.sleep(0.15)
            assert c.session.phase == "idle"

        asyncio.run(run())
    finally:
        httpd.shutdown()
        httpd.server_close()
