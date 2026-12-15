"""Desk API: lets the Glasses tab in SPG show the live job and finish it.

  GET  /desk/state.json   phone link, video, phase, readback, live module, Read screen, newest jobs
  POST /desk/cmd          one action on the live job (same path as a voice command)
       {"action": "cmd", "name": "go"}             go, stop, later, cancel, repeat, ...
       {"action": "answer", "text": "Use mine"}     an answer, as if he said it
       {"action": "module", "name": "list-it"}      start a module
       {"action": "say", "text": "..."}             the glasses say this
       {"action": "read-screen"}                    Read screen now

Every call still needs an allowed Tailscale login (bridge.py). A browser page may call
from the origins in config "desk_origins" (default: SPG on EVO-X1). A POST that carries any
other Origin is refused, so another tailnet page can't press Go for him.
"""
import json

DEFAULT_ORIGINS = ("https://evo-x1.taild0def2.ts.net:8780",)
CMDS = {"wake", "go", "stop", "later", "cancel", "repeat", "status", "done", "undo", "photo"}
MAX_BODY = 4096
MAX_TEXT = 300


def origins(config):
    got = config.get("desk_origins")
    if isinstance(got, list):
        return tuple(str(o).rstrip("/") for o in got if o)
    return DEFAULT_ORIGINS


def cors_headers(origin, allowed):
    """CORS headers for an allowed Origin, else {} (same-origin and curl send no Origin)."""
    o = (origin or "").rstrip("/")
    if not o or o not in allowed:
        return {}
    return {"Access-Control-Allow-Origin": o, "Vary": "Origin",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "600"}


def _text(v):
    t = " ".join(str(v or "").split())
    if not t:
        raise ValueError("Say something first.")
    if len(t) > MAX_TEXT:
        raise ValueError(f"That's too long (over {MAX_TEXT} characters).")
    return t


def parse(body, modules=()):
    """Body bytes -> (kind, value). kind: "message" (conductor envelope), "say", "read-screen".
    Raises ValueError with a sentence for Mike when the action can't be taken."""
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        raise ValueError("The desk sent something that isn't JSON.")
    if not isinstance(d, dict):
        raise ValueError("The desk sent something that isn't an action.")
    a = d.get("action")
    if a == "cmd":
        name = str(d.get("name") or "").strip().lower()
        if name not in CMDS:
            raise ValueError(f"The glasses don't know the command '{name[:30]}'.")
        return "message", {"type": "cmd", "payload": {"name": name}}
    if a == "answer":
        return "message", {"type": "speech", "payload": {"text": _text(d.get("text")), "final": True}}
    if a == "module":
        name = str(d.get("name") or "")
        if name not in modules:
            raise ValueError(f"There's no module called '{name[:40]}'.")
        return "message", {"type": "cmd", "payload": {"name": "module", "arg": name}}
    if a == "say":
        return "say", _text(d.get("text"))
    if a == "read-screen":
        return "read-screen", None
    raise ValueError("Unknown desk action.")
