"""Tests for server.py + agents.py: a message from the page through an agent and back, using a fake AI."""

import sys

import pytest

from backend.tests.test_collection_graph import FRI, FakeLLM, understood
from backend.agents.collection_agents.prompt import PaymentPart


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["server.py"])
    import agents
    import server

    u = understood("promise", promise_parts=[PaymentPart(pay_date=FRI)])
    monkeypatch.setattr(agents, "make_llm", lambda model: FakeLLM(u, "Thank you ji, noted."))
    server.save_setup({"agents": list(agents.AGENTS), "reset": True, "shadow": {a: True for a in agents.AGENTS}})
    for s in server.SETTINGS.values():
        s["paused"] = False
    return server, agents


def person(server, ref):
    return next(p["id"] for p in server.PEOPLE.values() if p.get("ref") == ref)


def ask(server, text="Friday tak pakka", agent="collection", ref="CUST-01"):
    before = len(server.MESSAGES)
    r = server.send({"contact_id": person(server, ref), "text": text, "agent": agent})
    return r, server.MESSAGES[before:]


def test_setup_is_valid_and_clock_matches_the_data(page):
    server, agents = page
    server.check()
    assert server.now().date() == agents.START_DATE
    assert all(server.desk(a)["sections"] for a in agents.AGENTS)


def test_draft_waits_then_approve_saves(page):
    server, agents = page
    _, (incoming, draft) = ask(server)
    assert incoming["intent"] == "promise" and draft["status"] == "held"
    assert agents._stores["collection"].promises == []
    approval = next(iter(server.APPROVALS))
    server.decide(approval, {"as_contact_id": 1, "approve": True})
    assert draft["status"] == "sent" and len(agents._stores["collection"].promises) == 1
    with pytest.raises(server.Problem):
        server.decide(approval, {"as_contact_id": 1, "approve": True})


def test_edit_and_reject(page):
    server, agents = page
    _, (_, draft) = ask(server)
    server.decide(max(server.APPROVALS), {"as_contact_id": 1, "approve": True, "text": "My words"})
    assert draft["body"] == "My words" and agents._stores["collection"].outbox[-1]["text"] == "My words"
    _, (_, draft) = ask(server)
    server.decide(max(server.APPROVALS), {"as_contact_id": 1, "approve": False})
    assert draft["status"] == "rejected" and len(agents._stores["collection"].promises) == 1


def test_customer_cannot_approve(page):
    server, _ = page
    ask(server)
    with pytest.raises(server.Problem):
        server.decide(max(server.APPROVALS), {"as_contact_id": person(server, "CUST-01"), "approve": True})


def test_shadow_off_sends_at_once_and_paused_sends_nothing(page):
    server, agents = page
    server.change("shadow_mode", {"agent": "collection"}, False)
    _, (_, sent) = ask(server)
    assert sent["status"] == "sent" and len(agents._stores["collection"].promises) == 1
    server.change("paused", {"agent": "collection"}, True)
    r, new = ask(server)
    assert len(new) == 1 and "paused" in r["note"]


def test_hand_over_reaches_the_owner(page, monkeypatch):
    server, agents = page
    monkeypatch.setattr(agents, "make_llm", lambda model: FakeLLM(error=RuntimeError("no network")))
    agents.reset()
    _, (_, note) = ask(server)
    assert server.PEOPLE[note["contact_id"]]["role"] == "owner" and "no network" in note["body"]


@pytest.mark.parametrize("ref,text,agent", [
    ("CUST-01", "payment kar diya, check karo", "collection"), ("CUST-01", "mera order kab aayega?", "order"),
    ("CUST-03", "20 box kam aaye hain", "order"), ("CUST-01", "bank details bhejo", "collection"),
    ("CUST-01", "INV-102 me rate galat lagaya hai", "collection"), ("LEAD-01", "payment terms?", "enquiry"),
])
def test_choose(page, ref, text, agent):
    _, agents = page
    role = "lead" if ref.startswith("LEAD") else "customer"
    assert agents.choose({"role": role, "ref": ref}, text) == agent


def voice(server, monkeypatch, tmp_path, transcribe, agent=None):
    monkeypatch.setattr(server, "UPLOADS", tmp_path)
    (tmp_path / "abc-voice.webm").write_bytes(b"x")
    monkeypatch.setattr(server.A.speech, "transcribe", transcribe)
    before = len(server.MESSAGES)
    r = server.send({"contact_id": person(server, "CUST-01"), "text": "", "agent": agent,
                     "media_url": "abc-voice.webm", "media_type": "audio"})
    return r, server.MESSAGES[before:]


def test_voice_note_is_answered_like_text(page, monkeypatch, tmp_path):
    server, _ = page
    r, (incoming, draft) = voice(server, monkeypatch, tmp_path, lambda p: "Friday tak payment kar dunga")
    assert r["heard"] == incoming["body"] and incoming["agent"] == "collection"
    assert "owner" not in server.PEOPLE[draft["contact_id"]]["role"]


@pytest.mark.parametrize("text,agent", [
    ("मेरा ऑर्डर कब आएगा?", "order"), ("पेमेंट कर दिया, चेक करो.", "collection"), ("माल टूटा हुआ आया है", "order")])
def test_choose_understands_hindi_from_voice_notes(page, text, agent):
    _, agents = page
    assert agents.choose({"role": "customer", "ref": "CUST-01"}, text) == agent


def test_voice_note_that_fails_goes_to_the_owner(page, monkeypatch, tmp_path):
    server, agents = page

    def fail(path):
        raise agents.speech.SpeechError("The voice note is silent.")
    r, (_, note) = voice(server, monkeypatch, tmp_path, fail)
    assert "silent" in r["note"] and server.PEOPLE[note["contact_id"]]["role"] == "owner"


def test_silence_never_reaches_the_speech_model():
    from backend.core import speech
    with pytest.raises(speech.SpeechError, match="silent"):
        speech._check(b"\x00\x00" * 16000)
    with pytest.raises(speech.SpeechError, match="longer"):
        speech._check(b"\x00\x40" * 16000 * 121)
    speech._check(b"\x00\x40" * 16000)
