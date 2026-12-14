import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import os

# The tests reach the bridge directly, not through tailscale serve, so the proxy check is off
# here (it is on by default on EVO-X1); tests/test_ts_peer.py covers the check itself.
os.environ.setdefault("GB_TS_HEADER_TRUST", "any")
