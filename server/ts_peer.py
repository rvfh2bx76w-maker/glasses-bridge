"""Is this request really from Tailscale's own serve proxy?

`tailscale serve` proxies https://<host>:8796 to http://127.0.0.1:8796 and adds the
Tailscale-User-Login header. Any other program on the same PC can also connect to
127.0.0.1:8796 and write that header, so the bridge only believes it when the connection's
other end is owned by the Tailscale service process (tailscaled.exe) or by the tailscaled.exe
helper it starts (on Windows the service runs a "/subproc" child that does the networking).

Same check as SPG's app/ts_peer.py (spg-core); keep the two in step. Windows only (EVO-X1);
elsewhere the header is not believed unless ts_header_trust is "any" (tests, or undo).
Standard library only: the Windows API is reached through ctypes.
"""
from __future__ import annotations

import os
import socket
import sys
import time
from typing import Any

LOOPBACK = ("127.0.0.1", "::1")
SERVICE_NAME = "Tailscale"
IMAGE_NAME = "tailscaled.exe"
_PID_TTL = 30.0
_FRESH_MIN_GAP = 5.0
_svc_cache: dict[str, Any] = {"pid": None, "at": 0.0, "fresh_at": 0.0}
_own_cache: dict[str, Any] = {"addrs": frozenset(), "at": -1e9}

_win: dict[str, Any] = {}


def _api() -> dict[str, Any]:
    """Windows functions and row layouts, set up once."""
    if _win:
        return _win
    import ctypes
    from ctypes import wintypes

    class Row4(ctypes.Structure):  # MIB_TCPROW_OWNER_PID
        _fields_ = [("state", wintypes.DWORD), ("local_addr", wintypes.DWORD),
                    ("local_port", wintypes.DWORD), ("remote_addr", wintypes.DWORD),
                    ("remote_port", wintypes.DWORD), ("pid", wintypes.DWORD)]

    class Row6(ctypes.Structure):  # MIB_TCP6ROW_OWNER_PID
        _fields_ = [("local_addr", ctypes.c_ubyte * 16), ("local_scope", wintypes.DWORD),
                    ("local_port", wintypes.DWORD), ("remote_addr", ctypes.c_ubyte * 16),
                    ("remote_scope", wintypes.DWORD), ("remote_port", wintypes.DWORD),
                    ("state", wintypes.DWORD), ("pid", wintypes.DWORD)]

    class SSP(ctypes.Structure):  # SERVICE_STATUS_PROCESS
        _fields_ = [("type", wintypes.DWORD), ("state", wintypes.DWORD), ("accepted", wintypes.DWORD),
                    ("exit", wintypes.DWORD), ("svc_exit", wintypes.DWORD), ("checkpoint", wintypes.DWORD),
                    ("wait", wintypes.DWORD), ("pid", wintypes.DWORD), ("flags", wintypes.DWORD)]

    class PE32(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("prio", ctypes.c_long), ("flags", wintypes.DWORD),
                    ("exe", wintypes.WCHAR * 260)]

    ip = ctypes.WinDLL("iphlpapi")
    ip.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                       wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    ip.GetExtendedTcpTable.restype = wintypes.DWORD
    adv = ctypes.WinDLL("advapi32")
    adv.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    adv.OpenSCManagerW.restype = wintypes.HANDLE
    adv.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    adv.OpenServiceW.restype = wintypes.HANDLE
    adv.QueryServiceStatusEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD)]
    adv.QueryServiceStatusEx.restype = wintypes.BOOL
    adv.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    adv.CloseServiceHandle.restype = wintypes.BOOL
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE32)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE32)]
    k32.Process32NextW.restype = wintypes.BOOL
    _win.update(ctypes=ctypes, wintypes=wintypes, Row4=Row4, Row6=Row6, SSP=SSP, PE32=PE32, ip=ip, adv=adv, k32=k32)
    return _win


def _tcp_owner_pid(client_host: str, client_port: int, server_host: str, server_port: int) -> int | None:
    """Process id owning the client end of the ESTABLISHED connection client -> server on this PC."""
    if sys.platform != "win32":
        return None
    w = _api()
    ctypes, wintypes = w["ctypes"], w["wintypes"]
    v6 = ":" in client_host
    af = socket.AF_INET6 if v6 else socket.AF_INET
    Row = w["Row6"] if v6 else w["Row4"]
    want_local = socket.inet_pton(af, client_host)
    want_remote = socket.inet_pton(af, server_host)
    size = wintypes.DWORD(0)
    w["ip"].GetExtendedTcpTable(None, ctypes.byref(size), False, af, 5, 0)  # TCP_TABLE_OWNER_PID_ALL
    buf = None
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value + 4096)
        size = wintypes.DWORD(len(buf))
        rc = w["ip"].GetExtendedTcpTable(buf, ctypes.byref(size), False, af, 5, 0)
        if rc == 0:
            break
        if rc != 122:  # ERROR_INSUFFICIENT_BUFFER: the table grew, try again
            return None
    else:
        return None
    count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0]
    if ctypes.sizeof(wintypes.DWORD) + count * ctypes.sizeof(Row) > len(buf):
        return None
    rows = (Row * count).from_buffer(buf, ctypes.sizeof(wintypes.DWORD))
    for r in rows:
        if r.state != 5:  # MIB_TCP_STATE_ESTAB
            continue
        if socket.ntohs(r.local_port & 0xFFFF) != client_port or socket.ntohs(r.remote_port & 0xFFFF) != server_port:
            continue
        if v6:
            la, ra = bytes(r.local_addr), bytes(r.remote_addr)
        else:
            la, ra = int(r.local_addr).to_bytes(4, "little"), int(r.remote_addr).to_bytes(4, "little")
        if la == want_local and ra == want_remote:
            return int(r.pid)
    return None


def _service_pid(name: str = SERVICE_NAME) -> int | None:
    """Process id of a running Windows service (normal users may query service status)."""
    if sys.platform != "win32":
        return None
    w = _api()
    ctypes, wintypes, adv = w["ctypes"], w["wintypes"], w["adv"]
    scm = adv.OpenSCManagerW(None, None, 0x0001)  # SC_MANAGER_CONNECT
    if not scm:
        return None
    try:
        svc = adv.OpenServiceW(scm, name, 0x0004)  # SERVICE_QUERY_STATUS
        if not svc:
            return None
        try:
            st = w["SSP"]()
            need = wintypes.DWORD(0)
            ok = adv.QueryServiceStatusEx(svc, 0, ctypes.byref(st), ctypes.sizeof(st), ctypes.byref(need))
            return int(st.pid) if ok and st.state == 4 and st.pid else None  # 4 = running
        finally:
            adv.CloseServiceHandle(svc)
    finally:
        adv.CloseServiceHandle(scm)


def _image_name(pid: int) -> str | None:
    """File name of a process's program; None only when Windows refuses access (SYSTEM processes
    seen from a normal account). Any other failure, such as the process having exited, gives ""."""
    if sys.platform != "win32":
        return ""
    w = _api()
    ctypes, wintypes, k32 = w["ctypes"], w["wintypes"], w["k32"]
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None if ctypes.get_last_error() == 5 else ""  # 5 = ERROR_ACCESS_DENIED
    try:
        n = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(n.value)
        if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return ""
        return buf.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    finally:
        k32.CloseHandle(h)


def _parent_pid(pid: int) -> int | None:
    """Process id of the program that started `pid`, from a process snapshot."""
    if sys.platform != "win32":
        return None
    w = _api()
    ctypes, k32 = w["ctypes"], w["k32"]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        return None
    try:
        e = w["PE32"]()
        e.size = ctypes.sizeof(e)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.pid == pid:
                return int(e.parent)
            ok = k32.Process32NextW(snap, ctypes.byref(e))
        return None
    finally:
        k32.CloseHandle(snap)


def _own_addresses() -> frozenset[str]:
    """Addresses of this PC (its Tailscale addresses included), cached for a minute."""
    now = time.monotonic()
    if now - _own_cache["at"] > 60.0:
        addrs = set(LOOPBACK)
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None):
                addrs.add(str(info[4][0]).split("%", 1)[0].lower())
        except OSError:
            pass
        _own_cache.update(addrs=frozenset(addrs), at=now)
    return _own_cache["addrs"]


def _forwarded_for(scope: dict[str, Any]) -> str:
    """The address tailscale serve added last to X-Forwarded-For (earlier entries can come from the caller)."""
    vals = [v.decode("latin-1") for k, v in scope.get("headers") or [] if k.lower() == b"x-forwarded-for"]
    if not vals:
        return ""
    last = vals[-1].split(",")[-1].strip().lower()
    if last.startswith("["):
        last = last[1:].split("]", 1)[0]
    elif last.count(":") == 1:
        last = last.split(":", 1)[0]
    return last.split("%", 1)[0]


def tailscale_service_pid(fresh: bool = False) -> int | None:
    now = time.monotonic()
    if fresh and now - _svc_cache["fresh_at"] < _FRESH_MIN_GAP:
        fresh = False  # a forged caller cannot make the bridge hammer the service manager
    if fresh or _svc_cache["pid"] is None or now - _svc_cache["at"] > _PID_TTL:
        try:
            _svc_cache["pid"] = _service_pid()
        except Exception:
            _svc_cache["pid"] = None
        _svc_cache["at"] = now
        if fresh:
            _svc_cache["fresh_at"] = now
    return _svc_cache["pid"]


def from_tailscale_proxy(scope: dict[str, Any]) -> bool:
    """True only when the connection comes from the Tailscale service on this PC."""
    client = scope.get("client") or ("", 0)
    server = scope.get("server") or ("", 0)
    host, port = str(client[0] or ""), int(client[1] or 0)
    s_host, s_port = str(server[0] or ""), int(server[1] or 0)
    if host not in LOOPBACK or s_host not in LOOPBACK or not port or not s_port:
        return False
    try:
        pid = _tcp_owner_pid(host, port, s_host, s_port)
        if not pid:
            return False
        # Read fresh every time (cheap): a cached id could be reused by another program.
        ts = _service_pid()
        if ts is None or (ts != pid and _parent_pid(pid) != ts):
            return False
        name = _image_name(pid)
        # SYSTEM processes refuse the name lookup to normal accounts; the service match is then enough.
        if not (name is None or name == IMAGE_NAME):
            return False
        # A program on this PC can also go through tailscale serve and get this PC owner's login;
        # that is not a person on another device, so the header is not believed for it.
        if _forwarded_for(scope) in _own_addresses():
            return False
        return True
    except Exception:
        return False


def trust_mode(config: dict[str, Any] | None = None) -> str:
    """"verify" (default): believe the login only from Tailscale's proxy. "any": old behaviour."""
    m = (os.environ.get("GB_TS_HEADER_TRUST") or (config or {}).get("ts_header_trust") or "verify")
    return "any" if str(m).strip().lower() == "any" else "verify"


def stream_login(writer: Any, headers: dict[str, str], config: dict[str, Any] | None = None) -> str:
    """The Tailscale login of an asyncio connection, or "" when it can't be believed."""
    login = (headers.get("tailscale-user-login") or "").strip().lower()
    if not login or trust_mode(config) == "any":
        return login
    peer = writer.get_extra_info("peername") or ("", 0)
    sock = writer.get_extra_info("sockname") or ("", 0)
    xff = headers.get("x-forwarded-for") or ""
    scope = {"client": (peer[0], peer[1]), "server": (sock[0], sock[1]),
             "headers": [(b"x-forwarded-for", xff.encode("latin-1", "replace"))] if xff else []}
    return login if from_tailscale_proxy(scope) else ""
