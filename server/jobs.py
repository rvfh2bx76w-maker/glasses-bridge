"""Job book: one lasting record per thing Mike asks the glasses to do.

Every List it / make-a-part run and every Read screen becomes a job with a timeline of
steps (what he said, photos, what the AI is doing, the result). Jobs are kept on disk in
data/jobs/<id>/job.json with their pictures, served at /jobs.json and /jobs/<id>/<file>,
and pushed live to the app as {"type": "job"} messages so nothing feels like it vanished.

The book only watches the conductor's traffic; it never changes what the conductor does.
"""
import json, shutil, time
from datetime import datetime, timezone
from pathlib import Path

PHASE_STATUS = {"choose": "listening", "capture": "capturing", "describe": "describing",
                "sending": "working", "working": "working", "readback": "waiting",
                "confirm_go": "waiting", "failed": "failed"}
DONE_STATUSES = {"ready", "posted", "printing", "queued", "done"}
KEEP_JOBS = 300


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class JobBook:
    def __init__(self, root: Path, publish=None, titles=None, clock=time.time):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.publish = publish            # fn(job_public_dict) -> None
        self.titles = titles or {}        # module id -> title
        self.clock = clock
        self.jobs = {}                    # id -> job dict (kept in memory, newest last)
        self.current = None               # id of the conductor job in progress
        self.parked = {}                  # module -> id of a job saved for later
        self.phase = "idle"
        self.screens = {}                 # capture id -> job id
        self._load()

    # ------------------------------------------------------------------ storage
    def _load(self):
        dirs = sorted((p for p in self.root.iterdir() if (p / "job.json").exists()),
                      key=lambda p: p.name)[-KEEP_JOBS:]
        for d in dirs:
            try:
                j = json.loads((d / "job.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if j.get("status") in ("listening", "capturing", "describing", "working"):
                j["status"] = "stopped"          # the service restarted while it ran
                j["steps"].append({"at": now_iso(), "kind": "info", "text": "The bridge restarted."})
            self.jobs[j["id"]] = j

    def _save(self, j):
        d = self.root / j["id"]
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "job.json.tmp"
        tmp.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
        tmp.replace(d / "job.json")

    def _changed(self, j):
        j["updated"] = now_iso()
        self._save(j)
        if self.publish:
            self.publish(self.public(j))

    def prune(self, keep=KEEP_JOBS):
        ids = list(self.jobs)
        for jid in ids[:-keep] if len(ids) > keep else []:
            if jid in (self.current, *self.parked.values()):
                continue
            self.jobs.pop(jid, None)
            shutil.rmtree(self.root / jid, ignore_errors=True)

    # ------------------------------------------------------------------ public
    @staticmethod
    def public(j):
        return {k: j[k] for k in ("id", "module", "title", "status", "started", "updated", "steps", "result")
                if k in j}

    def list(self, limit=50):
        out = sorted(self.jobs.values(), key=lambda j: j["started"], reverse=True)
        return [self.public(j) for j in out[:max(1, min(int(limit), KEEP_JOBS))]]

    def needs(self):
        """Jobs waiting on Mike that the glasses or the desk can still finish: the live job
        at a readback, or one saved for later. Newest first."""
        live = {self.current, *self.parked.values()} - {None}
        out = [j for jid, j in self.jobs.items() if jid in live and j.get("status") == "waiting"]
        out.sort(key=lambda j: j.get("updated") or "", reverse=True)
        return [{"id": j["id"], "module": j["module"], "title": j.get("title"), "updated": j.get("updated"),
                 "question": (j.get("question") or {}).get("text"),
                 "result": (j.get("result") or {}).get("text")} for j in out]

    def file(self, jid, name):
        """Path of a job's picture, or None. Only plain names inside that job's folder."""
        if jid not in self.jobs or "/" in name or "\\" in name or name.startswith(".") or name == "job.json":
            return None
        p = self.root / jid / name
        return p if p.is_file() else None

    # ------------------------------------------------------------------ jobs
    def _new(self, module, status, title=None):
        t = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        jid = f"{t}-{module}"
        n = 2
        while jid in self.jobs:
            jid, n = f"{t}-{module}-{n}", n + 1
        j = {"id": jid, "module": module, "title": title or self.titles.get(module, module),
             "status": status, "started": now_iso(), "updated": now_iso(), "steps": [], "result": None,
             "photos": 0}
        self.jobs[jid] = j
        self.prune()
        return j

    def _step(self, j, kind, text, image=None):
        if not text and not image:
            return
        s = {"at": now_iso(), "kind": kind, "text": text or ""}
        if image:
            s["image"] = image
        j["steps"].append(s)
        del j["steps"][:-200]

    def _cur(self):
        return self.jobs.get(self.current) if self.current else None

    # ------------------------------------------------------------------ conductor traffic
    def observe(self, direction, type_, payload):
        if type_ in ("job", "welcome", "pong", "chime", "listen", "notify", "ping"):
            return
        if direction == "out" and type_ == "state":
            return self._state(payload)
        j = self._cur()
        if direction == "out" and type_ == "say":
            text = (payload or {}).get("text", "").strip()
            if not j or not text or text.isdigit():
                return
            kind = {"readback": "readback", "confirm_go": "asked", "failed": "error",
                    "working": "working", "sending": "working"}.get(self.phase, "info")
            self._step(j, kind, text)
            return self._changed(j)
        if direction == "in" and type_ == "speech" and (payload or {}).get("final"):
            text = (payload.get("text") or "").strip()
            if j and text:
                self._step(j, "heard" if payload.get("source") != "tap" else "answer", text)
                self._changed(j)
            return
        if direction == "in" and type_ == "cmd" and j:
            name = (payload or {}).get("name", "")
            if name in ("go", "yes", "no", "stop", "later", "retry", "done", "cancel", "photo", "edit"):
                self._step(j, "answer", name)
                self._changed(j)
            return
        if direction == "in" and type_ == "photo.jpeg":
            if not j:
                return
            j["photos"] = j.get("photos", 0) + 1
            name = f"photo-{j['photos']}.jpg"
            (self.root / j["id"]).mkdir(parents=True, exist_ok=True)
            (self.root / j["id"] / name).write_bytes(payload)
            self._step(j, "photo", f"Photo {j['photos']}", image=f"/jobs/{j['id']}/{name}")
            return self._changed(j)
        if direction == "in" and type_ == "module.reply" and j:
            return self._reply(j, payload)

    def _state(self, p):
        phase, module = p.get("phase", "idle"), p.get("module")
        prev, self.phase = self.phase, phase
        j = self._cur()
        if module and phase != "idle":
            if j and j["module"] != module:
                self._close(j, "stopped")
                j = None
            if not j:
                jid = self.parked.pop(module, None)
                j = self.jobs.get(jid) if jid else None
                if j:
                    self._step(j, "info", "Picked up again.")
                else:
                    j = self._new(module, PHASE_STATUS.get(phase, "working"), p.get("module_title"))
                    self._step(j, "info", f"Started {j['title']}.")
                self.current = j["id"]
            status = PHASE_STATUS.get(phase, j["status"])
            if p.get("job_id"):
                j["module_job_id"] = p["job_id"]
            if p.get("question") and phase == "readback":
                j["question"] = {"text": p["question"], "options": p.get("options") or []}
            if status != j["status"] or prev != phase:
                j["status"] = status
                self._changed(j)
            return
        # back to idle
        if j:
            if p.get("parked") and prev in ("capture", "describe", "readback", "confirm_go"):
                j["status"] = "waiting"
                self._step(j, "info", "Saved for later. Double-press to pick it up again.")
                self.parked[j["module"]] = j["id"]
                self.current = None
                self._changed(j)
            else:
                final = j.get("final") or ("failed" if prev == "failed" else "stopped")
                self._close(j, final)

    def _close(self, j, status):
        j["status"] = status
        if status == "stopped" and not any(s["kind"] == "info" and s["text"].startswith("Stopped")
                                           for s in j["steps"][-2:]):
            self._step(j, "info", "Stopped.")
        if self.current == j["id"]:
            self.current = None
        self._changed(j)

    def _reply(self, j, p):
        ok, reply = p.get("ok"), p.get("reply") or {}
        if not ok:
            j["final"] = "failed"
            self._step(j, "error", f"{j['title']} did not answer: {reply.get('error', 'no answer')}")
            return self._changed(j)
        body = reply.get("payload") or {}
        if reply.get("type") == "job.readback":
            j["result"] = {"text": body.get("speech") or body.get("summary") or ""}
            j.pop("final", None)
        else:
            status = body.get("status")
            detail = body.get("detail") or (f"Status is {status}." if status else "")
            if status in DONE_STATUSES:
                j["final"] = "done"
                j["result"] = {"text": detail or (j.get("result") or {}).get("text", "")}
            elif status == "failed":
                j["final"] = "failed"
            elif p.get("kind") == "decision" and status == "drafted":
                j["final"] = "stopped"
        self._changed(j)

    # ------------------------------------------------------------------ Read screen
    def screen_started(self, cid, source):
        j = self._new("read-screen", "capturing", "Read screen")
        self._step(j, "info", "Hold still for 2 seconds." if source != "page" else "Started from the live page.")
        self.screens[cid] = j["id"]
        self._changed(j)

    def screen_result(self, cid, payload, folder):
        jid = self.screens.pop(cid, None) if cid else None
        j = self.jobs.get(jid) if jid else None
        if j is None:
            j = self._new("read-screen", "failed", "Read screen")
        if payload.get("state") == "done":
            j["status"] = "done"
            text = payload.get("text") or ""
            if folder and Path(folder, "stack.png").exists():
                (self.root / j["id"]).mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(folder, "stack.png"), self.root / j["id"] / "stack.png")
                self._step(j, "photo", "Stacked picture", image=f"/jobs/{j['id']}/stack.png")
            self._step(j, "result", text or "No text found.")
            j["result"] = {"text": text}
        else:
            j["status"] = "failed"
            self._step(j, "error", payload.get("error") or "Read screen failed.")
        self._changed(j)
        return j
