"""Claude's own API first (the plan's monthly credits), OpenRouter when it can't answer."""
import io, json, urllib.error

import router

MSGS = [{"role": "system", "content": "Be brief."},
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
            {"type": "text", "text": "what's this"}]}]


def _run(monkeypatch, replies, key="k"):
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        reply = replies[len(seen) - 1]
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(router.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(router, "secret", lambda name: key if name == "GLASSES_ANTHROPIC_API_KEY" else "or")
    router._cache["mtime"] = None
    text, target = router.run("live", "ask_claude", MSGS, max_tokens=400)
    return text, target, seen


def test_claude_answers_through_its_own_api(monkeypatch):
    text, target, seen = _run(monkeypatch, [{"stop_reason": "end_turn", "content": [
        {"type": "thinking", "thinking": ""}, {"type": "text", "text": "A screw."}]}])
    assert (text, target["provider"]) == ("A screw.", "anthropic")
    req = seen[0]
    assert req.full_url == "https://api.anthropic.com/v1/messages" and req.get_header("X-api-key") == "k"
    body = json.loads(req.data)
    assert body["system"] == "Be brief." and "temperature" not in body
    assert body["messages"][0]["content"][0]["source"] == {
        "type": "base64", "media_type": "image/jpeg", "data": "QUJD"}


def test_used_up_credits_fall_back_to_openrouter(monkeypatch):
    broke = urllib.error.HTTPError("u", 400, "credit balance is too low", {}, None)
    text, target, seen = _run(monkeypatch, [broke, {"choices": [{"message": {"content": "A nut."}}]}])
    assert (text, target["provider"], len(seen)) == ("A nut.", "openrouter", 2)


def test_without_a_claude_key_it_is_as_before(monkeypatch):
    text, target, seen = _run(monkeypatch, [{"choices": [{"message": {"content": "A nut."}}]}], key=None)
    assert target["provider"] == "openrouter" and len(seen) == 1 and "openrouter" in seen[0].full_url
