"""The glasses conversation, as a plain state machine (no sockets, no threads).

    idle -> choose -> capture -> describe -> sending -> working -> readback -> confirm_go -> idle
                         (any phase: cancel / repeat / status / help)

Inputs  : on_input(kind, press), on_speech(text, final, seq), on_cmd(name, arg), on_photo(jpeg), tick(now),
          on_job_result(kind, ok, reply)
Outputs : self.out    messages for the phone  (say, chime, listen, capture, stream, state, notify)
          self.calls  work for the conductor  (("submit", module, payload) or ("decision", module, payload))

The conductor owns I/O: it sends self.out, runs self.calls off the event loop and feeds results back.
Nothing here posts, pays or messages anyone: a "go" is only passed on after a spoken yes.
"""
import re
import time
import uuid
import intents

LISTEN_OFF, LISTEN_CMD, LISTEN_DICTATE = "off", "command", "dictation"


class Settings:
    choose_timeout = 20.0        # wake with no module picked -> sleep
    capture_nudge = 45.0         # no photo for this long -> one reminder
    capture_pause = 180.0        # then park the job (photos kept)
    describe_silence = 4.0       # quiet after talking -> description is finished
    describe_nudge = 20.0        # nothing said at all -> reminder
    send_grace = 3.0             # "Sending." window where "wait" or "cancel" still work
    heartbeat_first = 15.0
    heartbeat_every = 30.0
    readback_park = 90.0         # no answer -> keep the draft, notify the iPhone
    confirm_timeout = 15.0
    converse_endpoint_ms = 1800  # pause that ends one spoken turn in live 2-way voice
    converse_idle = 900.0        # 15 min silence closes a live voice session
    converse_poll = 2.0          # poll Helios middle layer for async thread updates


class Session:
    def __init__(self, modules: dict, settings: Settings = None, clock=time.monotonic):
        self.modules = modules
        self.s = settings or Settings()
        self.clock = clock
        self.out, self.calls = [], []
        self.capabilities = {}
        self.help_given = set()
        self.recent_said = []       # (time, text) of the last lines spoken, for the echo filter
        self._reset()
        self.parked = None          # an open job he can come back to: dict(module, job_id, readback)
        self.on_external = None     # bridge hook: fn(name) for actions that live outside the flow

    # ------------------------------------------------------------------ helpers
    def _reset(self):
        self.phase, self.module = "idle", None
        self.photos, self.text_parts, self.partial = [], [], ""
        self.job_id, self.readback, self.last_said = None, None, ""
        self.deadline, self.deadline_kind = None, None
        self.last_speech_at, self.work_started, self.beats = None, None, 0
        self.consumed_seq = None
        self.pending_edit = None
        self.retake = False         # capturing replacement photos for an open job
        self.empty_describes = 0    # "done" with nothing heard, in a row
        self.submit_id = None       # one id per item, so a retry after a dropped link never makes a second job
        self.voice_session_key = None
        self.voice_agent = None
        self.voice_thread_title = None
        self.voice_busy = False
        self.voice_last_activity = None
        self.voice_next_poll = None

    def mod(self):
        return self.modules.get(self.module or "", {})

    READ_SCREEN = ("read the screen", "read screen", "read this screen", "read this",
                   "read that", "read it", "what does it say", "what does that say", "read the text")

    def _extra_names(self):
        return ["read the screen"] if self.on_external else []

    def _choices(self):
        names = [m.get("say", k) for k, m in self.modules.items() if m.get("enabled", True)]
        return " or ".join(names + self._extra_names())

    def _wants_read_screen(self, text):
        if not self.on_external:
            return False
        drop = {"please", "can", "could", "you", "hey", "okay", "ok", "now"}
        t = " ".join(w for w in intents.norm(text).split() if w not in drop)
        return t in self.READ_SCREEN

    def _read_screen(self):
        self._reset()
        self.emit("listen", mode="off")
        self.state()
        self.on_external("read-screen")

    def emit(self, type_, **payload):
        self.out.append({"type": type_, "payload": payload})

    def say(self, text, interrupt=True, remember=True):
        if remember:
            self.last_said = text
        self.recent_said.append((self.clock(), text))
        del self.recent_said[:-3]
        self.emit("say", text=text, interrupt=interrupt)

    ECHO_WINDOW = 12.0          # seconds a spoken line can come back through the mic
    ECHO_SHARE = 0.6            # this share of the heard words were in what we just said -> our own voice

    @staticmethod
    def _words(text):
        return re.findall(r"[a-z0-9']+", (text or "").lower())

    def is_echo(self, text):
        """True when what came in is our own speech heard back through the glasses mic."""
        heard = self._words(text)
        if len(heard) < 5:
            return False            # commands are short ("read the screen", "cancel") and often repeat the menu
        now = self.clock()
        said = set()
        for t, line in self.recent_said:
            if now - t <= self.ECHO_WINDOW:
                said.update(self._words(line))
        if not said:
            return False
        return sum(w in said for w in heard) / len(heard) >= self.ECHO_SHARE

    def chime(self, name):
        self.emit("chime", name=name)

    def listen(self, mode, **kw):
        self.emit("listen", mode=mode, **kw)

    def timer(self, seconds, kind):
        self.deadline, self.deadline_kind = self.clock() + seconds, kind

    def state(self, hint=""):
        rb = self.readback or {}
        m = self.mod()
        self.emit("state", phase=self.phase, module=self.module, module_title=m.get("title"),
                  photos=len(self.photos), min_photos=m.get("photos", {}).get("min", 0),
                  max_photos=m.get("photos", {}).get("max", 0),
                  transcript=" ".join(self.text_parts + ([self.partial] if self.partial else [])).strip(),
                  job_id=self.job_id, question=rb.get("question"), options=rb.get("options") or [],
                  status=rb.get("status"), speech=rb.get("speech"), hint=hint,
                  parked=bool(self.parked))

    def flush(self):
        out, calls = self.out, self.calls
        self.out, self.calls = [], []
        return out, calls

    # ------------------------------------------------------------------ entry points
    def on_hello(self, capabilities: dict):
        self.capabilities = capabilities or {}
        self.state()
        p = self.parked
        if self.phase == "idle" and p and p.get("by_link") and self.clock() - p.get("at", 0) < self.LINK_RESUME:
            # The link dropped mid-job and came back: carry on where he was.
            return self._resume_parked()
        if self.phase == "readback" and self.readback:
            # The phone dropped while the module worked: give the result now.
            self.chime("attention")
            self._speak_readback()
            self.listen(LISTEN_CMD)

    LINK_RESUME = 900.0         # a job parked by a dropped link comes back by itself within this long

    def on_link_lost(self):
        """The phone dropped (app backgrounded, phone locked, Wi-Fi or Tailscale gone).
        Keep what he has and stop talking into the void."""
        ph = self.phase
        if ph in ("capture", "describe"):
            self._park("", by_link=True)
        elif ph == "choose":
            self._sleep()
        elif ph == "converse":
            self._end_converse("")
        elif ph == "confirm_go":
            self.phase = "readback"     # a yes must come live, after he hears the question again
            self.deadline = self.deadline_kind = None
            self.state()
        elif ph == "readback":
            self.deadline = self.deadline_kind = None   # on_hello reads it again; nothing to time out meanwhile
            self.emit("notify", title=self.mod().get("title", "Glasses"),
                      body=("Waiting for you: " + ((self.readback or {}).get("speech") or ""))[:200],
                      only_if_background=True)
            self.state()

    def _signing_warning(self, wall=None):
        """Once a day, when the app's 7-day signing has under 36 hours left, say so
        after the wake prompt, so the app doesn't just stop opening one morning."""
        end = self.capabilities.get("signing_expires")
        if not isinstance(end, (int, float)):
            return
        now = wall if wall is not None else time.time()
        left = end - now
        day = int(now // 86400)
        if left > 36 * 3600 or getattr(self, "_signing_warned", None) == day:
            return
        self._signing_warned = day
        if left <= 0:
            return
        when = "today" if left < 12 * 3600 else "tomorrow"
        self.say(f"Heads up: Glasses Bridge stops opening {when}. "
                 "Plug the iPhone into Helios and import it again in iloader.")

    def on_input(self, kind: str, press: str = "", direction: str = ""):
        """Glasses buttons and touchpad (DAT Inputs), mapped onto the same verbs as speech."""
        verb = None
        if kind == "capture":
            if press == "doublePress":
                verb = "wake" if self.phase == "idle" else ("hangup" if self.phase == "converse" else "done")
            elif press == "hold":
                verb = "hangup" if self.phase == "converse" else "done"
            elif press == "shortPress":
                # A press never confirms: "go" needs a spoken yes, so in confirm_go it repeats the question.
                verb = {"capture": "photo", "describe": "done", "readback": "repeat",
                        "confirm_go": "repeat", "choose": "default_module", "idle": "wake",
                        "failed": "retry", "working": "status", "converse": "repeat"}.get(self.phase)
        elif kind == "select":
            verb = {"idle": "wake", "choose": "default_module", "capture": "done", "describe": "done",
                    "readback": "repeat", "confirm_go": "repeat", "working": "status",
                    "failed": "retry"}.get(self.phase, "done")
        elif kind == "back":
            verb = "no" if self.phase == "confirm_go" else ("hangup" if self.phase == "converse" else "cancel")
        elif kind == "nav":
            verb = "repeat" if self.phase in ("readback", "confirm_go", "converse") else ("undo" if self.phase == "capture" else None)
        elif kind == "button":
            verb = "wake" if self.phase == "idle" else "status"
        if verb:
            self._verb(verb, source="input")

    def on_cmd(self, name: str, arg=None):
        """On-screen buttons, Siri/Action Button shortcuts and 'Hey Meta, start Glasses Bridge'."""
        if name == "module" and arg in self.modules:
            self._start_module(arg)
        else:
            self._verb(name, source="cmd")

    def on_speech(self, text: str, final: bool, seq=None):
        text = (text or "").strip()
        if not text:
            return
        if seq is not None and seq == self.consumed_seq:
            return                       # already acted on this utterance's partial
        if self.phase == "converse":
            self._converse_speech(text, final)
            return
        if self.phase == "describe":
            self._describe_speech(text, final)
            return
        if not final:
            # Act early only on one-word verbs where waiting would feel slow.
            if self.phase == "capture" and intents.command(text, {"photo", "done"}):
                self.consumed_seq = seq
                self._verb(intents.command(text), source="voice")
            return
        self._final_speech(text)

    def on_photo(self, jpeg: bytes):
        if self.phase not in ("capture", "choose"):
            return False                  # a photo outside a job belongs to the receiver only
        if self.phase == "choose":
            self._start_module(self._default_module(), quiet=True)
        maxp = self.mod().get("photos", {}).get("max", 8)
        if len(self.photos) >= maxp:
            return False
        self.photos.append(jpeg)
        self.chime("shutter")
        n = len(self.photos)
        if n >= maxp:
            ask = self.mod().get("describe_say") or "Now tell me about it"
            self.say(f"{n}. That's the most I take. {ask}, then say done.")
            self._to_describe(announce=False)
        else:
            self.say(str(n), interrupt=False, remember=False)
            self.timer(self.s.capture_nudge, "capture_nudge")
            self.state()
        return True

    def on_job_result(self, kind: str, ok: bool, reply: dict):
        p = (reply or {}).get("payload", {}) if ok else {}
        rtype = (reply or {}).get("type") if ok else None
        if not ok:
            self.phase = "failed"
            self.chime("error")
            reason = (reply or {}).get("error", "no answer")
            self.say(f"{self.mod().get('title', 'The module')} did not answer: {reason}. "
                     f"Your photos are kept. Say retry or press capture, or say cancel.")
            self.listen(LISTEN_CMD)
            self.state()
            return
        if p.get("job_id"):
            self.job_id = p["job_id"]
        if rtype == "job.readback":
            self.readback = p
            self.phase = "readback"
            self.chime("attention")
            self._speak_readback()
            self.listen(LISTEN_CMD)
            self.timer(self.s.readback_park, "readback_park")
            self.emit("notify", title=self.mod().get("title", "Glasses"), body=p.get("speech", "")[:200],
                      only_if_background=True)
            self.state()
            return
        # job.status
        status, detail = p.get("status"), p.get("detail") or ""
        if status == "failed":
            self.chime("error")
            self.say(f"That didn't work: {detail}. Say retry or press capture, or say cancel.")
            self.phase = "failed"
            self.listen(LISTEN_CMD)
        elif kind == "decision" and self.pending_edit == "stop" and status not in ("printing", "done"):
            self.chime("end")
            stop_say = self.mod().get("stop_say", "Stopped. Nothing was posted.")
            self.say(stop_say)
            self._finish(f"{self.mod().get('title')}: {stop_say}")
            return
        elif status in ("ready", "posted", "printing", "queued", "done"):
            self.chime("done")
            msg = detail or f"Status is {status}."
            self.say(msg)
            self._finish(f"{self.mod().get('title')}: {msg}")
            return
        else:
            # e.g. "Not marked ready: there's still an open question."
            self.say(detail or f"Status is {status}.")
            if self.readback:
                self.phase = "readback"
                self.listen(LISTEN_CMD)
                self.timer(self.s.readback_park, "readback_park")
        self.state()

    def tick(self):
        if self.phase == "converse":
            now = self.clock()
            if self.voice_last_activity and now - self.voice_last_activity >= self.s.converse_idle:
                self._end_converse("Ending voice session after inactivity.")
                return
            if self.voice_session_key and not self.voice_busy and (self.voice_next_poll is None or now >= self.voice_next_poll):
                self.voice_next_poll = now + self.s.converse_poll
                self.calls.append(("voice_poll", self.module, {"session_key": self.voice_session_key}))
            return
        if self.deadline is None or self.clock() < self.deadline:
            return
        kind = self.deadline_kind
        self.deadline = self.deadline_kind = None
        if kind == "choose":
            self.say("Going back to sleep.", remember=False)
            self.chime("sleep")
            self._sleep()
        elif kind == "capture_nudge":
            self.say("Say photo, or press the capture button. Say done when you have them all.")
            self.timer(self.s.capture_pause - self.s.capture_nudge, "capture_pause")
        elif kind == "capture_pause":
            self._park("Pausing. Your photos are kept. Double-press the capture button to pick up again.")
        elif kind == "describe_silence":
            self._end_describe()
        elif kind == "describe_nudge":
            self.say("Tell me about it: what it is, condition, anything missing. Say done when finished.")
        elif kind == "send":
            self._submit()
        elif kind == "heartbeat":
            self.beats += 1
            secs = int(self.clock() - (self.work_started or self.clock()))
            self.say(f"Still working on it, {secs} seconds so far.", interrupt=False, remember=False)
            self.timer(self.s.heartbeat_every, "heartbeat")
        elif kind == "readback_park":
            self._park("I'll keep this draft. It's on your phone. Double-press when you want to finish it.",
                       notify=True)
        elif kind == "confirm":
            self.phase = "readback"
            self.say("Not confirmed, so nothing changed.")
            self.listen(LISTEN_CMD)
            self.timer(self.s.readback_park, "readback_park")
            self.state()

    # ------------------------------------------------------------------ verbs
    def _verb(self, verb, source="voice"):
        ph = self.phase
        if verb == "wake":
            if ph != "idle":
                return self._status()
            if self.parked:
                return self._resume_parked()
            self.phase = "choose"
            self.chime("wake")
            names = self._choices()
            self.say(f"Ready. Say {names}." if "choose" not in self.help_given else "Ready.")
            self._signing_warning()
            self.help_given.add("choose")
            self.listen(LISTEN_CMD)
            self.timer(self.s.choose_timeout, "choose")
            return self.state()
        if verb == "default_module":
            return self._start_module(self._default_module())
        if verb == "hangup" and ph == "converse":
            return self._end_converse()
        if verb == "cancel":
            if ph == "converse":
                return self._end_converse()
            return self._cancel()
        if verb == "repeat":
            if ph == "readback" and self.readback:
                return self._speak_readback()
            return self.say(self.last_said or "Nothing to repeat.", remember=False)
        if verb == "status":
            return self._status()
        if verb == "help":
            return self._help()
        if ph == "idle":
            if verb in ("go", "stop", "later") and self.parked:
                self._resume_parked(quiet=True)
                return self._verb(verb, source)
            return
        if ph == "choose" and verb in ("photo", "done"):
            self._start_module(self._default_module(), quiet=(verb == "photo"))
            if verb == "photo":
                return self._verb("photo", source)
            return
        if ph == "capture":
            if verb == "photo":
                self.emit("capture", action="photo")
                self.timer(self.s.capture_nudge, "capture_nudge")
                return
            if verb == "undo":
                if self.photos:
                    self.photos.pop()
                    self.say(f"Removed. {len(self.photos)} left.")
                else:
                    self.say("No photos yet.")
                return self.state()
            if verb == "restart":
                self.photos = []
                self.say("Cleared. Take your first photo.")
                return self.state()
            if verb == "done":
                need = self.mod().get("photos", {}).get("min", 0)
                if not self.photos and need:
                    return self.say(f"No photos yet. Press the capture button once for each photo, "
                                    f"or say photo. {self.mod().get('title')} needs at least {need}.")
                if len(self.photos) < need:
                    return self.say(f"I have {len(self.photos)}. {self.mod().get('title')} needs at least {need}. "
                                    f"Take {need - len(self.photos)} more.")
                if self.retake:
                    return self._send_retake()
                return self._to_describe()
            return
        if ph == "describe":
            if verb in ("done",):
                return self._end_describe()
            if verb == "undo":
                if self.text_parts:
                    self.text_parts.pop()
                self.say("Removed the last part.")
                return self.state()
            if verb == "restart":
                self.text_parts, self.partial = [], ""
                self.say("Cleared. Go ahead.")
                return self.state()
            return
        if ph == "sending":
            if verb in ("more", "no", "undo"):
                self.phase = "describe"
                self.say("Go ahead, I'm listening.")
                self.listen(LISTEN_DICTATE, endpoint_ms=int(self.s.describe_silence * 1000))
                self.timer(self.s.describe_nudge, "describe_nudge")
                return self.state()
            return
        if ph == "failed" and verb == "retry":
            return self._submit()
        if ph == "readback" and verb == "retake":
            return self._start_retake()
        if ph == "readback":
            if verb == "go":
                rb = self.readback or {}
                if rb.get("question"):
                    return self.say(f"First, {rb['question']}")
                self.phase = "confirm_go"
                self.say(self.mod().get("go_confirm", "Are you sure? Say yes to confirm."))
                self.timer(self.s.confirm_timeout, "confirm")
                return self.state()
            if verb == "stop":
                return self._decision("stop")
            if verb == "later":
                return self._park("Saved for later. It's on your phone.", notify=True)
            return
        if ph == "confirm_go":
            if verb == "yes":
                return self._decision("go")
            if verb in ("no", "stop"):
                self.phase = "readback"
                self.say("Okay, not yet. Say go when ready, edit something, or stop.")
                self.timer(self.s.readback_park, "readback_park")
                return self.state()
        if ph == "working" and verb == "done":
            return self._status()

    def _final_speech(self, text):
        ph = self.phase
        cmd = intents.command(text)
        if ph in ("idle", "choose") and self._wants_read_screen(text):
            return self._read_screen()
        if ph == "idle":
            mid = intents.module_for(text, self.modules)
            if mid:
                return self._start_module(mid)
            if cmd:
                return self._verb(cmd)
            return
        if ph == "choose":
            mid = intents.module_for(text, self.modules)
            if mid:
                return self._start_module(mid)
            if cmd:
                return self._verb(cmd)
            return self.say("Say " + self._choices() + ".")
        if ph in ("readback", "confirm_go"):
            if ph == "confirm_go" and cmd not in ("yes", "no", "stop", "cancel", "repeat", "status", "help"):
                # anything else while confirming means "not yet"; handle it as a readback utterance
                self.phase = "readback"
            rb = self.readback or {}
            if cmd and cmd != "more":
                return self._verb(cmd)
            if self.mod().get("edits") == "free_text":
                return self._decision("edit", {"answer": text})
            ed = intents.edit(text)
            if ed:
                return self._decision("edit", ed)
            opt = intents.pick_option(text, rb.get("options") or [])
            if opt:
                if intents.command(opt, {"retake"}) == "retake":   # "Retake photos" picked by number
                    return self._start_retake()
                return self._decision("edit", {"answer": opt})
            if rb.get("question"):
                return self._decision("edit", {"answer": text})
            # Not a command, not an edit, no open question: ask the router (conductor resolves it).
            self.calls.append(("classify", self.module, {"text": text,
                                                          "allowed": ["go", "stop", "later", "repeat", "edit"]}))
            return
        if cmd:
            self._verb(cmd)

    def on_classified(self, result: dict):
        """Router answer for a free-form utterance in readback."""
        verb = (result or {}).get("intent")
        if verb == "edit" and isinstance(result.get("edits"), dict) and result["edits"]:
            return self._decision("edit", result["edits"])
        if verb in ("go", "stop", "later", "repeat"):
            return self._verb(verb)
        self.say("Sorry, I didn't catch that. Say go, stop, change the price, or later.")

    def _describe_speech(self, text, final):
        if final:
            body, ended = intents.split_trailer(text)
            cmd = intents.command(text)
            if cmd in ("cancel", "undo", "restart", "repeat", "status", "help"):
                self.partial = ""
                return self._verb(cmd)
            if body:
                self.text_parts.append(body)
            self.partial = ""
            if ended:
                return self._end_describe()
        else:
            self.partial = text
        self.last_speech_at = self.clock()
        self.timer(self.s.describe_silence, "describe_silence")
        self.state()

    # ------------------------------------------------------------------ phases
    def _default_module(self):
        return next((k for k, m in self.modules.items() if m.get("default")), next(iter(self.modules)))

    def _start_module(self, mid, quiet=False):
        m = self.modules.get(mid)
        if not m:
            return
        if not m.get("endpoint"):
            self.say(f"{m.get('title', mid)} isn't connected yet.")
            return
        keep_photos = self.photos if self.phase == "choose" else []
        self._reset()
        self.photos = keep_photos
        self.module, self.phase = mid, "capture"
        if m.get("mode") == "live_voice":
            return self._start_converse(mid, quiet=quiet)
        if not m.get("photos", {}).get("max", 8):
            # A voice-only module (the concierge): no photos, straight to "tell me what to do".
            if not quiet:
                first = mid not in self.help_given
                self.help_given.add(mid)
                self.say(m.get("start_say") or f"{m.get('title')}. Tell me what to do. Say done when finished."
                         if first else f"{m.get('title')}. Go ahead.")
            return self._to_describe(announce=False)
        self.emit("stream", on=True)
        self.chime("start")
        if not quiet:
            first = mid not in self.help_given
            self.help_given.add(mid)
            p = m.get("photos", {})
            if first:
                self.say(f"{m.get('title')}. Take {p.get('min', 1)} to {p.get('max', 8)} photos: say photo, "
                         f"or press the capture button. Say done when you have them all.")
            else:
                self.say(f"{m.get('title')}. Photos.")
        self.listen(LISTEN_CMD)
        self.timer(self.s.capture_nudge, "capture_nudge")
        self.state()

    def _to_describe(self, announce=True):
        self.phase = "describe"
        self.empty_describes = 0
        self.emit("stream", on=False)
        self.chime("listen")
        if announce:
            first = "describe" not in self.help_given
            self.help_given.add("describe")
            n = len(self.photos)
            ask = self.mod().get("describe_say")
            if ask:
                self.say(f"Got {n} photos. {ask}. Say done when finished.")
            else:
                self.say(f"Got {n} photos. Now tell me about it. Say done when finished." if first
                         else f"Got {n}. Tell me about it.")
        self.listen(LISTEN_DICTATE, endpoint_ms=int(self.s.describe_silence * 1000))
        self.timer(self.s.describe_nudge, "describe_nudge")
        self.state()

    def _end_describe(self):
        text = " ".join(self.text_parts + ([self.partial] if self.partial else [])).strip()
        if not text and self.mod().get("needs_transcript"):
            self.empty_describes += 1
            if self.empty_describes >= 2:
                self.say("I'm not hearing you. Check the app screen, or say cancel.")
            else:
                self.say("I didn't hear a description. Tell me about it, then say done.")
            self.timer(self.s.describe_nudge, "describe_nudge")
            return
        self.text_parts, self.partial = ([text] if text else []), ""
        self.phase = "sending"
        self.chime("ok")
        self.say("Got it. Sending.")
        self.listen(LISTEN_CMD)
        self.timer(self.s.send_grace, "send")
        self.state()

    def _start_retake(self):
        """New photos for the open job (the module asked for them, or he wants better ones)."""
        p = self.mod().get("photos", {})
        if not p.get("max", 8):
            return self.say(f"{self.mod().get('title')} doesn't use photos. Tell me what to change, or say go or stop.")
        self.photos, self.retake = [], True
        self.phase = "capture"
        self.emit("stream", on=True)
        self.chime("start")
        self.say(f"Retake. Take {p.get('min', 1)} to {p.get('max', 8)} new photos, then say done.")
        self.listen(LISTEN_CMD)
        self.timer(self.s.capture_nudge, "capture_nudge")
        self.state()

    def _send_retake(self):
        self.emit("stream", on=False)
        self.chime("ok")
        photos, self.retake = list(self.photos), False
        self._decision("edit", {"photos": photos})

    def _submit(self):
        m = self.mod()
        self.submit_id = self.submit_id or f"gb-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        payload = {"photos": list(self.photos), "transcript": " ".join(self.text_parts).strip(),
                   "job_id": self.submit_id}
        self.calls.append(("submit", self.module, payload))
        self.phase = "working"
        self.work_started, self.beats = self.clock(), 0
        self.listen(LISTEN_OFF)
        self.timer(self.s.heartbeat_first, "heartbeat")
        self.say(m.get("working_say", "Working on it. I'll tell you when it's ready."), interrupt=False)
        self.state()

    def _decision(self, decision, edits=None):
        payload = {"job_id": self.job_id, "decision": decision, "via": "voice"}
        if edits:
            payload["edits"] = edits
        self.pending_edit = decision
        self.calls.append(("decision", self.module, payload))
        self.phase = "working"
        self.work_started, self.beats = self.clock(), 0
        self.timer(self.s.heartbeat_first, "heartbeat")
        if decision == "edit" and edits and "photos" in edits:
            self.say(f"Sending {len(edits['photos'])} new photos.", interrupt=False)
        elif decision == "edit":
            what = ", ".join(f"{k} {v}" for k, v in edits.items()) if edits else "that"
            self.say(f"Updating: {what}.", interrupt=False)
        elif decision == "go":
            self.say("Confirmed.", interrupt=False)
        self.state()

    def _speak_readback(self):
        rb = self.readback or {}
        parts = [rb.get("speech") or ""]
        if rb.get("question"):
            q = rb["question"]
            if q not in parts[0]:
                parts.append(q)
            if rb.get("options"):
                parts.append("Options: " + "; ".join(rb["options"]) + ".")
        elif "readback" not in self.help_given:
            parts.append(self.mod().get("readback_hint", "Say go, change something, or stop."))
            self.help_given.add("readback")
        self.say(" ".join(p for p in parts if p))

    def _status(self):
        ph, m = self.phase, self.mod()
        if ph == "idle":
            msg = "Nothing running." + (" You have a saved draft. Say go, or double-press to hear it." if self.parked else "")
        elif ph == "capture":
            msg = f"{m.get('title')}: {len(self.photos)} photos so far."
        elif ph == "describe":
            msg = "Listening to your description. Say done when finished."
        elif ph == "converse":
            who = "Hermes" if self.voice_agent == "hermes" else "Antigravity"
            extra = f", thread {self.voice_thread_title}" if self.voice_thread_title else ""
            msg = f"Live voice with {who}{extra}. Say switch to switch agents, new chat, or hang up."
        elif ph == "working":
            secs = int(self.clock() - (self.work_started or self.clock()))
            msg = f"{m.get('title')} is working, {secs} seconds so far."
        elif ph in ("readback", "confirm_go"):
            msg = "Waiting for you: " + ((self.readback or {}).get("question") or "say go, change something, or stop.")
        else:
            msg = f"{ph}."
        self.say(msg, remember=False)

    def _help(self):
        ph = self.phase
        tips = {
            "idle": "Double-press the capture button, or say Hey Meta, start Glasses Bridge.",
            "choose": "Say " + self._choices() + ".",
            "capture": "Say photo, or press capture. Hold capture or say done when finished. Say scratch that to drop the last one.",
            "describe": "Just talk. Say done, or stop talking for a few seconds, when finished.",
            "converse": "Talk normally. Say switch to Hermes, switch to Antigravity, new chat, repeat, or hang up.",
            "working": "Say status, or cancel.",
            "readback": "Say go, stop, later, repeat, or change the price to an amount.",
            "confirm_go": "Say yes to confirm, or no.",
        }
        self.say(tips.get(ph, "Say cancel to stop."), remember=False)

    def _cancel(self):
        if self.phase == "idle":
            if self.parked:
                self.parked = None
                return self.say("Dropped the saved draft from the glasses. Nothing was posted.")
            return self.say("Nothing to cancel.", remember=False)
        if self.phase in ("readback", "confirm_go") and self.job_id:
            # Cancelling a finished draft means "stop" for the module; say so plainly.
            return self._decision("stop")
        if self.phase == "working":
            self.say("Cancelled. If the draft finishes it will be kept, not posted.")
        else:
            self.say("Cancelled.")
        self.chime("end")
        self._sleep()

    def _park(self, message, notify=False, by_link=False):
        text = self.text_parts + ([self.partial] if self.partial else [])
        if self.job_id or self.photos or text:
            self.parked = {"module": self.module, "job_id": self.job_id, "readback": self.readback,
                           "photos": self.photos, "text": text,
                           "phase": "readback" if self.readback else (
                               "describe" if (text or self.phase == "describe") else "capture"),
                           "by_link": by_link, "at": self.clock()}
        if message:
            self.say(message)
        if notify and self.readback:
            self.emit("notify", title=self.mod().get("title", "Glasses"),
                      body=(self.readback.get("speech") or "")[:200], only_if_background=False)
        self.chime("sleep")
        self._sleep(keep_parked=True)

    def _resume_parked(self, quiet=False):
        p, self.parked = self.parked, None
        self._reset()
        self.module, self.job_id, self.readback = p["module"], p["job_id"], p["readback"]
        self.photos, self.text_parts = p["photos"], p["text"]
        self.phase = p["phase"]
        self.chime("wake")
        if self.phase == "readback":
            if not quiet:
                self._speak_readback()
            self.timer(self.s.readback_park, "readback_park")
            self.listen(LISTEN_CMD)
        elif self.phase == "capture":
            self.emit("stream", on=True)
            self.say(f"Back to {self.mod().get('title')}. {len(self.photos)} photos so far.")
            self.listen(LISTEN_CMD)
            self.timer(self.s.capture_nudge, "capture_nudge")
        else:
            self.emit("stream", on=False)
            self.say("Back to your description. Keep going, or say done.")
            self.listen(LISTEN_DICTATE, endpoint_ms=int(self.s.describe_silence * 1000))
            self.timer(self.s.describe_nudge, "describe_nudge")
        self.state()

    def _finish(self, note):
        self.emit("notify", title=self.mod().get("title", "Glasses"), body=note, only_if_background=True)
        self._sleep()

    def _sleep(self, keep_parked=False):
        self.emit("stream", on=False)
        self._reset()
        self.listen(LISTEN_OFF)
        self.state()

    # ------------------------------------------------------------------ live 2-way voice
    def _start_converse(self, mid, quiet=False):
        m = self.modules.get(mid, {})
        self.module = mid
        self.phase = "converse"
        self.voice_agent = m.get("agent") or "antigravity"
        self.voice_session_key = f"gv-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.voice_thread_title = None
        self.voice_busy = True
        self.voice_last_activity = self.clock()
        self.voice_next_poll = self.clock() + self.s.converse_poll
        self.emit("stream", on=False)
        self.chime("listen")
        if not quiet:
            self.say(m.get("start_say") or f"Connected to {m.get('title', mid)}. Talk normally; say hang up to end.")
        self.listen(LISTEN_DICTATE, endpoint_ms=self.s.converse_endpoint_ms)
        self.calls.append(("voice_start", mid, {"agent": self.voice_agent, "session_key": self.voice_session_key}))
        self.state()

    def _converse_speech(self, text, final):
        if not final:
            self.partial = text
            self.voice_last_activity = self.clock()
            return
        self.partial = ""
        self.voice_last_activity = self.clock()
        if intents.voice_exit(text):
            return self._end_converse()
        cmd = intents.command(text, {"cancel", "stop", "repeat", "status", "help"})
        if cmd in ("cancel", "stop"):
            return self._end_converse()
        if cmd in ("repeat", "status", "help"):
            return self._verb(cmd)
        if intents.voice_new_chat(text):
            self.voice_busy = True
            self.say("Starting a new chat.")
            self.calls.append(("voice_switch", self.module, {
                "session_key": self.voice_session_key,
                "agent": self.voice_agent,
                "new_chat": True,
            }))
            self.state()
            return
        target = intents.voice_switch(text)
        if target:
            self.voice_agent = target
            self.voice_busy = True
            label = "Hermes" if target == "hermes" else "Antigravity"
            self.say(f"Switching to {label}.")
            self.calls.append(("voice_switch", self.module, {
                "session_key": self.voice_session_key,
                "agent": target,
            }))
            self.state()
            return
        self.text_parts = [text]
        self.voice_busy = True
        self.calls.append(("voice_turn", self.module, {
            "session_key": self.voice_session_key,
            "agent": self.voice_agent,
            "text": text,
        }))
        self.listen(LISTEN_DICTATE, endpoint_ms=self.s.converse_endpoint_ms)
        self.state()

    def _end_converse(self, message=None):
        if self.voice_session_key and self.module:
            self.calls.append(("voice_end", self.module, {"session_key": self.voice_session_key}))
        self.chime("end")
        self.say(message or self.mod().get("stop_say") or "Ending voice session.")
        self._sleep()

    def on_voice_reply(self, kind: str, ok: bool, reply: dict):
        """Handle responses from the Helios live voice middle layer."""
        if self.phase != "converse":
            return
        if kind != "voice_poll":
            self.voice_busy = False
        self.voice_next_poll = self.clock() + self.s.converse_poll
        if not ok:
            if kind == "voice_poll":
                return
            err = (reply or {}).get("error") or "the voice bridge did not answer"
            self.chime("error")
            self.say(f"Voice bridge error: {err}. Say retry, or hang up.")
            self.listen(LISTEN_DICTATE, endpoint_ms=self.s.converse_endpoint_ms)
            self.state()
            return
        data = reply or {}
        if data.get("agent"):
            self.voice_agent = data["agent"]
        if data.get("thread_title"):
            self.voice_thread_title = data["thread_title"]
        if data.get("session_key"):
            self.voice_session_key = data["session_key"]
        if kind == "voice_poll":
            for item in data.get("updates") or []:
                line = item.get("spoken") or item.get("text") or ""
                if line:
                    self.voice_last_activity = self.clock()
                    self.say(line, interrupt=False)
            self.state()
            return
        if kind in ("voice_start", "voice_switch"):
            line = data.get("spoken") or ""
            if line and kind == "voice_switch":
                self.say(line, interrupt=False)
            self.listen(LISTEN_DICTATE, endpoint_ms=self.s.converse_endpoint_ms)
            self.state()
            return
        # voice_turn
        self.voice_last_activity = self.clock()
        spoken = data.get("spoken") or data.get("reply") or ""
        if spoken:
            self.say(spoken, interrupt=False)
        for item in data.get("queued_updates") or []:
            line = item.get("spoken") or item.get("text") or ""
            if line:
                self.say(line, interrupt=False)
        self.listen(LISTEN_DICTATE, endpoint_ms=self.s.converse_endpoint_ms)
        self.state()
