"""Any-AI answers: spoken choice, one-off asks, photo requests, and the HTTP endpoints."""
import base64, json
import pytest
import assistant, router
import urllib.error, urllib.request
from testkit import Service, Stub


def _req(port, path, login, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                               headers={"Tailscale-User-Login": login, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def http_get(port, path, login):
    return _req(port, path, login)


def http_post(port, path, body, login):
    return _req(port, path, login, body)


@pytest.fixture
def models(tmp_path, monkeypatch):
    cfg = json.loads((router.HERE / "models.json").read_text(encoding="utf-8"))
    p = tmp_path / "models.json"
    p.write_text(json.dumps(cfg))
    monkeypatch.setenv("GB_MODELS", str(p))
    monkeypatch.setenv("GB_DATA", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    router._cache["mtime"] = None
    assistant._turns.clear()
    return cfg


def test_parse_spoken_choices(models):
    assert assistant.parse("Use Claude") == ("use", "claude", "")
    assert assistant.parse("okay switch to chat GPT from now on") == ("use", "gpt", "")
    assert assistant.parse("talk to the local model") == ("use", "local", "")
    assert assistant.parse("Ask Grok, what's the tallest building?") == ("ask", "grok", "what's the tallest building")
    assert assistant.parse("Claude, what am I looking at") == ("ask", "claude", "what am i looking at")
    kind, name, q = assistant.parse("what time does the hardware store close")
    assert kind is None and name is None and q == "what time does the hardware store close"
    # a name in the middle of a sentence is just words
    assert assistant.parse("tell me about Claude Shannon")[0] is None


def test_vision_words():
    assert assistant.wants_vision("what am I looking at")
    assert assistant.wants_vision("read this label")
    assert not assistant.wants_vision("what's the capital of France")
    assert not assistant.wants_vision("is that true")  # "that" alone doesn't need a photo


def test_turn_limit(models, monkeypatch):
    models["assistant_limits"] = {"per_minute": 2, "per_day": 3}
    import os, pathlib
    pathlib.Path(os.environ["GB_MODELS"]).write_text(json.dumps(models))
    router._cache["mtime"] = None
    monkeypatch.setattr(assistant, "answer", lambda q, j=None, n=None: {"answer": "ok", "assistant": n})
    assert assistant.turn("hello there")["answer"] == "ok"
    assert assistant.turn("hello again")["answer"] == "ok"
    assert "a minute" in assistant.turn("third one")["error"]
    # the photo retry of a question doesn't count again
    assert assistant.turn("what is this", jpeg=b"x")["answer"] == "ok"
    assistant._turns[:] = [t - 120 for t in assistant._turns]
    assert assistant.turn("later")["answer"] == "ok"
    assistant._turns[:] = [t - 120 for t in assistant._turns]
    assert "today's limit" in assistant.turn("and later")["error"]


def test_turn_switch_ask_and_photo(models, monkeypatch):
    seen = []

    def fake_chat(target, msgs, **kw):
        seen.append((target["model"], "image_url" in json.dumps(msgs)))
        return f"answer from {target['model']}"
    monkeypatch.setattr(router, "chat", fake_chat)

    assert assistant.current() == "gemini"
    out = assistant.turn("use Claude")
    assert out["switched"] and out["answer"] == "Okay, Claude will answer from now on."
    assert assistant.current() == "claude"           # kept in data/assistant.json

    out = assistant.turn("how far is the moon")
    assert out["assistant"] == "claude" and out["answer"] == "answer from claude-sonnet-5-6"   # Claude's own API first
    out = assistant.turn("ask GPT how far is the moon")
    assert out["assistant"] == "gpt" and "openai/" in out["answer"]
    assert assistant.current() == "claude"           # a one-off ask doesn't switch

    out = assistant.turn("what am I looking at")
    assert out.get("need_photo") and "answer" not in out
    out = assistant.turn("what am I looking at", jpeg=b"\xff\xd8jpeg")
    assert out["saw_photo"] and seen[-1][1] is True


def test_first_model_fails_second_answers(models, monkeypatch):
    def fake_chat(target, msgs, **kw):
        if target["model"] in ("claude-sonnet-5-6", "anthropic/claude-sonnet-5.6"):
            raise OSError("down")
        return "fallback answer"
    monkeypatch.setattr(router, "chat", fake_chat)
    out = assistant.answer("hi", name="claude")
    assert out["answer"] == "fallback answer" and out["model"] == "anthropic/claude-sonnet-4.5"


def test_http_endpoints(tmp_path):
    stub = Stub(screen_text="A blue mug.")
    svc = Service(stub, folder=tmp_path).start()
    try:
        code, body = http_get(svc.port, "/assistant.json", Service.LOGIN)
        d = json.loads(body)
        assert code == 200 and d["current"] == "gemini"
        assert {"claude", "gpt", "gemini", "local"} <= {c["name"] for c in d["choices"]}

        code, body = http_post(svc.port, "/assistant/use", {"name": "grok"}, Service.LOGIN)
        assert code == 200 and json.loads(body)["current"] == "grok"
        code, _ = http_post(svc.port, "/assistant/use", {"name": "nobody"}, Service.LOGIN)
        assert code == 400

        code, body = http_post(svc.port, "/assistant/turn", {"text": "what is this"}, Service.LOGIN)
        assert json.loads(body)["need_photo"] is True
        photo = base64.b64encode(b"\xff\xd8fake").decode()
        code, body = http_post(svc.port, "/assistant/turn", {"text": "what is this", "photo_b64": photo}, Service.LOGIN)
        out = json.loads(body)
        assert code == 200 and out["answer"] == "A blue mug." and out["assistant"] == "grok"
        assert any(c[1].get("model") == "stub-grok" for c in stub.calls)

        code, _ = http_get(svc.port, "/assistant.json", "someone@else")
        assert code == 403
    finally:
        svc.stop()
        stub.stop()


def test_wakeword_files(tmp_path):
    stub = Stub()
    svc = Service(stub, folder=tmp_path)
    try:
        svc.start()
        code, body = http_get(svc.port, "/wakeword.json", Service.LOGIN)
        d = json.loads(body)
        assert code == 200 and d["ready"] is False and d["phrase"] == "Hey Jarvis"
        svc.stop()
        ww = tmp_path / "data" / "wakeword"
        ww.mkdir(parents=True, exist_ok=True)
        for n in ("melspectrogram.tflite", "embedding_model.tflite", "hey_jarvis_v0.1.tflite"):
            (ww / n).write_bytes(n.encode())
        (ww / "secret.txt").write_text("no")
        svc.start()
        code, body = http_get(svc.port, "/wakeword.json", Service.LOGIN)
        d = json.loads(body)
        assert d["ready"] and [f["name"] for f in d["files"]][-1] == "hey_jarvis_v0.1.tflite"
        code, body = http_get(svc.port, "/wakeword/hey_jarvis_v0.1.tflite", Service.LOGIN)
        assert code == 200 and body == b"hey_jarvis_v0.1.tflite"
        assert http_get(svc.port, "/wakeword/secret.txt", Service.LOGIN)[0] == 404
        assert http_get(svc.port, "/wakeword/..%2Fconfig.json", Service.LOGIN)[0] == 404
        assert http_get(svc.port, "/wakeword.json", "someone@else")[0] == 403
    finally:
        svc.stop()
        stub.stop()


def _post_bytes(port, path, data, headers, login):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                               headers={"Tailscale-User-Login": login, **headers})
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, json.loads(raw) if raw.startswith(b"{") else {}


def test_phone_captures(tmp_path):
    stub = Stub()
    svc = Service(stub, folder=tmp_path)
    try:
        svc.start()
        jpeg = b"\xff\xd8\xff\xe0" + b"photo" * 100
        h = {"X-Capture-Kind": "screenshot", "X-Capture-Taken": "1798790400000", "Content-Type": "image/jpeg"}
        code, d = _post_bytes(svc.port, "/captures", jpeg, h, Service.LOGIN)
        assert code == 200 and d["duplicate"] is False and d["file"].endswith(".jpg") and "_screenshot_" in d["file"]
        # falls back to data/captures here: the Google Drive folder isn't on this machine
        saved = tmp_path / "data" / "captures" / d["file"]
        assert saved.read_bytes() == jpeg
        # List It moves files away; the same picture isn't written again
        saved.unlink()
        code, d2 = _post_bytes(svc.port, "/captures", jpeg, h, Service.LOGIN)
        assert code == 200 and d2["duplicate"] is True and not saved.exists()
        code, d3 = _post_bytes(svc.port, "/captures", b"hello", h, Service.LOGIN)
        assert code == 400
        code, d4 = _post_bytes(svc.port, "/captures", jpeg, h, "someone@else")
        assert code == 403
        code, body = http_get(svc.port, "/captures.json", Service.LOGIN)
        assert code == 200 and json.loads(body)["total"] == 1
    finally:
        svc.stop()
        stub.stop()
