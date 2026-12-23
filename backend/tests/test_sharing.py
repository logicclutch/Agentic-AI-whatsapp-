"""Sharing the page on the office Wi-Fi: who gets in (backend/core/sharing.py)."""

import pytest

from backend.core import sharing


def test_not_shared_only_this_computer():
    g = sharing.Gate(None, set())
    assert g.allowed("127.0.0.1", "") and not g.allowed("192.168.1.30", "")
    assert g.host_ok("localhost:8081") and not g.host_ok("192.168.1.20:8081")
    assert g.login("192.168.1.30", "anything") is None


def test_shared_needs_the_password_except_on_this_computer():
    g = sharing.Gate("mango-tiger-4821", {"192.168.1.20"}, {"192.168.1.20"})
    assert g.host_ok("192.168.1.20:8081") and not g.host_ok("evil.example:8081")
    assert g.allowed("192.168.1.20", "")               # the owner's own computer, by its network address
    assert not g.allowed("192.168.1.30", "")
    assert g.login("192.168.1.30", "wrong") is None
    token = g.login("192.168.1.30", " Mango-Tiger-4821 ")
    assert token and g.allowed("192.168.1.30", f"other=1; {sharing.COOKIE}={token}")
    assert not g.allowed("192.168.1.30", f"{sharing.COOKIE}=made-up")
    assert "HttpOnly" in g.cookie(token) and "SameSite=Strict" in g.cookie(token)


def test_too_many_wrong_passwords_are_blocked():
    g = sharing.Gate("mango-tiger-4821", set())
    for _ in range(sharing.MAX_TRIES):
        assert g.login("192.168.1.31", "guess") is None
    with pytest.raises(ValueError, match="Too many"):
        g.login("192.168.1.31", "mango-tiger-4821")
    assert g.login("192.168.1.32", "mango-tiger-4821")  # someone else is not blocked


def test_password_is_made_once_and_kept_private(tmp_path):
    p = tmp_path / "share.json"
    first = sharing.password(p)
    assert first == sharing.password(p) and len(first.split("-")) == 3
    assert oct(p.stat().st_mode)[-3:] == "600"
