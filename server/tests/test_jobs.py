import jobs


def st(phase, module="list-it", **kw):
    return {"phase": phase, "module": module if phase != "idle" else None, "photos": 0, **kw}


def test_list_it_job_life(tmp_path):
    sent = []
    b = jobs.JobBook(tmp_path, publish=sent.append, titles={"list-it": "List it"})
    b.observe("out", "state", st("choose", module=None))
    assert b.list() == []                       # nothing chosen yet, no job
    b.observe("out", "state", st("capture"))
    b.observe("in", "photo.jpeg", b"\xff\xd8jpeg")
    b.observe("out", "state", st("describe", photos=1))
    b.observe("in", "speech", {"text": "blue mug", "final": True})
    b.observe("out", "state", st("readback", job_id="J1", question="Go?"))
    b.observe("out", "say", {"text": "Blue mug, 12 dollars."})
    b.observe("in", "module.reply", {"ok": True, "kind": "decision",
                                     "reply": {"type": "job.status",
                                               "payload": {"status": "ready", "detail": "Ready to post."}}})
    b.observe("out", "state", st("idle"))
    [j] = b.list()
    assert j["status"] == "done" and j["title"] == "List it"
    kinds = [s["kind"] for s in j["steps"]]
    assert "photo" in kinds and "heard" in kinds and "readback" in kinds
    assert b.file(j["id"], "photo-1.jpg").read_bytes().startswith(b"\xff\xd8")
    assert b.file(j["id"], "job.json") is None and b.file(j["id"], "../x") is None
    assert sent and sent[-1]["status"] == "done"


def test_parked_job_is_reused(tmp_path):
    b = jobs.JobBook(tmp_path)
    b.observe("out", "state", st("readback", job_id="J1"))
    b.observe("out", "state", st("idle", parked=True))
    assert b.list()[0]["status"] == "waiting"
    b.observe("out", "state", st("readback", job_id="J1"))
    assert len(b.list()) == 1


def test_restart_marks_running_jobs_stopped(tmp_path):
    b = jobs.JobBook(tmp_path)
    b.observe("out", "state", st("working"))
    again = jobs.JobBook(tmp_path)
    [j] = again.list()
    assert j["status"] == "stopped"


def test_prune_keeps_newest(tmp_path):
    t = [1000.0]
    b = jobs.JobBook(tmp_path, clock=lambda: t[0])
    for i in range(12):
        t[0] += 1
        b.observe("out", "state", st("capture"))
        b.observe("out", "state", st("idle"))
    b.prune(keep=5)
    assert len(b.list(100)) == 5


def test_splitter_handles_streams_without_delimiters(tmp_path):
    import shutil, pytest, testkit
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    clip = testkit.make_screen_clip(folder=tmp_path).read_bytes()
    plain = b"".join(b"\x00\x00\x00\x01" + n for n in testkit.nal_units(clip) if ((n[0] >> 1) & 0x3F) != 35)
    _, with_aud = testkit.access_units(clip)
    _, without = testkit.access_units(plain)
    assert len(with_aud) == len(without) == 45


def test_needs_lists_live_and_parked_waiting_jobs(tmp_path):
    b = jobs.JobBook(tmp_path, titles={"list-it": "List it", "make-a-part": "Make a part"})
    b.observe("out", "state", st("capture"))
    b.observe("out", "state", st("readback", job_id="J1", question="Use your size or the published one?"))
    [n] = b.needs()
    assert n["module"] == "list-it" and n["question"].startswith("Use your size")
    b.observe("out", "state", st("idle", parked=True))           # "later": saved, still his to finish
    assert [x["module"] for x in b.needs()] == ["list-it"]
    b.observe("out", "state", st("capture", module="make-a-part"))
    b.observe("out", "state", st("idle"))                         # stopped: not waiting on him
    assert [x["module"] for x in b.needs()] == ["list-it"]
    again = jobs.JobBook(tmp_path)                                # after a restart nothing is live
    assert again.needs() == []
