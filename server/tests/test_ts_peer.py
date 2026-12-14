"""The Tailscale login is believed only from Tailscale's own serve proxy."""
import os
import sys

import pytest

import ts_peer

LOGIN = "bevermichael@gmail.com"


class W:
    def __init__(self, peer=("127.0.0.1", 50001), sock=("127.0.0.1", 8796)):
        self.info = {"peername": peer, "sockname": sock}

    def get_extra_info(self, k):
        return self.info.get(k)


@pytest.fixture
def verify(monkeypatch):
    monkeypatch.setenv("GB_TS_HEADER_TRUST", "verify")
    owners = {50001: 2032, 50002: 5150, 50003: 4242}          # client port -> owning pid
    parents = {5150: 2032, 4242: 1, 2032: 1}
    monkeypatch.setattr(ts_peer, "_tcp_owner_pid", lambda h, p, sh, sp: owners.get(p))
    monkeypatch.setattr(ts_peer, "_service_pid", lambda name=ts_peer.SERVICE_NAME: 2032)
    monkeypatch.setattr(ts_peer, "_parent_pid", lambda pid: parents.get(pid))
    monkeypatch.setattr(ts_peer, "_image_name", lambda pid: None)
    monkeypatch.setitem(ts_peer._own_cache, "addrs", frozenset({"127.0.0.1", "::1", "100.94.110.38"}))
    monkeypatch.setitem(ts_peer._own_cache, "at", 1e18)


def h(login=LOGIN, xff="100.101.1.2"):
    d = {"tailscale-user-login": login}
    if xff:
        d["x-forwarded-for"] = xff
    return d


def test_service_and_its_helper_are_believed(verify):
    assert ts_peer.stream_login(W(), h()) == LOGIN
    assert ts_peer.stream_login(W(peer=("127.0.0.1", 50002)), h()) == LOGIN


def test_other_local_program_is_not(verify):
    assert ts_peer.stream_login(W(peer=("127.0.0.1", 50003)), h()) == ""
    assert ts_peer.stream_login(W(peer=("127.0.0.1", 59999)), h()) == ""


def test_this_pc_going_through_serve_is_not(verify):
    assert ts_peer.stream_login(W(), h(xff="100.94.110.38")) == ""
    assert ts_peer.stream_login(W(), h(xff="100.101.1.2, 127.0.0.1")) == ""
    assert ts_peer.stream_login(W(), h(xff="100.94.110.38, 100.101.1.2")) == LOGIN


def test_non_loopback_peer_is_not(verify):
    assert ts_peer.stream_login(W(peer=("100.101.1.2", 50001), sock=("100.94.110.38", 8796)), h()) == ""


def test_no_header_and_any_mode(verify, monkeypatch):
    assert ts_peer.stream_login(W(peer=("127.0.0.1", 50003)), h(login="")) == ""
    monkeypatch.setenv("GB_TS_HEADER_TRUST", "any")
    assert ts_peer.stream_login(W(peer=("127.0.0.1", 50003)), h()) == LOGIN


def test_config_mode(monkeypatch):
    monkeypatch.delenv("GB_TS_HEADER_TRUST", raising=False)
    assert ts_peer.trust_mode({}) == "verify"
    assert ts_peer.trust_mode({"ts_header_trust": "ANY"}) == "any"
    assert ts_peer.trust_mode({"ts_header_trust": "junk"}) == "verify"


def test_off_windows_nothing_is_believed(monkeypatch):
    monkeypatch.setenv("GB_TS_HEADER_TRUST", "verify")
    if sys.platform == "win32":
        pytest.skip("real Windows check runs on EVO-X1")
    assert ts_peer.stream_login(W(), h()) == ""


def test_running_bridge_refuses_a_forged_login_in_verify_mode(tmp_path):
    """End to end: with the check on, a local program that writes the header gets 403."""
    import asyncio
    from testkit import Service, Stub, http_get
    if sys.platform == "win32":
        pytest.skip("on Windows the real proxy check decides")
    stub = Stub()
    s = Service(stub, folder=tmp_path, extra_config={"ts_header_trust": "verify"})
    s.env.pop("GB_TS_HEADER_TRUST", None)
    s.start()
    try:
        code, _ = asyncio.run(http_get(s.port, "/jobs.json", Service.LOGIN))
        assert code == 403
        code, _ = asyncio.run(http_get(s.port, "/health", Service.LOGIN))
        assert code == 200
        assert "refused /jobs.json from login=-" in s.log()
    finally:
        s.stop()
        stub.stop()


def test_ipv6_four_tuples_are_read(verify, monkeypatch):
    monkeypatch.setitem(ts_peer._own_cache, "addrs", frozenset({"127.0.0.1", "::1", "100.94.110.38"}))
    w = W(peer=("::1", 50001, 0, 0), sock=("::1", 8796, 0, 0))
    assert ts_peer.stream_login(w, h()) == LOGIN
    w = W(peer=("::1", 50003, 0, 0), sock=("::1", 8796, 0, 0))
    assert ts_peer.stream_login(w, h()) == ""


def test_proxy_without_forwarded_for_is_still_believed(verify):
    assert ts_peer.stream_login(W(), h(xff=None)) == LOGIN
