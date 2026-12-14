"""Per-module model router for the glasses conductor.

models.json says, for each module and each job ("intent", "ask", ...), which models to try in order.
A model is {provider, model}. Providers are OpenAI-compatible chat endpoints:

  estate      Mike's estate LLM gateway on EVO-X1 (local models; Arch-Router picks with model "auto")
  openrouter  Claude and Gemini through OpenRouter; key read from the vault by name, never stored here
  anthropic / gemini   direct APIs, used only if their key names are added to the vault

Swap a module's model by editing models.json; the file is re-read when it changes.
The talking itself (speech-to-text on the glasses, text-to-speech on the iPhone) never comes here,
so local models are only used for the thinking.
"""
import json, os, re, subprocess, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
_cache = {"mtime": None, "data": None}
_keys = {}


def config():
    p = Path(os.environ.get("GB_MODELS", HERE / "models.json"))
    m = p.stat().st_mtime
    if _cache["mtime"] != m:
        _cache["data"] = json.loads(p.read_text(encoding="utf-8"))
        _cache["mtime"] = m
    return _cache["data"]


def secret(name: str) -> str:
    """Read a key from the estate vault by name (cached in memory only)."""
    if name in _keys:
        return _keys[name]
    client = Path(os.environ.get("USERPROFILE", "")) / "Tools" / "secrets-vault-client"
    sys.path.insert(0, str(client))
    try:
        import tailnet_vault  # type: ignore
        _keys[name] = tailnet_vault.get_secret(name)
    finally:
        sys.path.remove(str(client))
    return _keys[name]


def chat(target: dict, messages: list, max_tokens=200, timeout=None) -> str:
    cfg = config()
    prov = cfg["providers"][target["provider"]]
    headers = {"Content-Type": "application/json"}
    if prov.get("key_secret"):
        headers["Authorization"] = "Bearer " + secret(prov["key_secret"])
    body = {"model": target["model"], "messages": messages, "max_tokens": max_tokens, "temperature": 0}
    req = urllib.request.Request(prov["base"].rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout or prov.get("timeout", 20)) as r:
        out = json.loads(r.read())
    return out["choices"][0]["message"]["content"] or ""


def targets(module: str, job: str):
    cfg = config()
    mod = cfg.get("modules", {}).get(module, {})
    return mod.get(job) or cfg.get("default", {}).get(job) or []


def run(module: str, job: str, messages: list, **kw):
    """Try each target in order; returns (text, target) or raises the last error."""
    last = None
    for t in targets(module, job):
        try:
            return chat(t, messages, **kw), t
        except Exception as e:          # next target
            last = e
    raise RuntimeError(f"no model answered for {module}/{job}: {last}")


INTENT_PROMPT = """You turn one spoken sentence into a command for a {title} draft that is waiting for a decision.
Allowed intents: {allowed}. "edit" needs an "edits" object using only these keys: price (number), title (string),
condition (string), shipping_mode ("free"|"buyer"|"pickup"), answer (string).
Set title only when he says to change or call the title something. Anything else he adds about the item
(what's included, a flaw) goes in "answer" as his own words.
Reply with JSON only, for example {{"intent":"edit","edits":{{"price":45}}}} or {{"intent":"go"}}.
If the sentence is none of these, reply {{"intent":"unknown"}}."""


def classify(module: str, title: str, text: str, allowed: list) -> dict:
    msgs = [{"role": "system", "content": INTENT_PROMPT.format(title=title, allowed=", ".join(allowed))},
            {"role": "user", "content": text}]
    out, _ = run(module, "intent", msgs, max_tokens=80, timeout=8)
    m = re.search(r"\{.*\}", out, re.S)
    try:
        res = json.loads(m.group(0)) if m else {}
    except ValueError:
        res = {}
    if res.get("intent") not in set(allowed) | {"unknown"}:
        res = {"intent": "unknown"}
    return res


if __name__ == "__main__":
    # python router.py list-it "make it forty bucks"
    t0 = time.time()
    print(classify(sys.argv[1], sys.argv[1], " ".join(sys.argv[2:]), ["go", "stop", "later", "repeat", "edit"]),
          f"{time.time() - t0:.1f}s")
