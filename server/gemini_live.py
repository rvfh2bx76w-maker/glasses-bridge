"""Gemini Live voice for the glasses: the iPhone's /live socket <-> Gemini BidiGenerateContent.

The phone sends microphone audio (and live camera frames); this module relays them to Gemini Live and
sends Gemini's spoken answer back. Gemini can also call five tools, which run here on EVO-X1:
start_module, read_screen, get_status, ask_agy, ask_claude, ask_ai, set_ai. (Hermes is retired.)

iPhone -> EVO-X1 (wss://HOST/live)
  binary  0x01 + PCM16 16 kHz mono LE         microphone
  binary  0x02 + JPEG                          camera still
  text    {"type":"start","voice":?,"model":?}  connect to Gemini and send setup
  text    {"type":"text","text":"..."}          typed words
  text    {"type":"stop"}                       hang up Gemini cleanly
EVO-X1 -> iPhone
  binary  0x03 + PCM16 24 kHz mono LE          Gemini's voice
  text    ready{model,voice} | transcript{role,text} | interrupted | turn_complete
          | tool{name,status,summary} | error{message} | go_away{detail} | stopped

Standard library only (wsclient.py dials out; wsproto.py is the server side). The API key comes
from env GEMINI_API_KEY, else the estate vault (models.json provider "gemini", key_secret). It is
sent in the x-goog-api-key header and never logged.
"""
import asyncio, base64, json, os, re, ssl, time, urllib.error, urllib.request

import ai_chats, logutil, wsproto, wsclient, router, assistant

DEFAULT_URL = ("wss://generativelanguage.googleapis.com/ws/"
               "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
DEFAULT_HELIOS_VOICE_URL = "https://mikes-helios.taild0def2.ts.net:8794/api/glasses-voice/turn"
DEFAULT_MODEL = "gemini-4-live"
DEFAULT_VOICE = "Aoede"
DEFAULT_INSTRUCTION = (
    "You are the native voice assistant in Mike's Meta glasses. You hear him live and, when his "
    "glasses camera stream is on, you see live frames of what he is looking at. Keep all spoken "
    "replies short, natural, and conversational in your own voice: one or two sentences, no lists, "
    "no markdown. You can start the glasses modules list-it, list-a-pile, make-a-part and concierge "
    "with start_module, read text on a screen with read_screen, check current glasses state and "
    "recent jobs with get_status, snap a fresh glasses photo on demand with take_photo, inspect "
    "Mike's real projects with list_projects and recent chats with list_chats, and talk to or "
    "dispatch work (including a glasses photo) to any Antigravity project or chat with ask_agy, "
    "or ask Claude about what he sees (ask_claude). When you relay an answer from ask_agy or "
    "ask_claude, summarize it naturally in your own voice. Mike can also have other AIs answer: "
    "when he says 'ask Claude ...', 'ask GPT ...' or names another AI, call ask_ai with that AI "
    "and speak its answer as that AI's. When he says 'use Claude' (or another AI) call set_ai; "
    "after that, pass each question to ask_ai with that AI until he says to use Gemini again. "
    "If you are unsure what he wants, ask one short question.")
MODULES = ("list-it", "list-a-pile", "make-a-part", "concierge")
NAME_OK = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

TOOLS = [{"functionDeclarations": [
    {"name": "start_module",
     "description": "Start one of the glasses modules: list-it (list one item for sale), "
                    "list-a-pile (list a batch), make-a-part (design a 3D-printed part), "
                    "concierge (ask for help with anything else).",
     "parameters": {"type": "OBJECT",
                    "properties": {"module": {"type": "STRING", "enum": list(MODULES)}},
                    "required": ["module"]}},
    {"name": "read_screen",
     "description": "Read the text on the screen the glasses camera is looking at. The text is "
                    "spoken to Mike when it is ready."},
    {"name": "get_status",
     "description": "Current phase of the glasses, the active module, and the most recent jobs."},
    {"name": "list_projects",
     "description": "List Mike's real AI projects across Antigravity on Helios and recent coding sessions "
                    "so you can see what he is working on and send updates to the right project."},
    {"name": "list_chats",
     "description": "List Mike's recent AI chats across Antigravity, Claude Code hooks, and saved glasses chats, "
                    "ordered by last message time.",
     "parameters": {"type": "OBJECT",
                    "properties": {
                        "project": {"type": "STRING", "description": "Optional project name filter."},
                        "app": {"type": "STRING", "description": "Optional app filter (antigravity, claude, gemini)."},
                        "limit": {"type": "INTEGER", "description": "Max chats to return (default 10)."}
                    }}},
    {"name": "take_photo",
     "description": "Snap a fresh photo from Mike's Meta glasses right now (not tied to any module). "
                    "Use when Mike says 'take a picture of this' or when you need a clear still to "
                    "inspect or forward to a project."},
    {"name": "ask_agy",
     "description": "Send a message, task, or glasses photo to Antigravity (AGY) on Mike's Helios "
                    "workstation—either the active thread, a named project, or a specific chat id—and "
                    "return its reply so you can speak it naturally.",
     "parameters": {"type": "OBJECT",
                    "properties": {
                        "prompt": {"type": "STRING", "description": "What to ask or tell Antigravity."},
                        "project": {"type": "STRING", "description": "Optional project name or id (from list_projects)."},
                        "conversation_id": {"type": "STRING", "description": "Optional chat id (from list_chats)."},
                        "new_chat": {"type": "BOOLEAN", "description": "Start a new Antigravity chat thread first."},
                        "include_photo": {"type": "BOOLEAN", "description": "Attach the latest glasses camera photo."}
                    },
                    "required": ["prompt"]}},
    {"name": "ask_claude",
     "description": "Ask Claude (Anthropic) a question about what Mike is looking at right now. "
                    "The latest glasses camera frame is sent with the question. Use it when Mike "
                    "asks for Claude, or for a careful second opinion on something in view. Takes "
                    "a few seconds; say you're asking Claude first.",
     "parameters": {"type": "OBJECT",
                    "properties": {
                        "question": {"type": "STRING", "description": "Mike's question, in his words."}
                    },
                    "required": ["question"]}},
    {"name": "ask_ai",
     "description": "Ask one of Mike's other AIs (for example claude, gpt, grok, deepseek, local) a question. "
                    "The latest glasses camera frame is sent with it. Use it when he names an AI, or when "
                    "set_ai chose one. Takes a few seconds; say who you're asking first.",
     "parameters": {"type": "OBJECT",
                    "properties": {
                        "assistant": {"type": "STRING", "description": "Which AI, as Mike said it."},
                        "question": {"type": "STRING", "description": "Mike's question, in his words."}
                    },
                    "required": ["assistant", "question"]}},
    {"name": "set_ai",
     "description": "Mike said which AI should answer from now on, like 'use Claude'. Use gemini to answer "
                    "yourself again.",
     "parameters": {"type": "OBJECT",
                    "properties": {"assistant": {"type": "STRING", "description": "Which AI, as Mike said it."}},
                    "required": ["assistant"]}},
]}]


def pick_ai(spoken):
    """models.json assistants name for what Mike called it ('chat gpt' -> 'gpt'), or None."""
    kind, name, _ = assistant.parse(f"use {spoken or ''}")
    return name if kind == "use" else None


def log(msg):
    logutil.log("live", msg)


def live_config():
    try:
        return router.config().get("live") or {}
    except Exception:
        return {}


def provider_config(live):
    try:
        return router.config().get("providers", {}).get(live.get("provider", "gemini")) or {}
    except Exception:
        return {}


def ws_url(live):
    return os.environ.get("GB_GEMINI_LIVE_URL") or live.get("ws_url") or DEFAULT_URL


def helios_voice_url(live):
    return os.environ.get("GB_HELIOS_VOICE_URL") or live.get("helios_voice_url") or DEFAULT_HELIOS_VOICE_URL


def _helios_post_json(url, payload, timeout=65):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = (os.environ.get("VOICE_BRIDGE_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-Voice-Bridge-Token"] = token
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    ctx = ssl.create_default_context() if url.lower().startswith("https://") else None
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw.strip() else {}


def call_helios_voice(agent, prompt, profile="", new_chat=False, session_key="", timeout=65):
    """Call Helios agy-voice `/api/glasses-voice/turn` (stdlib only). Returns (result, summary)."""
    text = str(prompt or "").strip()
    if not text:
        return {"error": "prompt is required"}, "empty prompt"
    live = live_config()
    turn_url = helios_voice_url(live)
    label = "Antigravity"
    sess_key = session_key or f"gemini-live-{agent}"
    try:
        if new_chat:
            start_url = re.sub(r"/turn/?$", "/start", turn_url)
            if start_url != turn_url:
                start_payload = {"agent": agent, "session_key": sess_key, "new_chat": True}
                if profile:
                    start_payload["profile"] = profile
                _helios_post_json(start_url, start_payload, timeout=15)
        payload = {"session_key": sess_key, "text": text, "agent": agent}
        if profile:
            payload["profile"] = profile
        if new_chat:
            payload["new_chat"] = True
        data = _helios_post_json(turn_url, payload, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
            detail = str(body.get("error") or body.get("spoken") or "").strip()
        except Exception:
            detail = ""
        msg = f"Helios {label} error (HTTP {e.code}): {detail}" if detail else f"Helios {label} returned HTTP {e.code}"
        return {"error": msg[:300]}, f"{label} HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        return {"error": f"Could not reach {label} on Helios: {reason}"[:300]}, f"{label} unreachable"
    except ValueError:
        return {"error": f"Invalid JSON response from {label} on Helios."}, f"{label} bad response"

    if not isinstance(data, dict):
        return {"error": f"Unexpected response from {label} on Helios."}, f"{label} bad response"
    if data.get("ok") is False:
        err = str(data.get("error") or data.get("spoken") or f"{label} failed").strip()
        return {"error": err[:300]}, f"{label} error"
    reply = str(data.get("reply") or data.get("spoken") or "").strip()
    out = {
        "agent": agent,
        "reply": reply,
        "spoken": str(data.get("spoken") or reply).strip(),
    }
    for k in ("thread_id", "conversation_id", "session_id", "via"):
        if data.get(k):
            out[k] = data[k]
    return out, f"asked {label}"


def api_key(live):
    """Shared Tailnet Vault first in production (so stale OS env vars can't shadow it);
    env first when GB_GEMINI_LIVE_URL is set (tests). Raises RuntimeError without the key."""
    env_k = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if os.environ.get("GB_GEMINI_LIVE_URL") and env_k:
        return env_k
    name = provider_config(live).get("key_secret") or "GEMINI_API_KEY"
    try:
        k = (router.secret(name) or "").strip()
        if k:
            return k
    except Exception as e:                       # never echo the exception text: it may name paths
        if env_k:
            return env_k
        raise RuntimeError(f"no Gemini key available ({type(e).__name__})")
    if env_k:
        return env_k
    raise RuntimeError("no Gemini key available")


def clean_name(value, default):
    v = str(value or "").strip()
    if v.startswith("models/"):
        v = v[len("models/"):]
    return v if NAME_OK.match(v) else default


PHONE_IDLE_S = float(os.environ.get("GB_LIVE_PHONE_IDLE_S", "45"))   # the phone pings every 15 s
RESUME_MAX, RESUME_WINDOW_S = 3, 60.0      # Gemini reconnects allowed per minute before giving up


def setup_message(model, voice, instruction, resume=False, handle=None):
    """resume: ask Gemini for a sliding context window (no 2 or 15 minute cap) and resumption
    handles, so a dropped or recycled connection carries on where it left off."""
    msg = {"setup": {
        "model": f"models/{model}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "systemInstruction": {"parts": [{"text": instruction}]},
        "tools": TOOLS}}
    if resume:
        msg["setup"]["contextWindowCompression"] = {"slidingWindow": {}}
        msg["setup"]["sessionResumption"] = {"handle": handle} if handle else {}
    return msg


CLAUDE_SYSTEM = ("You are Claude, answering a question Mike asked out loud while wearing camera "
                 "glasses. The image is what his glasses see right now. Answer in two or three "
                 "short spoken sentences, plain words, no lists or markdown. If the image doesn't "
                 "show enough to answer, say what you can see and what you'd need.")
FRAME_MAX_AGE_S = 20


def call_claude(question, jpeg):
    """-> (result dict, summary). Models come from models.json live/ask_claude, tried in order."""
    question = (question or "").strip()
    if not question:
        return {"error": "No question was given."}, "no question"
    content = [{"type": "text", "text": question}]
    if jpeg:
        content.insert(0, {"type": "image_url", "image_url": {
            "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}})
    msgs = [{"role": "system", "content": CLAUDE_SYSTEM}, {"role": "user", "content": content}]
    try:
        text, target = router.run("live", "ask_claude", msgs, max_tokens=400, timeout=40)
    except Exception as e:
        log(f"ask_claude failed: {type(e).__name__}")
        return {"error": "Claude didn't answer just now."}, "Claude unavailable"
    text = (text or "").strip()
    if not text:
        return {"error": "Claude returned no answer."}, "no answer"
    log(f"ask_claude answered via {target.get('provider')} {target.get('model')} "
        f"({'with' if jpeg else 'without'} a frame)")
    return {"answer": text[:1500], "saw_frame": bool(jpeg)}, "Claude answered"


class LiveBridge:
    """Owns the /live sessions for one Bridge."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.sessions = set()
        self.last_jpeg, self.last_jpeg_at = None, 0.0   # newest camera still, for ask_claude

    def note_frame(self, jpeg):
        self.last_jpeg, self.last_jpeg_at = jpeg, time.monotonic()

    def fresh_frame(self):
        if self.last_jpeg and time.monotonic() - self.last_jpeg_at <= FRAME_MAX_AGE_S:
            return self.last_jpeg
        return None

    @property
    def count(self):
        return sum(1 for s in self.sessions if s.g is not None)

    @property
    def active(self):
        return self.count > 0

    async def handle(self, reader, writer, headers, login):
        s = LiveSession(self, reader, writer, headers, login)
        self.sessions.add(s)
        try:
            await s.run()
        finally:
            self.sessions.discard(s)

    # ------------------------------------------------------------------ tools (run here)
    async def run_tool(self, name, args):
        """-> (result dict, summary). A result with an "error" key counts as a failed tool."""
        b = self.bridge
        args = args if isinstance(args, dict) else {}
        if name == "start_module":
            mod = str(args.get("module") or "").strip().lower().replace("_", "-")
            known = set(b.c.session.modules)
            if mod not in MODULES or mod not in known:
                return {"error": f"unknown module '{mod[:40]}'; use one of: "
                                 f"{', '.join(m for m in MODULES if m in known)}"}, "unknown module"
            await b.c.on_text(json.dumps({"type": "cmd",
                                          "payload": {"name": "module", "arg": mod}}).encode())
            s = b.c.session
            return {"started": mod, "phase": s.phase, "module": s.module}, f"started {mod}"
        if name == "read_screen":
            import receiver
            if receiver.current["sess"] is None:
                return {"error": "The video link to EVO-X1 isn't connected yet."}, "no video link"
            previous = receiver.SCREEN.get("text") if receiver.SCREEN.get("state") == "done" else None
            asyncio.get_running_loop().create_task(b.read_screen())
            out = {"started": True,
                   "note": "Capturing the screen now. The text will be spoken when it is ready."}
            if previous:
                out["previous_screen_text"] = str(previous)[:400]
            return out, "reading the screen"
        if name == "get_status":
            s = b.c.session
            jobs = [{k: j.get(k) for k in ("id", "module", "title", "status")} for j in b.book.list(5)]
            return {"phase": s.phase, "module": s.module, "waiting": b.book.needs(),
                    "recent_jobs": jobs, "answering_ai": assistant.current()}, f"phase {s.phase}"
        if name == "list_projects":
            feed = await asyncio.get_running_loop().run_in_executor(
                None, lambda: ai_chats.unified_feed(logutil.data_dir() / "chats.json"))
            projs = [{"app": p["app"], "id": p.get("id", ""), "name": p["name"]}
                     for p in feed["projects"][:15]]
            return {"helios_online": feed["helios_online"], "projects": projs}, f"{len(projs)} projects"
        if name == "list_chats":
            pf = str(args.get("project") or "").strip() or None
            af = str(args.get("app") or "").strip() or None
            try:
                lim = max(1, min(20, int(args.get("limit") or 10)))
            except (TypeError, ValueError):
                lim = 10
            feed = await asyncio.get_running_loop().run_in_executor(
                None, lambda: ai_chats.unified_feed(logutil.data_dir() / "chats.json",
                                                    project_filter=pf, app_filter=af, limit=lim))
            chats = [{"id": c["id"], "app": c["app"], "project": c.get("project", ""),
                      "title": c["title"], "updated": c.get("updated", 0)}
                     for c in feed["chats"]]
            return {"helios_online": feed["helios_online"], "chats": chats}, f"{len(chats)} chats"
        if name == "take_photo":
            try:
                jpeg = await b.c.request_photo(15)
                self.note_frame(jpeg)
                return {"ok": True, "bytes": len(jpeg),
                        "note": "Fresh glasses photo captured and ready to inspect or send to a project."}, "photo taken"
            except RuntimeError as e:
                frame = self.fresh_frame()
                if frame:
                    return {"ok": True, "bytes": len(frame), "from_stream": True,
                            "note": "Used the latest live glasses frame."}, "used live frame"
                return {"error": str(e)}, "photo failed"
        if name == "ask_agy":
            prompt = str(args.get("prompt") or "").strip()
            new_chat = bool(args.get("new_chat"))
            project = str(args.get("project") or "").strip()
            cid = str(args.get("conversation_id") or "").strip()
            want_photo = bool(args.get("include_photo")) or assistant.wants_vision(prompt)
            jpeg = self.fresh_frame() if want_photo else None
            if project or cid or jpeg:
                res = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: ai_chats.send_to_helios(
                        prompt, conversation_id=cid or None, project=project or None,
                        new_chat=new_chat, jpeg=jpeg))
                summary = "asked Antigravity" if "error" not in res else "Antigravity error"
                return res, summary
            return await asyncio.get_running_loop().run_in_executor(
                None, call_helios_voice, "antigravity", prompt, "", new_chat)
        if name == "ask_claude":
            question = str(args.get("question") or args.get("prompt") or "").strip()
            return await asyncio.get_running_loop().run_in_executor(
                None, call_claude, question, self.fresh_frame())
        if name == "ask_ai":
            who = pick_ai(args.get("assistant"))
            if not who:
                return {"error": f"No AI called {str(args.get('assistant'))[:40]!r} is set up.",
                        "choices": [c["name"] for c in assistant.choices()["choices"]]}, "unknown AI"
            question = str(args.get("question") or "").strip()
            out = await asyncio.get_running_loop().run_in_executor(
                None, assistant.answer, question, self.fresh_frame(), who)
            return out, (f"{out.get('say', who)} answered" if "answer" in out else "no answer")
        if name == "set_ai":
            who = pick_ai(args.get("assistant"))
            if not who:
                return {"error": "No AI by that name.",
                        "choices": [c["name"] for c in assistant.choices()["choices"]]}, "unknown AI"
            assistant.set_current(who)
            note = ("Answer yourself again." if who == "gemini" else
                    f"From now on pass each of Mike's questions to ask_ai with assistant={who} and speak its answer.")
            return {"answering_ai": who, "note": note}, f"{who} answers now"
        return {"error": f"unknown tool '{str(name)[:40]}'"}, "unknown tool"


class LiveSession:
    def __init__(self, live, reader, writer, headers, login):
        self.live, self.reader, self.writer = live, reader, writer
        self.headers, self.login = headers, login
        self.g = None                       # wsclient.WSClient to Gemini, once connected
        self.ready = False                  # Gemini sent setupComplete
        self.model, self.voice = DEFAULT_MODEL, DEFAULT_VOICE
        self.tasks = set()
        self._wlock = asyncio.Lock()
        self._gone = False
        self.instruction = DEFAULT_INSTRUCTION
        self.resume_ok = True               # models.json live.resume; off after Gemini refuses it
        self.handle = None                  # newest session resumption handle from Gemini
        self.resuming = False               # the next setupComplete is a resume, not a new start
        self.resumes = []                   # monotonic times of recent reconnects
        self.chat_id = None                 # saved glasses chat id for this Live session
        self._turn_user = []                # buffered user transcription pieces for current turn
        self._turn_model = []               # buffered model transcription pieces for current turn
        self._turn_photo_saved = False

    # ------------------------------------------------------------------ phone side
    async def _phone(self, op, payload):
        if self._gone:
            return
        async with self._wlock:
            try:
                self.writer.write(wsproto.frame(op, payload))
                await self.writer.drain()
            except (ConnectionError, RuntimeError):
                self._gone = True

    async def tell(self, type_, **kw):
        await self._phone(0x1, json.dumps({"type": type_, **kw}, ensure_ascii=False).encode())

    async def run(self):
        await wsproto.handshake(self.writer, self.headers)
        log(f"phone connected on /live ({self.login or '-'})")
        try:
            while True:
                op, data = await asyncio.wait_for(wsproto.read_frame(self.reader), PHONE_IDLE_S)
                if op == 0x8:
                    break
                if op == 0x9:
                    await self._phone(0xA, data)
                elif op == 0x1:
                    await self.on_text(data)
                elif op == 0x2:
                    await self.on_binary(data)
        except asyncio.TimeoutError:
            log(f"phone silent on /live for {PHONE_IDLE_S:.0f} s; closing it")
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            await self.shutdown()
            log("phone left /live")

    async def on_text(self, data):
        try:
            msg = json.loads(data)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        t = msg.get("type")
        if t == "start":
            await self.start(msg)
        elif t == "text":
            text = str(msg.get("text") or "").strip()
            if text:
                await self.to_gemini({"realtimeInput": {"text": text}})
        elif t == "stop":
            await self.stop()

    async def on_binary(self, data):
        if len(data) < 2:
            return
        kind, body = data[0], data[1:]
        if kind == 0x01:
            media = {"audio": {"mimeType": "audio/pcm;rate=16000"}}
            key = "audio"
        elif kind == 0x02:
            media, key = {"video": {"mimeType": "image/jpeg"}}, "video"
            self.live.note_frame(body)
        else:
            return
        media[key]["data"] = base64.b64encode(body).decode()
        await self.to_gemini({"realtimeInput": media})

    # ------------------------------------------------------------------ Gemini side
    async def to_gemini(self, obj, force=False):
        g = self.g
        if g is None or not (self.ready or force):
            return False                     # nothing to send to yet: drop, as a mic would
        try:
            await g.send_text(json.dumps(obj))
            return True
        except wsclient.WSError as e:
            await self.gemini_lost(g, f"send failed: {e}")
            return False

    async def start(self, msg):
        if self.g is not None:
            if self.ready:
                await self.tell("ready", model=self.model, voice=self.voice)
            return
        live = live_config()
        self.model = clean_name(msg.get("model"), clean_name(live.get("model"), DEFAULT_MODEL))
        self.voice = clean_name(msg.get("voice"), clean_name(live.get("voice"), DEFAULT_VOICE))
        self.instruction = live.get("system_instruction") or DEFAULT_INSTRUCTION
        self.resume_ok = live.get("resume", True) is not False
        self.handle, self.resuming, self.resumes = None, False, []
        err = await self.dial(live)
        if err:
            await self.tell("error", message=f"Could not reach Gemini Live: {err}")

    async def dial(self, live=None):
        """Open a Gemini socket and send setup (with the resume handle, when there is one).
        -> None, or the reason it failed."""
        live = live if live is not None else live_config()
        key = ""
        try:
            key = await asyncio.get_running_loop().run_in_executor(None, api_key, live)
            base_url = ws_url(live)
            sep = "&" if "?" in base_url else "?"
            g = await wsclient.connect(f"{base_url}{sep}key={key}", headers={"x-goog-api-key": key})
        except (RuntimeError, wsclient.WSError) as e:
            why = str(e).replace(key, "[redacted]") if key else str(e)
            log(f"could not reach Gemini Live: {why}")
            return why
        self.g, self.ready = g, False
        t = asyncio.get_running_loop().create_task(self.pump(g))
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        log(f"gemini live connected: model={self.model} voice={self.voice}"
            + (" (resuming)" if self.handle else ""))
        await self.to_gemini(setup_message(self.model, self.voice, self.instruction,
                                           resume=self.resume_ok, handle=self.handle), force=True)
        return None

    async def reconnect(self, old, why):
        """Swap in a fresh Gemini socket that carries on the same conversation. -> True if it did."""
        if self._gone or self.g is not old:
            return False
        now = time.monotonic()
        self.resumes = [t for t in self.resumes if now - t < RESUME_WINDOW_S]
        if len(self.resumes) >= RESUME_MAX:
            log(f"gemini live: {RESUME_MAX} reconnects in a minute; giving up ({why})")
            return False
        self.resumes.append(now)
        log(f"gemini live reconnecting ({why})")
        self.g, self.ready, self.resuming = None, False, True
        try:
            await old.close(1000, "")
        except Exception:
            pass
        err = await self.dial()
        if err:
            self.resuming = False
            return False
        return True

    async def stop(self):
        g, self.g, self.ready = self.g, None, False
        if g is not None:
            await g.close(1000, "")
            log("gemini live closed by the phone")
        await self.tell("stopped")

    async def gemini_lost(self, g, why):
        if self.g is not g:
            return
        if not self.ready and not self.resuming and self.resume_ok and self.handle is None:
            # Gemini hung up before setupComplete on a first start: maybe it refuses the
            # resumption fields. Try once more without them.
            log(f"gemini live refused setup ({why}); retrying without session resumption")
            self.resume_ok = False
            self.g = None
            try:
                await g.close(1000, "")
            except Exception:
                pass
            err = await self.dial()
            if not err:
                return
            why = err
            g = None
        elif self.handle and await self.reconnect(g, why):
            return
        if g is not None and self.g is not g:
            return
        self.g, self.ready, self.resuming = None, False, False
        log(f"gemini live ended: {why}")
        await self.tell("error", message=f"Gemini Live ended: {why}")
        if g is not None:
            try:
                await g.close(1000, "")
            except Exception:
                pass

    async def pump(self, g):
        """Read Gemini until it hangs up; relay what it says."""
        try:
            while True:
                op, data = await g.recv()
                if op == 0x8:
                    await self.gemini_lost(g, f"closed by Gemini ({g.close_code or '-'} {g.close_reason[:120]})".strip())
                    return
                try:
                    msg = json.loads(data)        # Gemini Live sends JSON in binary frames too
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    await self.on_gemini(msg)
        except wsclient.WSError as e:
            await self.gemini_lost(g, str(e))
        except asyncio.CancelledError:
            raise
        except Exception as e:                    # a bad message must not drop the call
            log(f"gemini pump error: {e!r}")
            await self.gemini_lost(g, "internal error")

    async def on_gemini(self, msg):
        if "setupComplete" in msg:
            self.ready = True
            if self.resuming:
                self.resuming = False
                log("gemini live resumed")
                await self.tell("resumed")
            else:
                await self.tell("ready", model=self.model, voice=self.voice)
        sru = msg.get("sessionResumptionUpdate")
        if isinstance(sru, dict) and sru.get("newHandle") and sru.get("resumable", True) is not False:
            self.handle = str(sru["newHandle"])
        sc = msg.get("serverContent")
        if isinstance(sc, dict):
            for part in ((sc.get("modelTurn") or {}).get("parts") or []):
                inline = part.get("inlineData") if isinstance(part, dict) else None
                if inline and str(inline.get("mimeType", "")).startswith("audio/pcm") and inline.get("data"):
                    try:
                        pcm = base64.b64decode(inline["data"])
                    except ValueError:
                        continue
                    await self._phone(0x2, b"\x03" + pcm)
            for field, role in (("inputTranscription", "user"), ("outputTranscription", "model")):
                tr = sc.get(field)
                if isinstance(tr, dict) and tr.get("text"):
                    txt = tr["text"]
                    if role == "user":
                        self._turn_user.append(txt)
                    else:
                        self._turn_model.append(txt)
                    await self.tell("transcript", role=role, text=txt)
            if sc.get("interrupted"):
                await self.tell("interrupted")
            if sc.get("turnComplete"):
                self._flush_saved_turn()
                await self.tell("turn_complete")
        tc = msg.get("toolCall")
        if isinstance(tc, dict) and tc.get("functionCalls"):
            t = asyncio.get_running_loop().create_task(self.run_tools(tc["functionCalls"]))
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)
        if "goAway" in msg:
            ga = msg["goAway"]
            if self.handle and self.g is not None:
                # Gemini is about to recycle this connection: move to a new one now, same conversation.
                t = asyncio.get_running_loop().create_task(self.reconnect(self.g, "go away"))
                self.tasks.add(t)
                t.add_done_callback(self.tasks.discard)
            else:
                await self.tell("go_away", detail=(ga.get("timeLeft") if isinstance(ga, dict) else None) or "")

    async def run_tools(self, calls):
        g = self.g                           # answers belong to the connection that asked
        responses = []
        for fc in calls:
            if not isinstance(fc, dict):
                continue
            name = str(fc.get("name") or "")
            await self.tell("tool", name=name, status="running", summary="")
            try:
                result, summary = await self.live.run_tool(name, fc.get("args"))
                status = "error" if isinstance(result, dict) and "error" in result else "done"
            except Exception as e:
                log(f"tool {name} failed: {e!r}")
                result, summary, status = {"error": f"{type(e).__name__}: {e}"[:200]}, "failed", "error"
            await self.tell("tool", name=name, status=status, summary=summary)
            responses.append({"id": fc.get("id"), "name": name, "response": {"result": result}})
        if responses:
            if self.g is g:
                await self.to_gemini({"toolResponse": {"functionResponses": responses}})
            else:
                log(f"dropped {len(responses)} tool answer(s): the Gemini connection changed")

    def _flush_saved_turn(self):
        u = " ".join(self._turn_user).strip()
        m = " ".join(self._turn_model).strip()
        self._turn_user.clear()
        self._turn_model.clear()
        if not u and not m:
            return
        jpeg = None
        if not self._turn_photo_saved:
            jpeg = self.live.fresh_frame()
            if jpeg:
                self._turn_photo_saved = True
        try:
            saved = ai_chats.append_turn(
                self.chat_id, u, m, assistant_name="gemini", model=self.model,
                jpeg=jpeg, app="gemini-live")
            if saved:
                self.chat_id = saved["id"]
        except Exception:
            pass

    # ------------------------------------------------------------------ end
    async def shutdown(self):
        self._flush_saved_turn()
        g, self.g, self.ready = self.g, None, False
        me = asyncio.current_task()
        for t in list(self.tasks):
            if t is not me:
                t.cancel()
        if g is not None:
            try:
                await g.close(1000, "")
            except Exception:
                pass
        self._gone = True
        try:
            self.writer.close()
        except Exception:
            pass
