"""Saved glasses AI chats + unified project/chat feed across Antigravity, hooks, and glasses.

Every voice/text turn from Ask Any AI and Gemini Live is stored under data/ai_chats/ so Mike can
view the history on his phone and send follow-ups (typed, spoken, or with a glasses photo).
Live Antigravity projects and conversations are pulled from Helios agy-voice (:8794) when online,
and merged with PR 35's hook feed (chats.json) and saved glasses chats.

Standard library only.
"""
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

import chat_list
import logutil

_lock = threading.Lock()
SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SAFE_FILE = re.compile(r"^[A-Za-z0-9._-]{1,140}\.(jpg|jpeg|png)$")
KEEP_CHATS = 200
KEEP_MESSAGES = 200
DEFAULT_HELIOS_BASE = "https://mikes-helios.taild0def2.ts.net:8794"


def chats_dir(base=None):
    d = (Path(base) if base is not None else logutil.data_dir()) / "ai_chats"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean(value, limit):
    return " ".join(str(value or "").split())[:limit]


def _atomic_json(path, obj):
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _parse_ts(val):
    if isinstance(val, (int, float)):
        return int(val)
    s = str(val or "").strip()
    if not s:
        return 0
    try:
        # Handle nanosecond ISO timestamps like 2027-01-02T06:45:46.241307100Z
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return 0


def _index_path(base=None):
    return chats_dir(base) / "index.json"


def _chat_path(chat_id, base=None):
    if not SAFE_ID.match(str(chat_id or "")):
        return None
    return chats_dir(base) / f"{chat_id}.json"


def photo_file(chat_id, filename, base=None):
    if not SAFE_ID.match(str(chat_id or "")) or not SAFE_FILE.match(str(filename or "")):
        return None
    if not str(filename).startswith(f"{chat_id}_"):
        return None
    p = chats_dir(base) / filename
    return p if p.is_file() else None


def create_chat(assistant_name="gemini", title="", project="", app="glasses", base=None, now=None):
    """Create an empty saved glasses chat and register it in index.json."""
    ts = int(now if now is not None else time.time())
    cid = f"g-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(ts))}-{uuid.uuid4().hex[:6]}"
    asst = _clean(assistant_name or "gemini", 40).lower() or "gemini"
    app_name = _clean(app or "glasses", 40).lower() or "glasses"
    chat = {
        "id": cid,
        "source": "glasses",
        "app": app_name,
        "assistant": asst,
        "title": _clean(title, 80) or f"{asst.title()} chat",
        "project": _clean(project, 60),
        "created": ts,
        "updated": ts,
        "can_reply": True,
        "messages": [],
    }
    summary = _summary_of(chat)
    with _lock:
        _atomic_json(_chat_path(cid, base), chat)
        idx = _load_json(_index_path(base), [])
        if not isinstance(idx, list):
            idx = []
        idx.insert(0, summary)
        _atomic_json(_index_path(base), idx[:KEEP_CHATS])
    return chat


def _summary_of(chat):
    msgs = chat.get("messages") or []
    preview = ""
    for m in reversed(msgs):
        txt = _clean(m.get("text"), 120)
        if txt:
            preview = txt
            break
    return {
        "id": chat["id"],
        "source": "glasses",
        "app": chat.get("app") or "glasses",
        "assistant": chat.get("assistant") or "gemini",
        "title": chat.get("title") or "Glasses chat",
        "project": chat.get("project") or "",
        "updated": int(chat.get("updated") or 0),
        "message_count": len(msgs),
        "preview": preview,
        "can_reply": True,
    }


def append_turn(chat_id, user_text, assistant_text, assistant_name="gemini", model="",
                jpeg=None, project="", app="glasses", title="", base=None, now=None):
    """Save one user + assistant turn to a glasses chat (creating one if chat_id is missing)."""
    ts = int(now if now is not None else time.time())
    u_txt = str(user_text or "").strip()
    a_txt = str(assistant_text or "").strip()
    if not u_txt and not a_txt:
        return None
    asst = _clean(assistant_name or "gemini", 40).lower() or "gemini"

    with _lock:
        chat = None
        p = _chat_path(chat_id, base) if chat_id else None
        if p and p.is_file():
            loaded = _load_json(p, None)
            if isinstance(loaded, dict):
                chat = loaded
        if chat is None:
            cid = (chat_id if (chat_id and SAFE_ID.match(str(chat_id))) else
                   f"g-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(ts))}-{uuid.uuid4().hex[:6]}")
            p = _chat_path(cid, base)
            chat = {
                "id": cid,
                "source": "glasses",
                "app": _clean(app or "glasses", 40).lower() or "glasses",
                "assistant": asst,
                "title": _clean(title or u_txt, 80) or f"{asst.title()} chat",
                "project": _clean(project, 60),
                "created": ts,
                "updated": ts,
                "can_reply": True,
                "messages": [],
            }
        else:
            if not chat.get("title") or chat["title"].lower().endswith(" chat"):
                if u_txt:
                    chat["title"] = _clean(title or u_txt, 80)
            if project and not chat.get("project"):
                chat["project"] = _clean(project, 60)
            chat["assistant"] = asst

        msgs = chat.setdefault("messages", [])
        photo_name = None
        if jpeg:
            photo_name = f"{chat['id']}_{len(msgs) + 1:03d}.jpg"
            try:
                (chats_dir(base) / photo_name).write_bytes(jpeg)
            except OSError:
                photo_name = None

        if u_txt or photo_name:
            entry = {"role": "user", "text": u_txt[:8000], "at": ts}
            if photo_name:
                entry["photo"] = photo_name
            msgs.append(entry)
        if a_txt:
            entry = {"role": "assistant", "text": a_txt[:8000], "at": ts, "assistant": asst}
            if model:
                entry["model"] = _clean(model, 80)
            msgs.append(entry)

        if len(msgs) > KEEP_MESSAGES:
            del msgs[:-KEEP_MESSAGES]
        chat["updated"] = ts
        _atomic_json(p, chat)

        summary = _summary_of(chat)
        idx = _load_json(_index_path(base), [])
        if not isinstance(idx, list):
            idx = []
        idx = [r for r in idx if isinstance(r, dict) and r.get("id") != chat["id"]]
        idx.insert(0, summary)
        _atomic_json(_index_path(base), idx[:KEEP_CHATS])
        return summary


def list_saved_chats(base=None, limit=100):
    rows = _load_json(_index_path(base), [])
    if not isinstance(rows, list):
        return []
    rows = [r for r in rows if isinstance(r, dict) and r.get("id")]
    rows.sort(key=lambda r: int(r.get("updated") or 0), reverse=True)
    return rows[:limit]


def get_saved_chat(chat_id, base=None):
    p = _chat_path(chat_id, base)
    if not p or not p.is_file():
        return None
    data = _load_json(p, None)
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------- Helios Antigravity live bridge

def helios_base_url():
    """Base URL of Helios agy-voice (:8794). Empty string disables Helios calls (e.g. in tests)."""
    env = os.environ.get("GB_HELIOS_BASE_URL")
    if env is not None:
        return env.strip().rstrip("/")
    voice_url = os.environ.get("GB_HELIOS_VOICE_URL", "").strip()
    if voice_url:
        parsed = urllib.parse.urlsplit(voice_url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    return DEFAULT_HELIOS_BASE


def _helios_headers(extra=None):
    h = {"Accept": "application/json"}
    token = (os.environ.get("VOICE_BRIDGE_TOKEN") or "").strip()
    if token:
        h["Authorization"] = f"Bearer {token}"
        h["X-Voice-Bridge-Token"] = token
    if extra:
        h.update(extra)
    return h


def _helios_req(path, method="GET", payload=None, raw_bytes=None, headers=None, timeout=4.0):
    base = helios_base_url()
    if not base:
        raise RuntimeError("Helios bridge URL is disabled.")
    url = base + path
    h = _helios_headers(headers)
    data = raw_bytes
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    ctx = ssl.create_default_context() if url.lower().startswith("https://") else None
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        body = resp.read().decode("utf-8", "replace")
    return json.loads(body) if body.strip() else {}


def fetch_helios_projects(timeout=3.5):
    data = _helios_req("/api/projects", timeout=timeout)
    out = []
    for p in data.get("projects") or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        name = _clean(p.get("name") or pid, 80)
        if not pid or pid in ("outside-of-project", "default-cli-project", "swarm/swarm_board"):
            continue
        out.append({"app": "antigravity", "id": pid, "name": name, "path": str(p.get("path") or ""), "updated": 0})
    return out


def fetch_helios_chats(project_id=None, limit=40, projects=None, timeout=4.0):
    if projects is None:
        try:
            projects = fetch_helios_projects(timeout=timeout)
        except Exception:
            projects = []
    pmap = {p["id"]: p["name"] for p in projects}
    q = f"?project_id={urllib.parse.quote(project_id)}" if project_id else ""
    data = _helios_req(f"/api/conversations{q}", timeout=timeout)
    out = []
    for c in (data.get("conversations") or [])[:limit]:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        pid = str(c.get("projectId") or "")
        pname = pmap.get(pid, "")
        out.append({
            "id": str(c["id"]),
            "source": "antigravity",
            "app": "antigravity",
            "assistant": "antigravity",
            "title": _clean(c.get("title") or "Untitled Chat", 80),
            "project": pname,
            "project_id": pid if pid not in ("", "outside-of-project") else "",
            "updated": _parse_ts(c.get("updateTime")),
            "run_state": str(c.get("runState") or ""),
            "preview": "",
            "can_reply": True,
        })
    return out


def fetch_helios_history(cid, timeout=5.0):
    if not SAFE_ID.match(str(cid or "")):
        return None
    data = _helios_req(f"/api/conversations/{urllib.parse.quote(cid)}/history", timeout=timeout)
    msgs = []
    for m in data.get("messages") or []:
        if not isinstance(m, dict):
            continue
        text = str(m.get("text") or "").strip()
        if not text:
            continue
        msgs.append({
            "role": "user" if m.get("role") == "user" else "assistant",
            "text": text[:8000],
            "at": _parse_ts(m.get("ts")),
            "assistant": "antigravity" if m.get("role") != "user" else "",
            "model": _clean(m.get("model"), 80),
        })
    meta = data.get("thread_meta") if isinstance(data.get("thread_meta"), dict) else {}
    return {
        "id": cid,
        "source": "antigravity",
        "app": "antigravity",
        "assistant": "antigravity",
        "title": _clean(meta.get("title") or "Antigravity chat", 80),
        "project": _clean(meta.get("projectName") or "", 60),
        "project_id": str(meta.get("projectId") or ""),
        "can_reply": True,
        "messages": msgs,
    }


def upload_helios_photo(jpeg, filename=None, timeout=15.0):
    fname = filename or f"glasses-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
    return _helios_req(
        "/api/upload",
        method="POST",
        raw_bytes=jpeg,
        headers={"Content-Type": "image/jpeg", "X-Filename": fname},
        timeout=timeout,
    )


def find_helios_project(name_or_id, projects=None):
    needle = (name_or_id or "").strip().lower()
    if not needle:
        return None
    if projects is None:
        try:
            projects = fetch_helios_projects()
        except Exception:
            return None
    for p in projects:
        if p["id"].lower() == needle or p["name"].lower() == needle:
            return p
    for p in projects:
        if needle in p["name"].lower() or needle in p.get("path", "").lower():
            return p
    return None


def create_helios_chat(project=None, title=None, timeout=10.0):
    payload = {}
    if project:
        found = find_helios_project(project)
        payload["project_id"] = found["id"] if found else str(project)
    if title:
        payload["title"] = _clean(title, 80)
    data = _helios_req("/api/conversations", method="POST", payload=payload, timeout=timeout)
    conv = data.get("conversation") or {}
    return {
        "id": str(conv.get("id") or ""),
        "source": "antigravity",
        "app": "antigravity",
        "assistant": "antigravity",
        "title": _clean(conv.get("title") or title or "New Antigravity chat", 80),
        "project_id": str(conv.get("projectId") or payload.get("project_id") or ""),
        "can_reply": True,
        "messages": [],
    }


def send_to_helios(prompt, conversation_id=None, project=None, new_chat=False, jpeg=None,
                   session_key="", timeout=65.0):
    """Send a spoken/typed turn (and optional glasses photo) to real Antigravity on Helios."""
    text = str(prompt or "").strip()
    if not text:
        return {"error": "prompt is required"}
    photo_path = ""
    if jpeg:
        try:
            up = upload_helios_photo(jpeg)
            photo_path = str(up.get("path") or "").strip()
        except Exception:
            photo_path = ""
    full_text = text
    if photo_path:
        full_text = (f"{text}\n\n[Photo snapped from Mike's Meta glasses saved at: {photo_path} "
                     f"— inspect it with read_file]")

    cid = str(conversation_id or "").strip()
    proj_id = ""
    proj_name = ""
    if project and not cid:
        found = find_helios_project(project)
        if found:
            proj_id, proj_name = found["id"], found["name"]
    if (new_chat or not cid) and proj_id:
        try:
            created = create_helios_chat(project=proj_id, title=text[:60])
            if created.get("id"):
                cid = created["id"]
                new_chat = False
        except Exception:
            pass

    sess_key = session_key or (f"agy-{cid}" if cid else "gemini-live-antigravity")
    try:
        if new_chat and not cid:
            _helios_req("/api/glasses-voice/start", method="POST",
                        payload={"agent": "antigravity", "session_key": sess_key, "new_chat": True},
                        timeout=15.0)
        payload = {"session_key": sess_key, "text": full_text, "agent": "antigravity"}
        if cid:
            payload["conversation_id"] = cid
        if new_chat and not cid:
            payload["new_chat"] = True
        data = _helios_req("/api/glasses-voice/turn", method="POST", payload=payload, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
            detail = str(body.get("error") or body.get("spoken") or "").strip()
        except Exception:
            pass
        return {"error": (f"Helios Antigravity error (HTTP {e.code}): {detail}" if detail
                          else f"Helios Antigravity returned HTTP {e.code}")[:300]}
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as e:
        return {"error": f"Could not reach Antigravity on Helios: {getattr(e, 'reason', e)}"[:300]}
    except ValueError:
        return {"error": "Invalid JSON response from Antigravity on Helios."}

    if not isinstance(data, dict) or data.get("ok") is False:
        err = str((data or {}).get("error") or (data or {}).get("spoken") or "Antigravity failed").strip()
        return {"error": err[:300]}

    reply = str(data.get("reply") or data.get("spoken") or "").strip()
    out = {
        "agent": "antigravity",
        "assistant": "antigravity",
        "say": "Antigravity",
        "answer": reply,
        "reply": reply,
        "spoken": str(data.get("spoken") or reply).strip(),
        "saw_photo": bool(photo_path),
    }
    if photo_path:
        out["photo_path"] = photo_path
    if proj_id:
        out["project_id"] = proj_id
        out["project"] = proj_name
    for k in ("thread_id", "conversation_id", "session_id", "via"):
        if data.get(k):
            out[k] = data[k]
    if cid and "conversation_id" not in out:
        out["conversation_id"] = cid
    return out


# ---------------------------------------------------------------------- unified feed

def unified_feed(chat_list_path=None, base=None, include_helios=True, project_filter=None, app_filter=None, limit=80):
    """Merge Helios Antigravity + saved glasses chats + PR 35 hook feed into one sorted view."""
    helios_online = False
    helios_projects = []
    helios_chats = []
    if include_helios and helios_base_url():
        try:
            helios_projects = fetch_helios_projects(timeout=3.0)
            helios_chats = fetch_helios_chats(limit=40, projects=helios_projects, timeout=3.5)
            helios_online = True
        except Exception:
            helios_online = False

    saved = list_saved_chats(base=base, limit=100)
    hooks = chat_list.listing(chat_list_path) if chat_list_path else {"projects": [], "chats": []}

    # Deduplicate chats by (app, id); live Antigravity wins over hook Antigravity.
    seen = set()
    chats = []
    for c in helios_chats:
        key = (c["app"], c["id"])
        if key not in seen:
            seen.add(key)
            chats.append(c)
    for c in saved:
        key = (c.get("app", "glasses"), c["id"])
        if key not in seen:
            seen.add(key)
            chats.append(c)
    for c in hooks.get("chats") or []:
        key = (c.get("app", ""), c.get("id", ""))
        if not key[1] or key in seen:
            continue
        seen.add(key)
        chats.append({
            "id": c["id"],
            "source": "hook",
            "app": c.get("app") or "claude-code",
            "assistant": c.get("app") or "claude-code",
            "title": c.get("title") or "Untitled chat",
            "project": c.get("project") or "",
            "updated": int(c.get("updated") or 0),
            "preview": "",
            "can_reply": c.get("app") == "antigravity",
        })

    # Merge projects and update each project's recency from its newest chat.
    proj_map = {}
    for p in helios_projects:
        k = (p["app"], p["name"].lower())
        proj_map[k] = dict(p)
    for p in hooks.get("projects") or []:
        name = _clean(p.get("name"), 80)
        if not name:
            continue
        k = (p.get("app") or "claude-code", name.lower())
        cur = proj_map.get(k)
        upd = int(p.get("updated") or 0)
        if cur is None:
            proj_map[k] = {"app": k[0], "id": "", "name": name, "path": "", "updated": upd}
        else:
            cur["updated"] = max(int(cur.get("updated") or 0), upd)
    for c in chats:
        pname = _clean(c.get("project"), 80)
        if not pname:
            continue
        k = (c.get("app") or "glasses", pname.lower())
        upd = int(c.get("updated") or 0)
        cur = proj_map.get(k)
        if cur is None:
            proj_map[k] = {"app": k[0], "id": c.get("project_id", ""), "name": pname, "path": "", "updated": upd}
        else:
            cur["updated"] = max(int(cur.get("updated") or 0), upd)

    projects = sorted(proj_map.values(), key=lambda p: (-int(p.get("updated") or 0), p["name"].lower()))
    chats.sort(key=lambda c: int(c.get("updated") or 0), reverse=True)

    if project_filter:
        pf = project_filter.strip().lower()
        chats = [c for c in chats if pf in (c.get("project") or "").lower()]
    if app_filter:
        af = app_filter.strip().lower()
        chats = [c for c in chats if af in (c.get("app") or "").lower() or af in (c.get("assistant") or "").lower()]

    return {
        "helios_online": helios_online,
        "projects": projects[:30],
        "chats": chats[:limit],
    }
