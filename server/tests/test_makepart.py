"""make-a-part adapter against a fake ForgeGrid AI Studio /api/make that keeps the real contract:
submit returns job.status "designing", the readback comes later, go waits out a stop window ("sending"),
the plate check can hold it ("bed_not_clear"), and decisions are go | stop | use_measured | use_published."""
import json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import flow, makepart  # noqa: E402


class FakeMake:
    def __init__(self, mismatch=False, plate_clear=True, polls_to_design=2, polls_to_send=2, polls_to_done=2):
        self.jobs, self.seen = {}, []
        self.mismatch, self.plate_clear = mismatch, plate_clear
        self.polls_to_design, self.polls_to_send, self.polls_to_done = polls_to_design, polls_to_send, polls_to_done
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                env = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.seen.append(env)
                code, obj = fake.post(env)
                self._send(code, obj)

            def do_GET(self):
                parts = self.path.strip("/").split("/")          # api make jobs {id} [readback]
                code, obj = fake.get(parts[3], parts[4] if len(parts) > 4 else None)
                self._send(code, obj)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()

    def status(self, j):
        words = {"designing": "I'm designing Remote holder.", "waiting_for_you": "Remote holder is waiting for you.",
                 "sending": "Sending Remote holder to the P1S.", "printing": "Remote holder is printing on the P1S.",
                 "bed_not_clear": "Remote holder is on hold: the P1S plate doesn't look empty. Clear it, then say go.",
                 "done": "Remote holder is finished on the P1S.", "stopped": "Remote holder is stopped. Nothing was printed."}
        return {"v": 1, "type": "job.status", "id": j["id"], "payload": {
            "spoken": words.get(j["state"], j["state"]), "state": j["state"], "reason": None, "printer": "P1S",
            "question": j["question"] if j["state"] in ("waiting_for_you", "bed_not_clear") else None}}

    def post(self, env):
        p = env["payload"]
        if env["type"] == "job.submit":
            jid = f"mk{len(self.jobs) + 1}"
            self.jobs[jid] = {"id": jid, "state": "designing", "question": None, "polls": 0,
                              "mismatch": self.mismatch, "bed_ok": False, "prompt": p["prompt"]}
            return 200, self.status(self.jobs[jid])
        j = self.jobs[env["id"]]
        d = p["decision"]
        if d == "stop":
            if j["state"] in ("printing", "done"):
                return 409, {"detail": "Already printing; stop it from ForgeGrid or the printer."}
            j["state"] = "stopped"
        elif d in ("use_measured", "use_published"):
            if j["question"] != "measurement_mismatch":
                return 409, {"detail": "No measurement question is waiting."}
            j.update(state="designing", question=None, mismatch=False, polls=0)
        else:
            if j["question"] == "measurement_mismatch":
                return 409, {"detail": "Answer the measurement question first"}
            if j["state"] not in ("waiting_for_you", "bed_not_clear"):
                return 409, {"detail": f"Nothing is waiting for a go (state: {j['state']})."}
            j["bed_ok"] = j["bed_ok"] or bool(p.get("bed_confirmed"))
            j.update(state="sending", question=None, polls=0)
        return 200, self.status(j)

    def get(self, jid, sub):
        j = self.jobs[jid]
        if sub == "readback":
            if j["state"] not in ("waiting_for_you", "bed_not_clear", "sending", "printing", "done"):
                return 409, {"detail": "No readback yet"}
            if j["question"] == "measurement_mismatch":
                spoken = ("Your measurements don't match the published size of the remote: you measured 52 mm, "
                          "published 48 mm. Say 'use mine', 'use published' or 'stop'.")
            else:
                spoken = "Remote holder, 60 by 40 by 30 mm, loose fit, on the P1S in black PLA, about 1 hour. Say go or stop."
            return 200, {"v": 1, "type": "job.readback", "id": jid,
                         "payload": {"spoken": spoken, "question": j["question"], "answers": ["go", "stop"]}}
        j["polls"] += 1
        if j["state"] == "designing" and j["polls"] >= self.polls_to_design:
            j.update(state="waiting_for_you", polls=0,
                     question="measurement_mismatch" if j["mismatch"] else None)
        elif j["state"] == "sending" and j["polls"] >= self.polls_to_send:
            if not self.plate_clear and not j["bed_ok"]:
                j.update(state="bed_not_clear", question="go", polls=0)
            else:
                j.update(state="printing", polls=0)
        elif j["state"] == "printing" and j["polls"] >= self.polls_to_done:
            j.update(state="done", polls=0)
        return 200, self.status(j)


def adapter(fake, events):
    mod = {"endpoint": f"http://127.0.0.1:{fake.port}"}
    return makepart.Adapter(mod, later=events.append, poll_s=0.01, watch_poll_s=0.01)


def submit(ad):
    return ad.call("job.submit", {"photos": [{"name": "glasses-01.jpg", "data_b64": "aGk="}],
                                  "transcript": "Make a holder for the TV remote, 52 millimeters wide",
                                  "hints": {"via": "glasses"}})


def wait_for(cond, secs=5):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_submit_waits_for_the_design_and_reads_it_back():
    fake, events = FakeMake(), []
    try:
        ok, r = submit(adapter(fake, events))
        assert ok and r["type"] == "job.readback"
        p = r["payload"]
        assert p["job_id"] == "mk1" and p["question"] is None and p["options"] == []
        assert p["speech"].startswith("Remote holder, 60 by 40") and not p["speech"].endswith("Say go or stop.")
        sub = fake.seen[0]
        assert sub["type"] == "job.submit" and sub["payload"]["source"] == "glasses"
        assert sub["payload"]["prompt"].startswith("Make a holder")
        assert sub["payload"]["photos"] == [{"filename": "glasses-01.jpg", "data_b64": "aGk="}]
    finally:
        fake.stop()


def test_measurement_mismatch_is_a_question_and_use_mine_redesigns():
    fake, events = FakeMake(mismatch=True), []
    try:
        ad = adapter(fake, events)
        ok, r = submit(ad)
        p = r["payload"]
        assert p["question"] == makepart.MISMATCH_QUESTION and p["options"] == ["Use mine", "Use published", "Stop"]
        assert "52 mm" in p["speech"] and "Say 'use mine'" not in p["speech"]
        ok, r = ad.call("job.decision", {"job_id": "mk1", "decision": "edit", "edits": {"answer": "Use mine"}})
        assert ok and r["type"] == "job.readback" and r["payload"]["question"] is None
        assert fake.seen[-1]["payload"] == {"decision": "use_measured"} and fake.seen[-1]["id"] == "mk1"
    finally:
        fake.stop()


def test_go_sends_then_reports_printing_and_done_later():
    fake, events = FakeMake(), []
    try:
        ad = adapter(fake, events)
        submit(ad)
        ok, r = ad.call("job.decision", {"job_id": "mk1", "decision": "go", "via": "voice"})
        assert ok and r["payload"]["status"] == "sending" and "Say stop" in r["payload"]["detail"]
        assert fake.seen[-1]["payload"] == {"decision": "go", "bed_confirmed": False}
        assert wait_for(lambda: len(events) >= 2)
        assert [e["payload"]["status"] for e in events] == ["printing", "done"]
        assert wait_for(lambda: not ad.watching)
    finally:
        fake.stop()


def test_plate_hold_comes_back_as_a_readback_and_go_confirms_the_plate():
    fake, events = FakeMake(plate_clear=False), []
    try:
        ad = adapter(fake, events)
        submit(ad)
        ad.call("job.decision", {"job_id": "mk1", "decision": "go"})
        assert wait_for(lambda: events)
        hold = events[0]
        assert hold["type"] == "job.readback" and "plate" in hold["payload"]["speech"]
        assert hold["payload"]["question"] is None             # so "go" works straight away
        ok, r = ad.call("job.decision", {"job_id": "mk1", "decision": "go"})
        assert fake.seen[-1]["payload"] == {"decision": "go", "bed_confirmed": True}
        assert wait_for(lambda: [e["payload"].get("status") for e in events[1:]] == ["printing", "done"])
    finally:
        fake.stop()


def test_stop_in_the_window_and_after_printing():
    fake, events = FakeMake(polls_to_send=1000, polls_to_done=1000), []
    try:
        ad = adapter(fake, events)
        submit(ad)
        ad.call("job.decision", {"job_id": "mk1", "decision": "go"})
        ok, r = ad.call("job.decision", {"job_id": "mk1", "decision": "stop"})
        assert r["payload"]["status"] == "stopped" and fake.jobs["mk1"]["state"] == "stopped"
        assert wait_for(lambda: not ad.watching) and events == []   # no second "stopped" announcement
        fake.jobs["mk1"]["state"] = "printing"
        ok, r = ad.call("job.decision", {"job_id": "mk1", "decision": "stop"})
        assert r["payload"]["status"] == "printing" and "ForgeGrid" in r["payload"]["detail"]
    finally:
        fake.stop()


def test_voice_edits_point_to_the_desk_and_unreachable_is_an_error():
    fake, events = FakeMake(), []
    try:
        ad = adapter(fake, events)
        submit(ad)
        ok, r = ad.call("job.decision", {"job_id": "mk1", "decision": "edit", "edits": {"width": "40"}})
        assert ok and r["payload"]["status"] == "needs_review" and "make page" in r["payload"]["detail"]
    finally:
        fake.stop()
    ok, r = makepart.Adapter({"endpoint": "http://127.0.0.1:9"}).call("job.submit", {"transcript": "x"})
    assert not ok and "could not be reached" in r["error"]
    ok, r = makepart.Adapter({"endpoint": None}).call("job.submit", {"transcript": "x"})
    assert not ok and "isn't connected" in r["error"]


def test_answer_words():
    assert makepart.answer_to_decision("Use mine") == "use_measured"
    assert makepart.answer_to_decision("go with my measurements") == "use_measured"
    assert makepart.answer_to_decision("use published") == "use_published"
    assert makepart.answer_to_decision("stop") == "stop"
    assert makepart.answer_to_decision("whatever") is None


MODS = {"make-a-part": {"title": "Make a part", "say": "make a part", "phrases": ["make a part"],
                        "endpoint": "http://x", "adapter": "makepart", "photos": {"min": 1, "max": 6},
                        "stop_say": "Stopped. Nothing was printed."}}


def test_flow_stop_after_printing_is_not_reported_as_stopped():
    s = flow.Session(json.loads(json.dumps(MODS)))
    s.module, s.phase, s.job_id = "make-a-part", "readback", "mk1"
    s.readback = {"job_id": "mk1", "speech": "Remote holder."}
    s._decision("stop")
    s.flush()
    s.on_job_result("decision", True, makepart._status("mk1", "printing", "It's already printing. Stop it from "
                                                                         "ForgeGrid or at the printer."))
    said = [m["payload"]["text"] for m in s.flush()[0] if m["type"] == "say"]
    assert said == ["It's already printing. Stop it from ForgeGrid or at the printer."]


def test_flow_sending_keeps_the_readback_open_for_stop():
    s = flow.Session(json.loads(json.dumps(MODS)))
    s.module, s.phase, s.job_id = "make-a-part", "readback", "mk1"
    s.readback = {"job_id": "mk1", "speech": "Remote holder."}
    s._decision("go")
    s.flush()
    s.on_job_result("decision", True, makepart._status("mk1", "sending", "Sending it. Say stop in the next few "
                                                                        "seconds to cancel."))
    assert s.phase == "readback"
    s._verb("stop")
    out, calls = s.flush()
    assert calls and calls[-1][0] == "decision" and calls[-1][2]["decision"] == "stop"


def test_conductor_routes_later_events(tmp_path, monkeypatch):
    import asyncio, importlib
    monkeypatch.setenv("GB_DATA", str(tmp_path))
    (tmp_path / "modules.json").write_text(json.dumps(MODS))
    monkeypatch.setenv("GB_MODULES", str(tmp_path / "modules.json"))
    import conductor
    conductor = importlib.reload(conductor)

    async def go():
        c = conductor.Conductor()
        sent = []

        async def send(t, p):
            sent.append((t, p))
        c.send = send
        s = c.session
        # On the job and waiting at the readback: the plate hold feeds the readback flow.
        s.module, s.phase, s.job_id = "make-a-part", "readback", "mk1"
        s.readback = {"job_id": "mk1", "speech": "Remote holder."}
        await c.on_module_event("make-a-part", {"type": "job.readback", "payload": {
            "job_id": "mk1", "speech": "The plate doesn't look empty. Clear it, then say go.", "question": None}})
        assert s.phase == "readback" and "plate" in s.readback["speech"]
        # Moved on: it is just said and pushed to the phone.
        s.phase, s.job_id = "idle", None
        sent.clear()
        await c.on_module_event("make-a-part", makepart._status("mk1", "done", "Remote holder is finished on the P1S."))
        assert ("say", {"text": "Remote holder is finished on the P1S.", "interrupt": False}) in sent
        assert any(t == "notify" for t, _ in sent)
        assert isinstance(c.adapter("make-a-part", MODS["make-a-part"], {}, asyncio.get_running_loop()),
                          makepart.Adapter)
    asyncio.run(go())


def test_retry_resends_the_same_job_id():
    s = flow.Session({"list-it": {"title": "List it", "say": "list it", "phrases": ["list it"], "endpoint": "http://x",
                                  "photos": {"min": 1, "max": 5}}})
    s.module, s.photos, s.text_parts = "list-it", [b"jpg"], ["blue mug"]
    s._submit()
    first = s.flush()[1][-1][2]["job_id"]
    s.on_job_result("submit", False, {"error": "it could not be reached (TimeoutError)"})
    s._verb("retry")
    again = s.flush()[1][-1][2]["job_id"]
    assert first and first == again
    s._reset()
    assert s.submit_id is None
