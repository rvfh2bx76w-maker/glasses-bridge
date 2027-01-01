"""Adapter between the glasses conductor and ForgeGrid AI Studio's make-a-part API.

list-it answers job.submit with the readback in the same HTTP call. make-a-part does not: a submit returns
job.status "designing" at once, the design runs in the background, and the readback is read separately.
This adapter hides that, so the conductor sees the same contract as every other module:

  job.submit   -> POST /api/make/envelope, poll GET /api/make/jobs/{id} until it waits for Mike,
                  then GET /api/make/jobs/{id}/readback  -> job.readback {job_id, speech, question, options}
  job.decision -> go | stop | edit {answer: "Use mine" | "Use published"} mapped to make-a-part's
                  go | stop | use_measured | use_published (+ bed_confirmed when the plate hold is answered)

After a go the part waits out make-a-part's stop window ("sending"), so the adapter answers right away with
job.status "sending" (Mike can still say stop) and a watcher thread reports what happens next through
`later(reply)`: printing, a plate that doesn't look empty, a send problem, and finally done.

Standard library only. make-a-part allows localhost calls without a token; modules.json can still give
{"auth": {"bearer_vault": NAME}} and the conductor passes the header in.
"""
import json, re, threading, time, urllib.error, urllib.request
from datetime import datetime, timezone

WAITING = ("waiting_for_you", "bed_not_clear")
SETTLED = ("waiting_for_you", "bed_not_clear", "printing", "done", "stopped", "failed")
MEASURED_WORDS = re.compile(r"\b(mine|my|measured|measurement|measurements|caliper|calipers|first)\b", re.I)
PUBLISHED_WORDS = re.compile(r"\b(published|spec|specs|official|listed|their|theirs|second)\b", re.I)
MISMATCH_QUESTION = "Use your measurements or the published size?"
MISMATCH_OPTIONS = ["Use mine", "Use published", "Stop"]


class Api:
    def __init__(self, base, headers=None, poll_s=2.0, clock=time.monotonic, sleep=time.sleep):
        self.base = (base or "").rstrip("/")
        self.headers = headers or {}
        self.poll_s = poll_s
        self.clock, self.sleep = clock, sleep

    def _req(self, method, path, body=None, timeout=60):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **self.headers})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def envelope(self, type_, payload, job_id=""):
        env = {"v": 1, "type": type_, "id": job_id,
               "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "payload": payload}
        return self._req("POST", "/api/make/envelope", env, timeout=120)

    def status(self, job_id):
        return self._req("GET", f"/api/make/jobs/{job_id}")

    def readback(self, job_id):
        return self._req("GET", f"/api/make/jobs/{job_id}/readback")

    def wait(self, job_id, until, timeout):
        """Poll until the state is in `until`; returns the last job.status (or None on timeout)."""
        end = self.clock() + timeout
        while True:
            st = self.status(job_id)
            if (st.get("payload") or {}).get("state") in until:
                return st
            if self.clock() >= end:
                return None
            self.sleep(self.poll_s)


def _err(e):
    if isinstance(e, urllib.error.HTTPError):
        try:
            detail = json.loads(e.read() or b"{}").get("detail")
        except ValueError:
            detail = None
        return e.code, str(detail or e.reason)
    return None, f"it could not be reached ({type(e).__name__})"


def _status(job_id, status, detail):
    return {"type": "job.status", "payload": {"job_id": job_id, "status": status, "detail": detail}}


def _drop_trailing_say(spoken):
    """make-a-part ends its readback with "Say go or stop." / "Say 'use mine'...". The glasses add their own hint."""
    return re.sub(r"\s*Say [^.]*\.\s*$", "", spoken or "").strip()


def to_bridge(api, job_id, st=None):
    """Turn the current make-a-part state into what the glasses expect."""
    st = st or api.status(job_id)
    p = st.get("payload") or {}
    state = p.get("state")
    if state in WAITING:
        rb = api.readback(job_id).get("payload") or {}
        speech = _drop_trailing_say(rb.get("spoken"))
        out = {"job_id": job_id, "speech": speech, "question": None, "options": [],
               "state": state, "review_url": rb.get("review_url")}
        if rb.get("question") == "measurement_mismatch":
            out["question"], out["options"] = MISMATCH_QUESTION, list(MISMATCH_OPTIONS)
        elif state == "bed_not_clear":
            out["speech"] = p.get("spoken") or "The plate doesn't look empty. Clear it, then say go."
        elif p.get("reason") and rb.get("question") != "send_problem":
            out["speech"] = f"{p['reason']}. {speech}".strip()     # e.g. no idle printer right now
        return {"type": "job.readback", "payload": out}
    if state == "printing":
        return _status(job_id, "printing", p.get("spoken") or "It's printing.")
    if state == "done":
        return _status(job_id, "done", p.get("spoken") or "It's finished.")
    if state == "stopped":
        return _status(job_id, "stopped", p.get("spoken") or "Stopped. Nothing was printed.")
    if state == "failed":
        return _status(job_id, "failed", p.get("reason") or p.get("spoken") or "the part could not be made")
    if state == "sending":
        return _status(job_id, "sending", (p.get("spoken") or "Sending it to the printer.")
                       + " Say stop in the next few seconds to cancel.")
    return _status(job_id, state or "designing", p.get("spoken") or "Still designing.")


def answer_to_decision(answer):
    a = str(answer or "").strip()
    if re.search(r"\bstop\b", a, re.I):
        return "stop"
    m, p = bool(MEASURED_WORDS.search(a)), bool(PUBLISHED_WORDS.search(a))
    if m and not p:
        return "use_measured"
    if p and not m:
        return "use_published"
    return None


class Adapter:
    """One per conductor. `later(reply)` is called from a watcher thread with job.readback / job.status."""

    def __init__(self, mod, headers=None, later=None, poll_s=None, watch_poll_s=60.0, watch_hours=24.0):
        self.api = Api(mod.get("endpoint"), headers, poll_s=float(poll_s or mod.get("poll_s", 2.0)))
        self.later = later or (lambda reply: None)
        self.watch_poll_s, self.watch_hours = watch_poll_s, watch_hours
        self.watching = set()
        self.lock = threading.Lock()

    # The conductor calls this in an executor thread; it returns (ok, reply) like conductor.post.
    def call(self, msg_type, body, timeout=900):
        if not self.api.base:
            return False, {"error": "that module isn't connected yet"}
        try:
            if msg_type == "job.submit":
                return True, self._submit(body, timeout)
            return True, self._decide(body, timeout)
        except urllib.error.HTTPError as e:
            code, detail = _err(e)
            return False, {"error": f"it answered {code}: {detail}"}
        except Exception as e:
            return False, {"error": _err(e)[1]}

    def _submit(self, body, timeout):
        payload = {
            "prompt": body.get("transcript") or "",
            "photos": [{"filename": ph.get("name") or f"glasses-{i:02d}.jpg", "data_b64": ph.get("data_b64", "")}
                       for i, ph in enumerate(body.get("photos") or [], 1)],
            "source": "glasses",
        }
        for k in ("measurements", "object_name", "fit_profile", "material", "style", "color"):
            if (body.get("hints") or {}).get(k):
                payload[k] = body["hints"][k]
        st = self.api.envelope("job.submit", payload)
        job_id = st.get("id") or (st.get("payload") or {}).get("job_id")
        if not job_id:
            raise ValueError("make-a-part gave no job id")
        done = self.api.wait(job_id, SETTLED, timeout)
        if done is None:
            self._watch(job_id, "designing")
            return _status(job_id, "failed", "It's still designing after a long time. It keeps going, and I'll "
                                             "read it back when it's ready. The make page on the desk shows it too")
        return to_bridge(self.api, job_id, done)

    def _decide(self, body, timeout):
        job_id = body.get("job_id") or ""
        decision = body.get("decision")
        edits = body.get("edits") or {}
        st = self.api.status(job_id)
        p = st.get("payload") or {}
        state = p.get("state")
        if decision == "stop":
            if state in ("printing", "done"):
                return _status(job_id, state, "It's already printing. Stop it from ForgeGrid or at the printer.")
            if state == "stopped":
                return _status(job_id, "stopped", "Stopped. Nothing was printed.")
            self.api.envelope("job.decision", {"decision": "stop"}, job_id)
            return _status(job_id, "stopped", "Stopped. Nothing was printed.")
        if decision == "go":
            if state in ("sending", "printing", "done"):
                return to_bridge(self.api, job_id, st)
            self.api.envelope("job.decision", {"decision": "go", "bed_confirmed": state == "bed_not_clear"}, job_id)
            after = self.api.wait(job_id, SETTLED + ("sending",), 60) or self.api.status(job_id)
            self._watch(job_id, (after.get("payload") or {}).get("state"))
            return to_bridge(self.api, job_id, after)
        if decision == "edit":
            choice = answer_to_decision(edits.get("answer"))
            if p.get("question") == "measurement_mismatch" and choice in ("use_measured", "use_published"):
                self.api.envelope("job.decision", {"decision": choice}, job_id)
                self.api.sleep(self.api.poll_s)            # leave "waiting_for_you" before polling for the new one
                done = self.api.wait(job_id, SETTLED, timeout)
                if done is None:
                    self._watch(job_id, "designing")
                    return _status(job_id, "failed", "It's still redesigning. I'll read it back when it's ready")
                return to_bridge(self.api, job_id, done)
            if choice == "stop":
                return self._decide({"job_id": job_id, "decision": "stop"}, timeout)
            if p.get("question") == "measurement_mismatch":
                return _status(job_id, "needs_answer", "Say use mine, use published, or stop.")
            return _status(job_id, "needs_review", "I can't change the design by voice yet. Change it on the make "
                                                   "page on the desk, or say go or stop.")
        return _status(job_id, "needs_review", "Say go or stop.")

    # ------------------------------------------------------------------ watcher
    def _watch(self, job_id, last_state):
        """Report each later change (printing, plate hold, no printer, failed, done) through `later`."""
        if last_state not in ("designing", "sending", "printing"):
            return
        with self.lock:
            if job_id in self.watching:
                return
            self.watching.add(job_id)
        threading.Thread(target=self._watch_loop, args=(job_id, last_state), daemon=True, name=f"make-{job_id}").start()

    def _watch_loop(self, job_id, last):
        end = time.monotonic() + self.watch_hours * 3600
        try:
            while time.monotonic() < end:
                time.sleep(self.api.poll_s if last in ("designing", "sending") else self.watch_poll_s)
                try:
                    st = self.api.status(job_id)
                except Exception:
                    continue
                state = (st.get("payload") or {}).get("state")
                if state == last:
                    continue
                last = state
                if state == "stopped":
                    return                                   # he said stop; the stop reply already told him
                if state in ("printing", "done", "failed") + WAITING:
                    try:
                        self.later(to_bridge(self.api, job_id, st))
                    except Exception:
                        pass
                if state in ("done", "failed") + WAITING:
                    return                                   # finished, or back with Mike
        finally:
            with self.lock:
                self.watching.discard(job_id)


def transcribe_audio_with_gemini(audio_b64: str, mime_type: str = "audio/mp4", api_key: str = "") -> str | None:
    """Transcribe glasses/phone voice notes via Gemini Audio API without local Whisper.

    Added by hand on EVO-X1 in Dec 2026 and brought into git as is; nothing calls it yet."""
    import os as _os
    key = (api_key or _os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key or not audio_b64:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={key}"
    body = {"contents": [{"parts": [{"text": "Transcribe this voice request concisely as plain text."}, {"inline_data": {"mime_type": mime_type, "data": audio_b64}}]}]}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read())
        return (res["candidates"][0]["content"]["parts"][0]["text"] or "").strip() or None
    except Exception:
        return None
