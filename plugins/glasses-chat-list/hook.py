"""Tell Glasses Bridge which chat just moved. Run by a hook: hook.py claude-code|antigravity

Never gets in the app's way: any failure is silent and it gives up after 2 seconds.
Claude Code adds a hook's output to the chat, so nothing is printed for it. Antigravity
requires JSON on stdout.
"""
import json
import os
import re
import sys
import urllib.request

URL = os.environ.get("GB_BRIDGE_URL", "https://evo-x1.taild0def2.ts.net:8796").rstrip("/")


def title_of(text):
    text = str(text or "")
    m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.S)
    if m:
        text = m.group(1)
    text = re.sub(r"<(\w+)[^>]*>.*?</\1>", " ", text, flags=re.S)    # wrappers the app adds
    return " ".join(text.split())[:80]


def report(app, data):
    """-> what to send, or None."""
    if app == "antigravity":
        cid, prompt = data.get("conversationId"), data.get("lastUserInput")
        folder = (data.get("workspacePaths") or [""])[0]
    else:
        cid, prompt = data.get("session_id"), data.get("prompt")
        folder = data.get("cwd")
    if not cid:
        return None
    name = re.split(r"[\\/]", str(folder or "").rstrip("\\/"))[-1]
    return {"app": app, "id": str(cid), "title": title_of(prompt), "project": name}


def main():
    app = sys.argv[1] if len(sys.argv) > 1 else "claude-code"
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
        # Scripted runs (workers, SDK jobs) aren't chats.
        scripted = app == "claude-code" and os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk")
        body = None if scripted else report(app, data)
        if body:
            req = urllib.request.Request(URL + "/chats/touch", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=2).close()
    except Exception:
        pass
    if app == "antigravity":
        print(json.dumps({"decision": "stop"} if "--stop" in sys.argv else {}))


if __name__ == "__main__":
    main()
