"""Tests for saved AI chats, Helios Antigravity project/chat feed, photo upload, and follow-ups."""
import asyncio
import base64
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import ai_chats
import assistant
import chat_list
import router
from testkit import Service, Stub


def _http(port, path, login=Service.LOGIN, body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers={"Tailscale-User-Login": login, "Content-Type": "application/json"},
        method=method or ("POST" if body is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class FakeHelios:
    """Minimal mock of Helios agy-voice (:8794) for projects, conversations, history, upload, and turn."""

    def __init__(self):
        self.uploads = []
        self.created = []
        self.turns = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/api/projects":
                    return self._send(200, {"projects": [
                        {"id": "p-hw", "name": "3D Printing and Hardware", "path": "C:\\AGY\\04-Hardware-Maker"},
                        {"id": "p-game", "name": "UE Game Dev", "path": "C:\\AGY\\02-GameDev-UE59"},
                        {"id": "outside-of-project", "name": "Standalone", "path": ""},
                    ]})
                if self.path.startswith("/api/conversations/") and self.path.endswith("/history"):
                    cid = self.path.split("/")[3]
                    return self._send(200, {
                        "messages": [
                            {"role": "user", "text": "Check the glasses bridge", "ts": "2027-01-02T06:00:00Z"},
                            {"role": "assistant", "text": "Bridge is healthy.", "ts": "2027-01-02T06:01:00Z", "model": "Gemini"},
                        ],
                        "thread_meta": {"id": cid, "title": "Meta Glasses Bridge", "projectName": "3D Printing and Hardware"},
                    })
                if self.path.startswith("/api/conversations"):
                    return self._send(200, {"conversations": [
                        {"id": "cid-1", "title": "Meta Glasses Bridge", "projectId": "p-hw",
                         "runState": "RUN_STATE_IDLE", "updateTime": "2027-01-02T06:45:46.241307100Z"},
                        {"id": "cid-2", "title": "Town Roads PCG", "projectId": "p-game",
                         "runState": "RUN_STATE_IDLE", "updateTime": "2027-01-02T05:00:00Z"},
                    ]})
                self._send(404, {"error": "not found"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                if self.path == "/api/upload":
                    fname = self.headers.get("X-Filename", "upload.jpg")
                    outer.uploads.append((fname, raw))
                    return self._send(200, {"ok": True, "path": f"C:\\uploads\\{fname}", "name": fname})
                body = json.loads(raw or b"{}")
                if self.path == "/api/conversations":
                    outer.created.append(body)
                    return self._send(200, {"conversation": {
                        "id": "cid-new", "title": body.get("title") or "New Chat",
                        "projectId": body.get("project_id") or "",
                    }})
                if self.path == "/api/glasses-voice/turn":
                    outer.turns.append(body)
                    return self._send(200, {
                        "ok": True,
                        "reply": f"Helios got: {body.get('text', '')[:60]}",
                        "spoken": f"Helios got: {body.get('text', '')[:60]}",
                        "conversation_id": body.get("conversation_id") or "cid-1",
                    })
                if self.path == "/api/glasses-voice/start":
                    return self._send(200, {"ok": True})
                self._send(404, {"error": "not found"})

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)

    def start(self):
        self.t.start()
        return self

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def test_saved_chats_and_photos(tmp_path):
    jpeg = b"\xff\xd8\xff\xe0test-jpeg"
    s1 = ai_chats.append_turn(None, "What resistor is this?", "It is a 10k ohm resistor.",
                              assistant_name="claude", model="claude-sonnet", jpeg=jpeg,
                              project="Hardware", app="claude", base=tmp_path, now=100)
    assert s1["id"].startswith("g-") and s1["message_count"] == 2
    s2 = ai_chats.append_turn(s1["id"], "What wattage?", "Quarter watt.",
                              assistant_name="claude", base=tmp_path, now=200)
    assert s2["id"] == s1["id"] and s2["message_count"] == 4
    assert s2["title"] == "What resistor is this?"  # keeps first title

    full = ai_chats.get_saved_chat(s1["id"], base=tmp_path)
    assert len(full["messages"]) == 4
    photo_name = full["messages"][0]["photo"]
    assert photo_name and ai_chats.photo_file(s1["id"], photo_name, base=tmp_path).read_bytes() == jpeg
    assert ai_chats.photo_file(s1["id"], "../secret.jpg", base=tmp_path) is None


def test_unified_feed_merges_helios_saved_and_hooks(tmp_path, monkeypatch):
    helios = FakeHelios().start()
    monkeypatch.setenv("GB_HELIOS_BASE_URL", helios.url)
    try:
        hooks = tmp_path / "chats.json"
        chat_list.touch(hooks, {"app": "claude-code", "id": "cc-1", "title": "Fix print hub", "project": "3d-printing"}, now=500)
        # Duplicate Antigravity hook entry should be deduplicated in favor of live Helios entry
        chat_list.touch(hooks, {"app": "antigravity", "id": "cid-1", "title": "Hook title", "project": "Hardware"}, now=400)
        saved = ai_chats.append_turn(None, "Check capacitor", "Looks bulged.", assistant_name="claude",
                                     app="claude", base=tmp_path, now=600)

        feed = ai_chats.unified_feed(hooks, base=tmp_path)
        assert feed["helios_online"] is True
        ids = [c["id"] for c in feed["chats"]]
        assert ids.count("cid-1") == 1  # deduplicated
        assert "cc-1" in ids and saved["id"] in ids
        # Ordered newest-first: Helios 2027 timestamps beat epoch 600 & 500
        assert feed["chats"][0]["id"] == "cid-1"
        assert feed["chats"][0]["source"] == "antigravity"
        proj_names = [p["name"] for p in feed["projects"]]
        assert "3D Printing and Hardware" in proj_names and "UE Game Dev" in proj_names and "3d-printing" in proj_names
    finally:
        helios.stop()


def test_send_to_helios_uploads_photo_and_targets_project(monkeypatch):
    helios = FakeHelios().start()
    monkeypatch.setenv("GB_HELIOS_BASE_URL", helios.url)
    try:
        res = ai_chats.send_to_helios("Check this solder joint", project="Hardware", jpeg=b"\xff\xd8\xffjoint")
        assert "error" not in res
        assert res["saw_photo"] is True
        assert res["conversation_id"] == "cid-new"
        assert len(helios.uploads) == 1 and helios.uploads[0][1] == b"\xff\xd8\xffjoint"
        assert helios.created[0]["project_id"] == "p-hw"
        assert "C:\\uploads\\" in helios.turns[0]["text"]
        assert helios.turns[0]["conversation_id"] == "cid-new"
    finally:
        helios.stop()


def test_assistant_saves_history_and_continues_chat(tmp_path, monkeypatch):
    cfg = json.loads((router.HERE / "models.json").read_text(encoding="utf-8"))
    p = tmp_path / "models.json"
    p.write_text(json.dumps(cfg))
    monkeypatch.setenv("GB_MODELS", str(p))
    monkeypatch.setenv("GB_DATA", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    router._cache["mtime"] = None
    assistant._turns.clear()

    seen_msgs = []
    def fake_chat(target, msgs, **kw):
        seen_msgs.append(msgs)
        return f"Reply #{len(seen_msgs)}"
    monkeypatch.setattr(router, "chat", fake_chat)

    r1 = assistant.turn("ask Claude how big is Mars")
    assert r1["answer"] == "Reply #1" and r1["chat_id"].startswith("g-")
    r2 = assistant.turn("and how long is a day there?", chat_id=r1["chat_id"], force_assistant="claude")
    assert r2["answer"] == "Reply #2" and r2["chat_id"] == r1["chat_id"]
    # Second call received prior user + assistant turns as history
    assert any("how big is mars" in str(m.get("content", "")).lower() for m in seen_msgs[1])
    assert any(m.get("content") == "Reply #1" for m in seen_msgs[1])


def test_gemini_live_project_tools_and_chat_saving(tmp_path):
    """Gemini Live can list projects/chats, send photo to a named project, and saves turns."""
    from test_gemini_live import MockGemini, make_service, open_ready, run

    helios = FakeHelios().start()
    stub = Stub()

    async def go():
        mock = await MockGemini().start()
        svc = Service(stub, folder=tmp_path)
        svc.env["GB_GEMINI_LIVE_URL"] = mock.url
        svc.env["GEMINI_API_KEY"] = "test-key"
        svc.env["GB_HELIOS_BASE_URL"] = helios.url
        svc.start()
        try:
            phone, _ = await open_ready(svc, mock)
            # Send a camera frame so ask_agy can attach it
            await phone.binary(b"\x02\xff\xd8\xff\xe0liveframe")
            await mock.expect("realtimeInput")

            # list_projects returns Helios projects
            await mock.send({"toolCall": {"functionCalls": [{"id": "p1", "name": "list_projects", "args": {}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]["response"]["result"]
            assert resp["helios_online"] is True
            assert any(p["name"] == "3D Printing and Hardware" for p in resp["projects"])

            # list_chats returns Helios chats
            await mock.send({"toolCall": {"functionCalls": [{"id": "c1", "name": "list_chats", "args": {"project": "Hardware"}}]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]["response"]["result"]
            assert any(c["id"] == "cid-1" for c in resp["chats"])

            # ask_agy targeting project + include_photo uploads frame and creates chat in project
            await mock.send({"toolCall": {"functionCalls": [{
                "id": "a1", "name": "ask_agy",
                "args": {"prompt": "Look at this bracket", "project": "Hardware", "include_photo": True}
            }]}})
            resp = (await mock.expect("toolResponse"))["toolResponse"]["functionResponses"][0]["response"]["result"]
            assert resp["saw_photo"] is True and resp["conversation_id"] == "cid-new"
            assert len(helios.uploads) == 1

            # Spoken Live turn is automatically saved to /ai/chats
            await mock.send({"serverContent": {
                "inputTranscription": {"text": "What project am I working on?"},
                "outputTranscription": {"text": "3D Printing and Hardware."},
                "turnComplete": True,
            }}, binary=True)
            await phone.get("turn_complete")

            code, body = _http(svc.port, "/ai/chats?helios=0")
            assert code == 200
            saved = [c for c in json.loads(body)["chats"] if c["app"] == "gemini-live"]
            assert len(saved) == 1 and "What project am I working on?" in saved[0]["title"]
            await phone.close()
        finally:
            await mock.stop()
            svc.stop()
            stub.stop()
            helios.stop()

    run(go())


def test_bridge_ai_chats_http_endpoints(tmp_path):
    helios = FakeHelios().start()
    stub = Stub(screen_text="A 3D-printed bracket.")
    svc = Service(stub, folder=tmp_path)
    svc.env["GB_HELIOS_BASE_URL"] = helios.url
    svc.start()
    try:
        # 1. Create a saved Claude chat and reply to it with a photo
        code, body = _http(svc.port, "/ai/chats", body={"assistant": "claude", "title": "Desk check"})
        assert code == 200
        cid = json.loads(body)["id"]

        photo = base64.b64encode(b"\xff\xd8\xff\xe0img").decode()
        code, body = _http(svc.port, f"/ai/chats/glasses/{cid}/reply",
                           body={"text": "What is this?", "photo_b64": photo})
        rep = json.loads(body)
        assert code == 200 and rep["answer"] == "A 3D-printed bracket." and rep["saw_photo"] is True

        # 2. Fetch detail + saved photo
        code, body = _http(svc.port, f"/ai/chats/glasses/{cid}")
        detail = json.loads(body)
        assert code == 200 and len(detail["messages"]) == 2
        pname = detail["messages"][0]["photo"]
        code, img = _http(svc.port, f"/ai/chats/glasses/{cid}/photo/{pname}")
        assert code == 200 and img == b"\xff\xd8\xff\xe0img"

        # 3. Unified feed includes both Helios Antigravity and the saved Claude chat
        code, body = _http(svc.port, "/ai/chats")
        feed = json.loads(body)
        assert code == 200 and feed["helios_online"] is True
        ids = {c["id"] for c in feed["chats"]}
        assert cid in ids and "cid-1" in ids

        # 4. Fetch Antigravity history & reply straight into it
        code, body = _http(svc.port, "/ai/chats/antigravity/cid-1")
        ag = json.loads(body)
        assert code == 200 and ag["messages"][0]["text"] == "Check the glasses bridge"

        code, body = _http(svc.port, "/ai/chats/antigravity/cid-1/reply",
                           body={"text": "Take a look", "photo_b64": photo})
        ag_rep = json.loads(body)
        assert code == 200 and ag_rep["saw_photo"] is True and "Helios got:" in ag_rep["answer"]

        # 5. Auth check
        code, _ = _http(svc.port, "/ai/chats", login="other@else")
        assert code == 403
    finally:
        svc.stop()
        stub.stop()
        helios.stop()
