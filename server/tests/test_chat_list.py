import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import chat_list

HOOK = Path(__file__).resolve().parents[2] / "plugins" / "glasses-chat-list" / "hook.py"
spec = importlib.util.spec_from_file_location("chat_hook", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


def test_newest_first_and_first_title_kept(tmp_path):
    f = tmp_path / "chats.json"
    assert chat_list.touch(f, {"app": "antigravity", "id": "a", "title": "First", "project": "p"}, now=10)
    assert chat_list.touch(f, {"app": "claude-code", "id": "b", "title": "Other"}, now=20)
    assert chat_list.touch(f, {"app": "antigravity", "id": "a", "title": "Later message"}, now=30)
    got = chat_list.listing(f)
    assert [(c["id"], c["title"]) for c in got["chats"]] == [("a", "First"), ("b", "Other")]
    assert got["projects"] == [{"app": "antigravity", "name": "p", "updated": 30}]


def test_bad_reports_are_refused(tmp_path):
    f = tmp_path / "chats.json"
    for body in (None, [], {"app": "gemini", "id": "x"}, {"app": "antigravity"}):
        assert not chat_list.touch(f, body)
    assert chat_list.listing(f) == {"projects": [], "chats": []}


def test_hook_reads_each_apps_fields():
    a = hook.report("antigravity", {"conversationId": "c", "workspacePaths": ["D:\\work\\Game"],
                                    "lastUserInput": "<USER_REQUEST>\nfix it\n</USER_REQUEST><x>noise</x>"})
    assert a == {"app": "antigravity", "id": "c", "title": "fix it", "project": "Game"}
    c = hook.report("claude-code", {"session_id": "s", "cwd": "/home/m/repo/", "prompt": "hello"})
    assert (c["id"], c["title"], c["project"]) == ("s", "hello", "repo")


def test_hook_never_blocks_the_app():
    env = {"GB_BRIDGE_URL": "http://127.0.0.1:1", "PATH": "", "SYSTEMROOT": "C:\\Windows"}
    for args, out in ((["claude-code"], ""), (["antigravity"], "{}"), (["antigravity", "--stop"], '{"decision": "stop"}')):
        r = subprocess.run([sys.executable, str(HOOK), *args], input=json.dumps({"session_id": "s"}),
                           capture_output=True, text=True, env=env, timeout=20)
        assert (r.returncode, r.stdout.strip()) == (0, out)


def test_bridge_routes(tmp_path):
    import asyncio
    from testkit import Service, Stub

    async def ask(port, head, body=b"", login=Service.LOGIN, extra=""):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(f"{head} HTTP/1.1\r\nTailscale-User-Login: {login}\r\n{extra}"
                f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        data = await r.read()
        w.close()
        return int(data.split()[1]), data.partition(b"\r\n\r\n")[2]

    async def go(port):
        body = json.dumps({"app": "antigravity", "id": "a", "title": "T"}).encode()
        assert (await ask(port, "POST /chats/touch", body))[0] == 200
        assert (await ask(port, "POST /chats/touch", b"nope"))[0] == 400
        assert (await ask(port, "POST /chats/touch", body, extra="Origin: https://x\r\n"))[0] == 405
        assert (await ask(port, "GET /chats.json", login="other@x"))[0] == 403
        status, out = await ask(port, "GET /chats.json")
        assert status == 200 and json.loads(out)["chats"][0]["title"] == "T"

    stub = Stub()
    svc = Service(stub, folder=tmp_path).start()
    try:
        asyncio.run(go(svc.port))
    finally:
        svc.stop()
        stub.stop()
