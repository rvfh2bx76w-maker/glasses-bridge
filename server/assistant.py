"""Any AI answers through the glasses: Mike picks which AI answers, by voice or in the app.

models.json "assistants" lists the AIs (Claude, GPT, Gemini, Grok, a local model ...). Each one is a
list of {provider, model} targets tried in order, so the keys never leave EVO-X1: the phone sends
words (or a short voice clip) and a photo, and gets back the answer to speak.

Spoken choices:
    "use Claude" / "switch to GPT" / "talk to Gemini"      -> that AI answers from now on
    "ask Claude what's this" / "Claude, what's this"      -> that AI answers this one question
    anything else                                          -> the current AI answers

The current choice is kept in data/assistant.json so it survives a restart.
"""
import base64, json, re, threading, time
from pathlib import Path

import ai_chats, logutil, router

_lock = threading.Lock()
SYSTEM = ("You are {say}, answering a question Mike asked out loud while wearing camera glasses. "
          "If an image is attached, it is what his glasses see right now. Answer in one to three short "
          "spoken sentences, plain words, no lists or markdown. If the image doesn't show enough to "
          "answer, say what you can see and what you'd need.")
TRANSCRIBE = ("Write down exactly what the speaker says in this clip, as plain text, nothing else. "
              "If nobody speaks, reply with nothing.")
# Questions that need to see: the phone takes a photo with the glasses before asking.
_VISION = re.compile(r"\b(look(ing)?|see|seeing|this|these|those|in front|holding|read|reading|"
                     r"what am i|what is it|what's it|what is this|what's this|identify|color|colour|"
                     r"how many|which one|sign|label|screen|take a picture|take a photo|snap a photo|"
                     r"snap this|capture this|photo of)\b")
_LEAD = re.compile(r"^(hey|ok|okay|so|um|uh|please)\s+")


# Paid AIs: a cap on turns, so a TV or a stuck trigger can't run up a bill. models.json
# "assistant_limits" {"per_minute": 8, "per_day": 200} can change it.
_turns = []


def _over_limit(now=None):
    now = time.time() if now is None else now
    try:
        lim = router.config().get("assistant_limits") or {}
    except Exception:
        lim = {}
    per_min, per_day = int(lim.get("per_minute", 8)), int(lim.get("per_day", 200))
    with _lock:
        _turns[:] = [t for t in _turns if now - t < 86400]
        if sum(1 for t in _turns if now - t < 60) >= per_min:
            return "That's a lot of questions in a minute. Give me a moment."
        if len(_turns) >= per_day:
            return "That's today's limit for AI questions. It resets in a day."
        _turns.append(now)
    return None


def log(msg):
    logutil.log("assistant", msg)


def state_file():
    return logutil.data_dir() / "assistant.json"


def catalog():
    """{name: spec} from models.json; spec = {say, aliases, vision, models}."""
    try:
        cfg = router.config().get("assistants") or {}
    except Exception:
        cfg = {}
    out = {}
    for name, spec in cfg.items():
        if name.startswith("_") or not isinstance(spec, dict) or not spec.get("models"):
            continue
        out[name] = {"say": spec.get("say") or name.title(),
                     "aliases": [a.lower() for a in spec.get("aliases", [])],
                     "vision": spec.get("vision", True) is not False,
                     "models": spec["models"]}
    if "antigravity" not in out:
        out["antigravity"] = {"say": "Antigravity", "aliases": ["agy", "anti gravity"],
                              "vision": True, "models": [{"provider": "helios", "model": "antigravity"}]}
    return out


def current():
    cat = catalog()
    try:
        name = json.loads(state_file().read_text(encoding="utf-8")).get("current")
    except (OSError, ValueError):
        name = None
    if name in cat:
        return name
    try:
        name = router.config().get("assistant_default")
    except Exception:
        name = None
    return name if name in cat else next(iter(cat), None)


def set_current(name):
    if name not in catalog():
        return False
    with _lock:
        state_file().write_text(json.dumps({"current": name, "at": time.time()}), encoding="utf-8")
    log(f"now answering: {name}")
    return True


def choices():
    cat = catalog()
    return {"current": current(),
            "choices": [{"name": n, "say": s["say"], "vision": s["vision"]} for n, s in cat.items()]}


def _norm(text):
    t = (text or "").lower().replace("\u2019", "'")
    t = re.sub(r"[^a-z0-9' ,]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return _LEAD.sub("", t)


def _names():
    """[(spoken form, name)], longest first so 'claude opus' wins over 'claude'."""
    pairs = []
    for name, spec in catalog().items():
        for a in {name.lower(), spec["say"].lower(), *spec["aliases"]}:
            pairs.append((a, name))
    return sorted(pairs, key=lambda p: -len(p[0]))


def parse(text):
    """-> ("use", name, "") | ("ask", name, question) | (None, None, text)."""
    t = _norm(text)
    for spoken, name in _names():
        s = re.escape(spoken)
        if re.fullmatch(rf"(use|switch to|change to|talk to|go with|let's use|lets use|answer with) (the )?{s}"
                        rf"( instead| from now on| now| please| for now)?", t):
            return "use", name, ""
        m = re.match(rf"(ask|hey) {s}[ ,]+(?P<q>.+)", t) or re.match(rf"{s}, (?P<q>.+)", t)
        if m:
            return "ask", name, m.group("q").strip(" ,")
    return None, None, (text or "").strip()


def wants_vision(question):
    return bool(_VISION.search(_norm(question)))


def answer(question, jpeg=None, name=None, chat_id=None, project="", save=True):
    """Ask one AI. -> {answer, assistant, say, model, saw_photo, chat_id?} or {error, assistant}."""
    cat = catalog()
    name = name if name in cat else current()
    if not name:
        return {"error": "No AI is set up in models.json."}
    spec = cat[name]
    question = (question or "").strip()
    if not question:
        return {"error": "I didn't catch a question.", "assistant": name}
    if name == "antigravity":
        res = ai_chats.send_to_helios(question, conversation_id=chat_id, project=project, jpeg=jpeg)
        if "error" in res:
            return {"error": res["error"], "assistant": name}
        out = {"answer": (res.get("spoken") or res.get("reply") or "")[:1500], "assistant": name,
               "say": spec["say"], "model": "antigravity", "saw_photo": bool(res.get("saw_photo"))}
        if res.get("conversation_id"):
            out["chat_id"] = res["conversation_id"]
            out["source"] = "antigravity"
        return out
    content = [{"type": "text", "text": question}]
    use_photo = bool(jpeg) and spec["vision"]
    if use_photo:
        content.insert(0, {"type": "image_url", "image_url": {
            "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}})
    msgs = [{"role": "system", "content": SYSTEM.format(say=spec["say"])}]
    if chat_id:
        prior = ai_chats.get_saved_chat(chat_id)
        if prior:
            for m in (prior.get("messages") or [])[-16:]:
                if m.get("role") in ("user", "assistant") and m.get("text"):
                    msgs.append({"role": m["role"], "content": m["text"]})
    msgs.append({"role": "user", "content": content})
    last = None
    t0 = time.monotonic()
    for target in spec["models"]:
        try:
            text = (router.chat(target, msgs, max_tokens=400, timeout=30) or "").strip()
        except Exception as e:                 # next target; never log the text: it may hold a key
            last = type(e).__name__
            continue
        if text:
            log(f"{name} answered via {target.get('provider')} {target.get('model')} in "
                f"{time.monotonic() - t0:.1f} s ({'with' if use_photo else 'without'} a photo)")
            out = {"answer": text[:1500], "assistant": name, "say": spec["say"],
                   "model": target.get("model"), "saw_photo": use_photo}
            if save:
                try:
                    saved = ai_chats.append_turn(
                        chat_id, question, out["answer"], assistant_name=name,
                        model=str(target.get("model") or ""),
                        jpeg=jpeg if use_photo else None, project=project, app=name)
                    if saved:
                        out["chat_id"] = saved["id"]
                        out["source"] = "glasses"
                except Exception:
                    pass
            return out
    log(f"{name} didn't answer ({last or 'empty'})")
    return {"error": f"{spec['say']} didn't answer just now.", "assistant": name}


def transcribe(wav):
    """Words in a short WAV clip, using models.json default/transcribe (Gemini by default)."""
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": TRANSCRIBE},
        {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}}]}]
    text, target = router.run("assistant", "transcribe", msgs, max_tokens=200, timeout=30)
    return (text or "").strip()


def turn(text=None, wav=None, jpeg=None, chat_id=None, project="", force_assistant=None):
    """One spoken turn. Returns what the phone should do:
        {heard, assistant, say, answer, chat_id?}  speak the answer
        {heard, need_photo: true, ...}             take a photo and send the same turn again with it
        {heard, error}                             speak the error
    """
    heard = (text or "").strip()
    if not heard and not wav:
        return {"heard": "", "error": "I didn't catch anything."}
    if jpeg is None:  # the photo retry is the same question, not a new one
        over = _over_limit()
        if over:
            log("turn refused: over the limit")
            return {"heard": heard, "error": over}
    if not heard and wav:
        try:
            heard = transcribe(wav)
        except Exception as e:
            log(f"transcribe failed: {type(e).__name__}")
            return {"heard": "", "error": "I couldn't hear that. Try again."}
    if not heard:
        return {"heard": "", "error": "I didn't catch anything."}
    kind, name, question = parse(heard)
    cat = catalog()
    if kind == "use" and not force_assistant:
        set_current(name)
        say = cat[name]["say"]
        return {"heard": heard, "assistant": name, "say": say, "switched": True,
                "answer": f"Okay, {say} will answer from now on."}
    target = (force_assistant if force_assistant in cat else None) or name or current()
    if target is None:
        return {"heard": heard, "error": "No AI is set up yet."}
    q = question if kind == "ask" else heard
    if jpeg is None and cat[target]["vision"] and wants_vision(q):
        return {"heard": heard, "assistant": target, "say": cat[target]["say"], "need_photo": True}
    if chat_id or project:
        out = answer(q, jpeg, target, chat_id=chat_id, project=project)
    else:
        out = answer(q, jpeg, target)
    out["heard"] = heard
    return out
