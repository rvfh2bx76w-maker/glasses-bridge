"""Helios middle-layer voice bridge for Meta AI glasses (via glasses-bridge).

Connects glasses-bridge's live 2-way voice mode directly to the OPEN desktop
Antigravity (AGY) and Hermes Agent sessions on Helios — NOT a separate
disconnected voice backend:

  - Antigravity (agent="antigravity"):
      * Discovers the live open AGY Desktop Language Server (hub_*.json).
      * Targets the active open AGY conversation (explicit id, most recent
        non-archived conversation, or creates one via CreateConversation).
      * PRIMARY path: injects the spoken turn via
        `language_server.exe agentapi send-message --as-user <cid> <text>`
        so it lands directly in the open Antigravity GUI thread.
      * FALLBACK path: `agy_bridge.run_agy_turn(..., conversation_id=cid)`.
      * Watches `~/.gemini/antigravity/brain/<cid>/.system_generated/logs/transcript.jsonl`
        for new PLANNER_RESPONSE entries and queues concise spoken updates.

  - Hermes (agent="hermes"):
      * Targets the active Hermes profile (default "orchestrator") and its
        most recent active session in state.db (or starts a fresh session).
      * Sends the spoken turn through `hermes_bridge.run_hermes_turn(...)`
        (`hermes --profile <p> chat --resume <sid> --format stream-json`)
        so it writes straight into Hermes's real state.db and GUI thread.
      * Records voice turns in agy-voice's local transcript store when
        mounted inside agy-voice so the desktop/browser voice UI stays synced.

Can be mounted directly onto agy-voice's Starlette app via `mount_routes(app)`
or run standalone with Python's standard library:
    python helios_voice_bridge.py --host 127.0.0.1 --port 8798
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

ANTIGRAVITY_HOME = Path.home() / ".gemini" / "antigravity"
DAEMON_DIR = ANTIGRAVITY_HOME / "daemon"
BRAIN_DIR = ANTIGRAVITY_HOME / "brain"
DEFAULT_LS_EXE = (
    Path.home()
    / "AppData"
    / "Local"
    / "Programs"
    / "antigravity"
    / "resources"
    / "bin"
    / "language_server.exe"
)
DEFAULT_HERMES_HOME = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "hermes"

DEFAULT_AGENT = "antigravity"
DEFAULT_HERMES_PROFILE = os.environ.get("GB_HERMES_PROFILE", "orchestrator")
MAX_SPEAK_CHARS = int(os.environ.get("GB_VOICE_MAX_CHARS", "520"))
AGY_REPLY_WAIT_S = float(os.environ.get("GB_AGY_REPLY_WAIT_S", "45.0"))
AUTH_TOKEN_ENV = "VOICE_BRIDGE_TOKEN"

_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#+\s*", re.MULTILINE)
_MD_BULLET_RE = re.compile(r"^\s*[-*•]\s+", re.MULTILINE)
_MD_BOLD_RE = re.compile(r"(\*\*|__|\*|~~)")
_WS_RE = re.compile(r"\s+")
_JOB_ID_RE = re.compile(r"\b(\d{8}T\d{6}Z-[0-9a-f]{6})\b")


def speakable(text: str, limit: int = MAX_SPEAK_CHARS) -> str:
    """Convert agent markdown output into short, natural speech for glasses TTS."""
    if not text:
        return ""
    s = str(text)
    s = _CODE_BLOCK_RE.sub(" (code omitted) ", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _INLINE_CODE_RE.sub(r"\1", s)
    s = _MD_HEADING_RE.sub("", s)
    s = _MD_BULLET_RE.sub("", s)
    s = _MD_BOLD_RE.sub("", s)
    s = _WS_RE.sub(" ", s).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    # Prefer cutting at a sentence boundary near the end.
    best = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if best >= int(limit * 0.5):
        return cut[: best + 1].strip() + " More is in the thread."
    return cut.rsplit(" ", 1)[0].strip() + ". More is in the thread."


def _normalize_agent(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in ("hermes", "voice-hermes", "hermes-desktop"):
        return "hermes"
    return "antigravity"


def _find_ls_exe() -> str | None:
    env_exe = os.environ.get("ANTIGRAVITY_LS_EXE", "").strip()
    if env_exe and Path(env_exe).is_file():
        return env_exe
    if DEFAULT_LS_EXE.is_file():
        return str(DEFAULT_LS_EXE)
    return shutil.which("language_server.exe")


def _default_discover_ls() -> tuple[str, str] | None:
    """Minimal standalone Antigravity Language Server discovery (hub_*.json)."""
    if not DAEMON_DIR.exists():
        return None
    hub_files = sorted(DAEMON_DIR.glob("hub_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in hub_files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            port = data.get("httpPort")
            csrf = data.get("csrfToken")
            if not (port and csrf):
                continue
            url = f"http://127.0.0.1:{port}/product.v1.ConversationService/ListConversations"
            req = urllib.request.Request(
                url,
                data=json.dumps({"pageSize": 1}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-antigravity-csrf-token": str(csrf),
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=1.5):
                return f"127.0.0.1:{port}", str(csrf)
        except Exception:
            continue
    return None


def _default_ls_call(method: str, payload: dict[str, Any], timeout: float = 6.0) -> dict[str, Any]:
    found = _default_discover_ls()
    if not found:
        raise RuntimeError("No active Antigravity Language Server found on Helios.")
    addr, csrf = found
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _transcript_path(conversation_id: str) -> Path:
    return BRAIN_DIR / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _read_new_planner_entries(path: Path, offset: int) -> tuple[list[str], int]:
    """Read new PLANNER_RESPONSE texts appended to AGY transcript.jsonl after offset."""
    if not path.is_file():
        return [], offset
    size = _file_size(path)
    if size < offset:
        offset = 0
    if size == offset:
        return [], offset
    texts: list[str] = []
    try:
        with path.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
            new_offset = offset + len(chunk)
    except OSError:
        return [], offset
    for raw_line in chunk.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if str(row.get("type") or "").upper() == "PLANNER_RESPONSE":
            content = row.get("content")
            if isinstance(content, str) and content.strip():
                texts.append(content.strip())
    return texts, new_offset


def _run_agentapi_send(conversation_id: str, text: str, timeout: float = 20.0) -> tuple[bool, str]:
    """Inject a user message straight into the open Antigravity Desktop conversation."""
    ls_exe = _find_ls_exe()
    if not ls_exe:
        return False, "language_server.exe not found"
    cmd = [ls_exe, "agentapi", "send-message", "--as-user", conversation_id, text]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return proc.returncode == 0, out
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _default_hermes_exe() -> str:
    winapps = (
        Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        / "Microsoft"
        / "WindowsApps"
        / "NousResearchInc.HermesAgent_sznbd6dv1j3v4"
        / "hermes.exe"
    )
    if winapps.is_file():
        return str(winapps)
    return shutil.which("hermes") or "hermes"


def _default_hermes_latest_session(profile: str, hermes_home: Path = DEFAULT_HERMES_HOME) -> tuple[str, str]:
    """Return (session_id, title) of the most recent active Hermes session."""
    db = (hermes_home / "state.db") if profile == "default" else (hermes_home / "profiles" / profile / "state.db")
    if not db.is_file():
        return "", ""
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
        row = con.execute(
            "SELECT id, title FROM sessions "
            "WHERE COALESCE(archived, 0) = 0 AND COALESCE(hidden, 0) = 0 "
            "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1"
        ).fetchone()
        if row:
            return str(row[0] or ""), str(row[1] or "").strip()
    except Exception:
        return "", ""
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return "", ""


@dataclass
class VoiceSession:
    session_key: str
    agent: str = DEFAULT_AGENT
    agy_conversation_id: str = ""
    agy_title: str = ""
    agy_transcript_offset: int = 0
    hermes_profile: str = DEFAULT_HERMES_PROFILE
    hermes_session_id: str = ""
    hermes_title: str = ""
    tracked_jobs: set[str] = field(default_factory=set)
    completed_jobs: set[str] = field(default_factory=set)
    updates: collections.deque[dict[str, Any]] = field(default_factory=collections.deque)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def current_thread(self) -> tuple[str, str]:
        if self.agent == "hermes":
            return self.hermes_session_id, self.hermes_title
        return self.agy_conversation_id, self.agy_title

    def to_dict(self) -> dict[str, Any]:
        tid, title = self.current_thread()
        return {
            "session_key": self.session_key,
            "agent": self.agent,
            "thread_id": tid,
            "thread_title": title,
            "agy_conversation_id": self.agy_conversation_id,
            "hermes_profile": self.hermes_profile,
            "hermes_session_id": self.hermes_session_id,
            "pending_updates": len(self.updates),
            "tracked_jobs": sorted(self.tracked_jobs - self.completed_jobs),
            "updated_at": self.updated_at,
        }


class VoiceBridgeManager:
    """Coordinates live 2-way voice turns with open AGY & Hermes desktop threads."""

    def __init__(
        self,
        agy_bridge_mod: Any = None,
        hermes_bridge_mod: Any = None,
        agentapi_sender: Callable[[str, str], tuple[bool, str]] | None = None,
        brain_dir: Path | None = None,
        on_mirror_event: Callable[[dict[str, Any]], None] | None = None,
        reply_wait_s: float = AGY_REPLY_WAIT_S,
        poll_interval_s: float = 0.25,
    ) -> None:
        self.agy = agy_bridge_mod
        self.hermes = hermes_bridge_mod
        self._agentapi_sender = agentapi_sender or _run_agentapi_send
        self.brain_dir = Path(brain_dir) if brain_dir is not None else BRAIN_DIR
        self.on_mirror_event = on_mirror_event
        self.reply_wait_s = reply_wait_s
        self.poll_interval_s = poll_interval_s
        self.sessions: dict[str, VoiceSession] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ AGY helpers
    def _agy_ls_alive(self) -> bool:
        try:
            if self.agy and hasattr(self.agy, "discover_ls"):
                return self.agy.discover_ls() is not None
            return _default_discover_ls() is not None
        except Exception:
            return False

    def _agy_list_conversations(self, limit: int = 20) -> list[dict[str, Any]]:
        if self.agy and hasattr(self.agy, "list_conversations"):
            return list(self.agy.list_conversations(None, limit))
        res = _default_ls_call("ListConversations", {"pageSize": limit, "includeArchived": False})
        out: list[dict[str, Any]] = []
        for c in res.get("conversations") or []:
            meta = c.get("metadata") or {}
            ann = c.get("annotations") or {}
            state = c.get("state") or {}
            out.append({
                "id": str(c.get("id") or ""),
                "title": (ann.get("title") or state.get("summary") or "Untitled Chat").strip(),
                "projectId": meta.get("projectId") or "outside-of-project",
                "runState": state.get("runState") or "RUN_STATE_IDLE",
                "updateTime": state.get("updateTime") or meta.get("createTime") or "",
            })
        return out

    def _agy_create_conversation(self, title: str = "Glasses Voice") -> dict[str, Any]:
        if self.agy and hasattr(self.agy, "create_conversation"):
            return dict(self.agy.create_conversation(None, title))
        res = _default_ls_call("CreateConversation", {"title": title})
        c = res.get("conversation") or {}
        ann = c.get("annotations") or {}
        state = c.get("state") or {}
        return {
            "id": str(c.get("id") or ""),
            "title": (ann.get("title") or state.get("summary") or title).strip(),
        }

    def _agy_transcript(self, cid: str) -> Path:
        return self.brain_dir / cid / ".system_generated" / "logs" / "transcript.jsonl"

    def _ensure_agy_thread(self, sess: VoiceSession, conversation_id: str = "", new_chat: bool = False) -> None:
        if conversation_id:
            sess.agy_conversation_id = conversation_id
            if not sess.agy_title:
                sess.agy_title = "Selected AGY Chat"
            sess.agy_transcript_offset = _file_size(self._agy_transcript(conversation_id))
            return
        if sess.agy_conversation_id and not new_chat:
            return
        if not new_chat:
            try:
                convs = self._agy_list_conversations(limit=10)
                if convs:
                    first = convs[0]
                    sess.agy_conversation_id = str(first.get("id") or "")
                    sess.agy_title = str(first.get("title") or "Active AGY Chat")
                    sess.agy_transcript_offset = _file_size(self._agy_transcript(sess.agy_conversation_id))
                    return
            except Exception:
                pass
        try:
            created = self._agy_create_conversation("Glasses Voice")
            sess.agy_conversation_id = str(created.get("id") or "")
            sess.agy_title = str(created.get("title") or "Glasses Voice")
            sess.agy_transcript_offset = _file_size(self._agy_transcript(sess.agy_conversation_id))
        except Exception:
            sess.agy_conversation_id = sess.agy_conversation_id or ""
            sess.agy_title = sess.agy_title or "Glasses Voice"

    def _mirror(self, event: dict[str, Any]) -> None:
        if self.on_mirror_event:
            try:
                self.on_mirror_event(event)
            except Exception:
                pass

    def _append_agy_voice(self, cid: str, role: str, text: str) -> None:
        if self.agy and hasattr(self.agy, "append_voice_message") and cid:
            try:
                self.agy.append_voice_message(cid, role, text, "glasses-voice")
            except Exception:
                pass

    # --------------------------------------------------------- Hermes helpers
    def _ensure_hermes_thread(
        self,
        sess: VoiceSession,
        profile: str = "",
        session_id: str = "",
        new_chat: bool = False,
    ) -> None:
        if profile:
            sess.hermes_profile = profile.strip() or DEFAULT_HERMES_PROFILE
        if not sess.hermes_profile:
            sess.hermes_profile = DEFAULT_HERMES_PROFILE
        if session_id:
            sess.hermes_session_id = session_id
            sess.hermes_title = sess.hermes_title or f"Hermes ({sess.hermes_profile})"
            return
        if new_chat:
            sess.hermes_session_id = f"new-{uuid.uuid4().hex[:8]}"
            sess.hermes_title = f"Glasses Voice ({sess.hermes_profile})"
            return
        if sess.hermes_session_id:
            return
        # Attach to the most recent active session for this profile.
        try:
            if self.hermes and hasattr(self.hermes, "list_sessions"):
                rows = self.hermes.list_sessions(sess.hermes_profile, 5)
                if rows:
                    sess.hermes_session_id = str(rows[0].get("id") or "")
                    sess.hermes_title = str(rows[0].get("title") or f"Hermes ({sess.hermes_profile})")
                    return
            sid, title = _default_hermes_latest_session(sess.hermes_profile)
            if sid:
                sess.hermes_session_id = sid
                sess.hermes_title = title or f"Hermes ({sess.hermes_profile})"
                return
        except Exception:
            pass
        sess.hermes_session_id = f"new-{uuid.uuid4().hex[:8]}"
        sess.hermes_title = f"Glasses Voice ({sess.hermes_profile})"

    def _run_hermes_turn_sync(self, sess: VoiceSession, text: str) -> dict[str, Any]:
        if self.hermes and hasattr(self.hermes, "run_hermes_turn"):
            return asyncio.run(
                self.hermes.run_hermes_turn(
                    text,
                    profile=sess.hermes_profile,
                    session_id=sess.hermes_session_id,
                    title=sess.hermes_title or "Glasses Voice",
                )
            )
        # Standalone CLI fallback into the real Hermes profile/session.
        cmd = [
            _default_hermes_exe(),
            "--profile",
            sess.hermes_profile,
            "chat",
            "--query-file",
            "-",
            "-Q",
            "--format",
            "stream-json",
        ]
        if sess.hermes_session_id and not sess.hermes_session_id.startswith("new-"):
            cmd.extend(["--resume", sess.hermes_session_id])
        else:
            cmd.extend(["-c", f"Glasses Voice #{uuid.uuid4().hex[:6]}", "--create-if-missing", "--source", "cli"])
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                cmd,
                input=text,
                capture_output=True,
                text=True,
                timeout=180,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
        except Exception as exc:
            return {"ok": False, "session_id": sess.hermes_session_id, "reply": f"Hermes error: {exc}"}
        sid = sess.hermes_session_id
        reply_parts: list[str] = []
        final_text = ""
        for line in (proc.stdout or "").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                ev = json.loads(s)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("session_id"):
                sid = str(ev["session_id"])
            etype = str(ev.get("type") or "").lower()
            if etype in ("delta", "text_delta", "content_delta"):
                d = ev.get("delta") or ev.get("text") or ev.get("content")
                if isinstance(d, str):
                    reply_parts.append(d)
            for k in ("response", "result", "final_response", "text", "content", "message"):
                v = ev.get(k)
                if isinstance(v, str) and v.strip() and etype in ("final", "done", "complete", "completed", "assistant", "result", ""):
                    final_text = v.strip()
                    break
        reply = final_text or "".join(reply_parts).strip() or (proc.stderr or "").strip() or "Done."
        return {"ok": proc.returncode == 0, "session_id": sid, "reply": reply}

    def _append_hermes_voice(self, sess: VoiceSession, role: str, text: str) -> None:
        if self.hermes and hasattr(self.hermes, "append_hermes_voice_message") and sess.hermes_session_id:
            try:
                self.hermes.append_hermes_voice_message(sess.hermes_profile, sess.hermes_session_id, role, text, "glasses-voice")
            except Exception:
                pass

    # ------------------------------------------------------------- Public API
    def status(self) -> dict[str, Any]:
        with self._lock:
            sessions = [s.to_dict() for s in self.sessions.values()]
        return {
            "ok": True,
            "service": "helios-voice-bridge",
            "agy_ls_connected": self._agy_ls_alive(),
            "agentapi_available": _find_ls_exe() is not None,
            "hermes_default_profile": DEFAULT_HERMES_PROFILE,
            "active_sessions": len(sessions),
            "sessions": sessions,
        }

    def get_or_create_session(self, session_key: str | None = None, agent: str | None = None) -> VoiceSession:
        key = (session_key or "").strip() or f"gv-{uuid.uuid4().hex[:8]}"
        with self._lock:
            sess = self.sessions.get(key)
            if sess is None:
                sess = VoiceSession(session_key=key, agent=_normalize_agent(agent))
                self.sessions[key] = sess
            elif agent:
                sess.agent = _normalize_agent(agent)
            sess.updated_at = time.time()
            return sess

    def start(
        self,
        agent: str | None = None,
        session_key: str | None = None,
        conversation_id: str = "",
        session_id: str = "",
        profile: str = "",
        new_chat: bool = False,
    ) -> dict[str, Any]:
        sess = self.get_or_create_session(session_key, agent)
        with sess.lock:
            sess.agent = _normalize_agent(agent or sess.agent)
            if sess.agent == "hermes":
                self._ensure_hermes_thread(sess, profile=profile, session_id=session_id, new_chat=new_chat)
                label = f"Hermes ({sess.hermes_profile})"
                greeting = f"Connected to {label}."
            else:
                self._ensure_agy_thread(sess, conversation_id=conversation_id, new_chat=new_chat)
                label = sess.agy_title or "Antigravity"
                greeting = f"Connected to Antigravity, thread {label}."
            sess.updated_at = time.time()
            return {
                "ok": True,
                **sess.to_dict(),
                "spoken": speakable(greeting),
            }

    def switch(
        self,
        session_key: str,
        agent: str | None = None,
        profile: str = "",
        new_chat: bool = False,
        conversation_id: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        return self.start(
            agent=agent,
            session_key=session_key,
            conversation_id=conversation_id,
            session_id=session_id,
            profile=profile,
            new_chat=new_chat,
        )

    def end(self, session_key: str) -> dict[str, Any]:
        with self._lock:
            removed = self.sessions.pop((session_key or "").strip(), None)
        return {
            "ok": True,
            "ended": removed is not None,
            "session_key": session_key,
            "spoken": "Ending voice session.",
        }

    def turn(
        self,
        session_key: str,
        text: str,
        agent: str | None = None,
        profile: str = "",
        conversation_id: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        cleaned = (text or "").strip()
        if not cleaned:
            return {"ok": False, "error": "Empty utterance.", "spoken": "I didn't catch that."}
        sess = self.get_or_create_session(session_key, agent)
        with sess.lock:
            if agent:
                sess.agent = _normalize_agent(agent)
            sess.updated_at = time.time()
            if sess.agent == "hermes":
                return self._turn_hermes(sess, cleaned, profile=profile, session_id=session_id)
            return self._turn_agy(sess, cleaned, conversation_id=conversation_id)

    def _turn_agy(self, sess: VoiceSession, text: str, conversation_id: str = "") -> dict[str, Any]:
        self._ensure_agy_thread(sess, conversation_id=conversation_id)
        cid = sess.agy_conversation_id
        via = "agentapi"
        reply = ""
        ok = False

        if cid:
            tpath = self._agy_transcript(cid)
            sess.agy_transcript_offset = _file_size(tpath)
            self._append_agy_voice(cid, "user", text)
            self._mirror({"type": "voice_turn", "agent": "antigravity", "role": "user", "thread_id": cid, "text": text})
            ok, out = self._agentapi_sender(cid, text)
            if ok:
                # Wait briefly for a live PLANNER_RESPONSE written to the open thread's transcript.
                deadline = time.monotonic() + self.reply_wait_s
                while time.monotonic() < deadline:
                    entries, new_off = _read_new_planner_entries(tpath, sess.agy_transcript_offset)
                    if entries:
                        sess.agy_transcript_offset = new_off
                        reply = entries[-1]
                        if len(entries) > 1:
                            for earlier in entries[:-1]:
                                sess.updates.append({
                                    "agent": "antigravity",
                                    "thread_id": cid,
                                    "text": earlier,
                                    "spoken": speakable(earlier),
                                    "ts": time.time(),
                                })
                        break
                    time.sleep(self.poll_interval_s)
                if not reply:
                    # Agent accepted the message and is still working in the open GUI thread.
                    reply = "Sent to Antigravity. It's working in your open thread; I'll read updates as they arrive."
            else:
                # Fallback to agy CLI if agentapi isn't available or couldn't reach the GUI thread.
                via = "agy_cli"
                if self.agy and hasattr(self.agy, "run_agy_turn"):
                    res = asyncio.run(self.agy.run_agy_turn(text, conversation_id=cid))
                    ok = bool(res.get("ok"))
                    if res.get("conversation_id"):
                        sess.agy_conversation_id = str(res["conversation_id"])
                    reply = str(res.get("reply") or "")
                else:
                    reply = f"Could not reach the open Antigravity thread: {out}"
        else:
            ok = False
            via = "none"
            reply = "No open Antigravity conversation was found on Helios."

        if reply:
            self._append_agy_voice(sess.agy_conversation_id, "assistant", reply)
            self._mirror({
                "type": "voice_turn",
                "agent": "antigravity",
                "role": "assistant",
                "thread_id": sess.agy_conversation_id,
                "text": reply,
            })

        return {
            "ok": ok,
            **sess.to_dict(),
            "via": via,
            "reply": reply,
            "spoken": speakable(reply),
            "queued_updates": self._drain_updates(sess),
        }

    def _turn_hermes(self, sess: VoiceSession, text: str, profile: str = "", session_id: str = "") -> dict[str, Any]:
        self._ensure_hermes_thread(sess, profile=profile, session_id=session_id)
        old_sid = sess.hermes_session_id
        self._append_hermes_voice(sess, "user", text)
        self._mirror({
            "type": "voice_turn",
            "agent": "hermes",
            "profile": sess.hermes_profile,
            "role": "user",
            "thread_id": old_sid,
            "text": text,
        })
        res = self._run_hermes_turn_sync(sess, text)
        ok = bool(res.get("ok"))
        new_sid = str(res.get("session_id") or "")
        if new_sid:
            if old_sid.startswith("new-") and old_sid != new_sid and self.hermes and hasattr(self.hermes, "migrate_voice_transcript"):
                try:
                    self.hermes.migrate_voice_transcript(sess.hermes_profile, old_sid, new_sid)
                except Exception:
                    pass
            sess.hermes_session_id = new_sid
        reply = str(res.get("reply") or ("Done." if ok else "Hermes returned no reply.")).strip()
        for jid in _JOB_ID_RE.findall(reply):
            sess.tracked_jobs.add(jid)
        self._append_hermes_voice(sess, "assistant", reply)
        self._mirror({
            "type": "voice_turn",
            "agent": "hermes",
            "profile": sess.hermes_profile,
            "role": "assistant",
            "thread_id": sess.hermes_session_id,
            "text": reply,
        })
        return {
            "ok": ok,
            **sess.to_dict(),
            "via": "hermes_cli",
            "reply": reply,
            "spoken": speakable(reply),
            "queued_updates": self._drain_updates(sess),
        }

    def _drain_updates(self, sess: VoiceSession) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while sess.updates:
            items.append(sess.updates.popleft())
        return items

    def poll(self, session_key: str) -> dict[str, Any]:
        """Collect any new async replies from open AGY transcripts or dispatched Hermes jobs."""
        with self._lock:
            sess = self.sessions.get((session_key or "").strip())
        if sess is None:
            return {"ok": False, "error": "Unknown session.", "updates": []}
        with sess.lock:
            # 1. Watch open AGY thread transcript for async PLANNER_RESPONSE updates.
            if sess.agy_conversation_id:
                tpath = self._agy_transcript(sess.agy_conversation_id)
                entries, new_off = _read_new_planner_entries(tpath, sess.agy_transcript_offset)
                if entries:
                    sess.agy_transcript_offset = new_off
                    for entry in entries:
                        sess.updates.append({
                            "agent": "antigravity",
                            "thread_id": sess.agy_conversation_id,
                            "text": entry,
                            "spoken": speakable(entry),
                            "ts": time.time(),
                        })
            # 2. Check tracked Hermes dispatch jobs if hermes_bridge is attached.
            if self.hermes and hasattr(self.hermes, "job_status"):
                pending_jobs = sorted(sess.tracked_jobs - sess.completed_jobs)
                for jid in pending_jobs[:3]:
                    try:
                        st = asyncio.run(self.hermes.job_status(jid))
                        out = str(st.get("output") or "")
                        if any(k in out.lower() for k in ("status: done", "status: failed", "status: cancelled")):
                            sess.completed_jobs.add(jid)
                            sess.updates.append({
                                "agent": "hermes",
                                "job_id": jid,
                                "text": out,
                                "spoken": speakable(f"Job {jid[-6:]} update: {out}"),
                                "ts": time.time(),
                            })
                    except Exception:
                        continue
            updates = self._drain_updates(sess)
            return {"ok": True, **sess.to_dict(), "updates": updates}


# ------------------------------------------------------------ Auth helper
def _check_auth(headers: dict[str, str] | Any) -> bool:
    expected = os.environ.get(AUTH_TOKEN_ENV, "").strip()
    if not expected:
        return True
    auth = ""
    tok = ""
    for k, v in headers.items():
        lk = k.lower()
        if lk == "authorization":
            auth = str(v)
        elif lk == "x-voice-bridge-token":
            tok = str(v).strip()
    if tok and tok == expected:
        return True
    if auth.lower().startswith("bearer ") and auth[7:].strip() == expected:
        return True
    return False


# ------------------------------------------------------------ Starlette mount
def mount_routes(app: Any, manager: VoiceBridgeManager) -> None:
    """Mount /api/glasses-voice/* routes onto agy-voice's Starlette app."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    def _deny() -> JSONResponse:
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)

    async def gv_status(request: Request) -> JSONResponse:
        if not _check_auth(request.headers):
            return _deny()
        return JSONResponse(await asyncio.to_thread(manager.status))

    async def gv_start(request: Request) -> JSONResponse:
        if not _check_auth(request.headers):
            return _deny()
        body = await request.json() if await request.body() else {}
        res = await asyncio.to_thread(
            manager.start,
            body.get("agent"),
            body.get("session_key"),
            str(body.get("conversation_id") or ""),
            str(body.get("session_id") or ""),
            str(body.get("profile") or ""),
            bool(body.get("new_chat")),
        )
        return JSONResponse(res)

    async def gv_turn(request: Request) -> JSONResponse:
        if not _check_auth(request.headers):
            return _deny()
        body = await request.json()
        res = await asyncio.to_thread(
            manager.turn,
            str(body.get("session_key") or ""),
            str(body.get("text") or ""),
            body.get("agent"),
            str(body.get("profile") or ""),
            str(body.get("conversation_id") or ""),
            str(body.get("session_id") or ""),
        )
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def gv_poll(request: Request) -> JSONResponse:
        if not _check_auth(request.headers):
            return _deny()
        key = request.query_params.get("session_key") or ""
        return JSONResponse(await asyncio.to_thread(manager.poll, key))

    async def gv_switch(request: Request) -> JSONResponse:
        if not _check_auth(request.headers):
            return _deny()
        body = await request.json()
        res = await asyncio.to_thread(
            manager.switch,
            str(body.get("session_key") or ""),
            body.get("agent"),
            str(body.get("profile") or ""),
            bool(body.get("new_chat")),
            str(body.get("conversation_id") or ""),
            str(body.get("session_id") or ""),
        )
        return JSONResponse(res)

    async def gv_end(request: Request) -> JSONResponse:
        if not _check_auth(request.headers):
            return _deny()
        body = await request.json() if await request.body() else {}
        return JSONResponse(await asyncio.to_thread(manager.end, str(body.get("session_key") or "")))

    app.routes.extend([
        Route("/api/glasses-voice/status", gv_status, methods=["GET"]),
        Route("/api/glasses-voice/start", gv_start, methods=["POST"]),
        Route("/api/glasses-voice/turn", gv_turn, methods=["POST"]),
        Route("/api/glasses-voice/poll", gv_poll, methods=["GET"]),
        Route("/api/glasses-voice/switch", gv_switch, methods=["POST"]),
        Route("/api/glasses-voice/end", gv_end, methods=["POST"]),
    ])


# ------------------------------------------------------------ Standalone HTTP
def make_handler(manager: VoiceBridgeManager) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if not _check_auth(self.headers):
                return self._send(401, {"ok": False, "error": "Unauthorized"})
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/health", "/api/glasses-voice/status"):
                return self._send(200, manager.status())
            if parsed.path == "/api/glasses-voice/poll":
                qs = urllib.parse.parse_qs(parsed.query)
                key = (qs.get("session_key") or [""])[0]
                return self._send(200, manager.poll(key))
            return self._send(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not _check_auth(self.headers):
                return self._send(401, {"ok": False, "error": "Unauthorized"})
            path = urllib.parse.urlparse(self.path).path
            try:
                body = self._body()
            except ValueError:
                return self._send(400, {"ok": False, "error": "Invalid JSON"})
            if path == "/api/glasses-voice/start":
                return self._send(200, manager.start(
                    body.get("agent"),
                    body.get("session_key"),
                    str(body.get("conversation_id") or ""),
                    str(body.get("session_id") or ""),
                    str(body.get("profile") or ""),
                    bool(body.get("new_chat")),
                ))
            if path == "/api/glasses-voice/turn":
                res = manager.turn(
                    str(body.get("session_key") or ""),
                    str(body.get("text") or ""),
                    body.get("agent"),
                    str(body.get("profile") or ""),
                    str(body.get("conversation_id") or ""),
                    str(body.get("session_id") or ""),
                )
                return self._send(200 if res.get("ok") else 400, res)
            if path == "/api/glasses-voice/switch":
                return self._send(200, manager.switch(
                    str(body.get("session_key") or ""),
                    body.get("agent"),
                    str(body.get("profile") or ""),
                    bool(body.get("new_chat")),
                    str(body.get("conversation_id") or ""),
                    str(body.get("session_id") or ""),
                ))
            if path == "/api/glasses-voice/end":
                return self._send(200, manager.end(str(body.get("session_key") or "")))
            return self._send(404, {"ok": False, "error": "Not found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Helios middle-layer voice bridge for glasses-bridge")
    parser.add_argument("--host", default=os.environ.get("GB_VOICE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("GB_VOICE_PORT", "8798")))
    args = parser.parse_args()
    mgr = VoiceBridgeManager()
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(mgr))
    print(f"helios-voice-bridge listening on {args.host}:{args.port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
