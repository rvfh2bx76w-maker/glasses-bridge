"""One rotating log for the whole bridge service (data/bridge.log, 2 MB x 5)."""
import logging, logging.handlers, os, sys, time
from pathlib import Path

_logger = None


def data_dir() -> Path:
    d = Path(os.environ.get("GB_DATA") or (Path(__file__).resolve().parent.parent / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get():
    global _logger
    if _logger is None:
        lg = logging.getLogger("glasses-bridge")
        lg.setLevel(logging.INFO)
        lg.propagate = False
        h = logging.handlers.RotatingFileHandler(data_dir() / "bridge.log", maxBytes=2_000_000,
                                                 backupCount=5, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        lg.addHandler(h)
        if sys.stdout is not None and sys.stdout.isatty():
            s = logging.StreamHandler(sys.stdout)
            s.setFormatter(h.formatter)
            lg.addHandler(s)
        _logger = lg
    return _logger


def log(tag: str, msg: str):
    try:
        _get().info(f"[{tag}] {msg}")
    except Exception:
        pass  # logging must never take the service down


def tail(lines=80) -> list:
    p = data_dir() / "bridge.log"
    if not p.exists():
        return []
    with open(p, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 64_000))
        return f.read().decode("utf-8", "replace").splitlines()[-lines:]
