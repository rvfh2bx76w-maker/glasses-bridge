"""The recent AI chats, as reported by hooks in the apps (plugins/glasses-chat-list).

Only a title, app, project and time are kept, never the conversation.
"""
import json
import threading
import time
from pathlib import Path

APPS = {"antigravity", "claude-code"}
KEEP = 200
_lock = threading.Lock()


def _load(path):
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
        return got if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def _clean(v, limit):
    return " ".join(str(v or "").split())[:limit]


def touch(path, body, now=None):
    """Note that a chat just moved. -> False when the report isn't usable."""
    if not isinstance(body, dict) or body.get("app") not in APPS or not _clean(body.get("id"), 100):
        return False
    new = {"app": body["app"], "id": _clean(body["id"], 100), "title": _clean(body.get("title"), 80),
           "project": _clean(body.get("project"), 60), "updated": int(now or time.time())}
    with _lock:
        rows = _load(path)
        old = next((r for r in rows if r.get("app") == new["app"] and r.get("id") == new["id"]), None)
        if old:
            rows.remove(old)
            new["title"] = old.get("title") or new["title"]      # a chat keeps its first name
            new["project"] = new["project"] or old.get("project", "")
        rows.insert(0, new)
        tmp = Path(path).with_suffix(".tmp")
        tmp.write_text(json.dumps(rows[:KEEP], ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    return True


def listing(path):
    """-> {"projects": [...], "chats": [...]}, both newest first."""
    rows = sorted(_load(path), key=lambda r: r.get("updated", 0), reverse=True)
    projects = {}
    for r in rows:
        if r.get("project"):
            projects.setdefault((r["app"], r["project"]),
                                {"app": r["app"], "name": r["project"], "updated": r["updated"]})
    return {"projects": list(projects.values()), "chats": rows}
