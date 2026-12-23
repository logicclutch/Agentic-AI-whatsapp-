"""Tests for the daily reminder run (reminders.py): credit terms, the ladder, broken promises, key accounts.

Plain code, no AI. Demo "today" is Wed 9 Dec 2026.
"""

import sys
from datetime import date, timedelta
from decimal import Decimal

import pytest

from backend.agents.collection_agents import reminders as R
from backend.core.store import Store

D9, D10, D13 = date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 13)


def by_customer(store, on, opening=False):
    return {r["customer"]: r for r in R.plan(store, on, opening=opening)["reminders"]}


def send_all(store, on, opening=False):
    """Sends every reminder and heads-up of the day, as if all were approved."""
    store.today = on
    result = R.plan(store, on, opening=opening)
    for r in result["reminders"] + result["headsups"]:
        R.apply(store, r)
    return {r["customer"]: r for r in result["reminders"]}


# --- S-080 days overdue with each buyer's credit terms ------------------------------

def test_due_date_uses_each_buyers_credit_days():
    s = Store()
    due = {i["ref"]: i["due"] for i in s.invoices}
    assert due["INV-102"] == date(2026, 11, 20)   # 21 Oct + 30 (default)
    assert due["INV-095"] == date(2026, 11, 10)   # 26 Oct + 15 (Patil's own terms)
    assert due["INV-104"] == date(2026, 11, 25)   # 11 Oct + 45 (Mehta's own terms)
    inv = next(i for i in s.open_invoices("CUST-01") if i["ref"] == "INV-102")
    assert s.days_overdue(inv) == 19              # checked by hand: 20 Nov -> 9 Dec


def test_changing_credit_days_moves_the_due_date():
    s = Store()
    s.set_credit_days("CUST-01", 45)
    assert next(i for i in s.invoices if i["ref"] == "INV-102")["due"] == date(2026, 12, 5)
    s.set_credit_days("CUST-01", None)            # back to the default
    assert next(i for i in s.invoices if i["ref"] == "INV-102")["due"] == date(2026, 11, 20)
    with pytest.raises(ValueError):
        s.set_credit_days("CUST-01", -1)


# --- S-081 the ladder ------------------------------------------------------------

def test_stage_by_days():
    ladder = {"courtesy": -3, "gentle": 1, "follow_up": 10, "firm": 20, "escalation": 35}
    assert R.stage_by_days(ladder, -5) is None
    assert R.stage_by_days(ladder, -3) == "courtesy"
    assert R.stage_by_days(ladder, 0) == "courtesy"
    assert R.stage_by_days(ladder, 19) == "follow_up"
    assert R.stage_by_days(ladder, 20) == "firm"
    assert R.stage_by_days(ladder, 99) == "escalation"


def test_one_message_per_buyer_listing_all_their_invoices():
    out = by_customer(Store(), D9, opening=True)
    assert set(out) == {"CUST-01", "CUST-02", "CUST-03", "CUST-04", "CUST-05"}
    ramesh = out["CUST-01"]
    assert ramesh["stage"] == "follow_up" and ramesh["refs"] == ["INV-102", "INV-108"]
    assert "INV-102: ₹30,000" in ramesh["text"] and "INV-108: ₹20,000" in ramesh["text"]
    assert "Total: ₹50,000" in ramesh["text"] and "19 days overdue" in ramesh["text"]
    assert "Pay ₹50,000 in one tap: http" in ramesh["text"]       # S-089 payment link
    assert out["CUST-02"]["stage"] == "escalation"    # retailer ladder, INV-095 is 29 days late
    assert out["CUST-04"]["stage"] == "follow_up"     # contractor ladder, 14 days late


def test_no_repeat_until_a_new_stage_is_reached():
    s = Store()
    send_all(s, D9, opening=True)
    assert R.plan(s, D9)["reminders"] == []                       # same day: nothing again
    nxt = by_customer(s, D10)
    assert set(nxt) == {"CUST-01", "CUST-04"}                     # INV-102 and INV-104 reach firm on 10 Dec
    assert nxt["CUST-01"]["stage"] == "firm"


def test_paused_and_disputed_invoices_are_left_out():
    s = Store()
    s.apply("CUST-01", {"kind": "pause", "refs": ["INV-102"], "until": None})    # dispute
    s.apply("CUST-03", {"kind": "pause", "refs": ["INV-099"], "until": "2026-12-12"})
    out = by_customer(s, D9, opening=True)
    assert out["CUST-01"]["refs"] == ["INV-108"] and "INV-102" not in out["CUST-01"]["text"]
    assert "CUST-03" not in out


def test_paid_invoices_get_no_reminder():
    s = Store()
    s.record_receipt("CUST-03", Decimal(18750), D9)
    assert "CUST-03" not in by_customer(s, D9, opening=True)
    s.record_receipt("CUST-01", Decimal(30000), D9, ["INV-102"])
    assert by_customer(s, D9, opening=True)["CUST-01"]["refs"] == ["INV-108"]


def test_ladder_needs_owner_approval_after_a_change():
    s = Store()
    s.set_ladder("dealer", {"courtesy": -3, "gentle": 2, "follow_up": 10, "firm": 20, "escalation": 35})
    result = R.plan(s, D9)
    assert result["reminders"] == [] and "not approved" in result["blocked"]
    s.approve_ladder("Owner")
    assert R.plan(s, D9)["reminders"]


def test_bad_ladder_or_template_is_refused():
    s = Store()
    with pytest.raises(ValueError):
        s.set_ladder("dealer", {"courtesy": -3, "gentle": 10, "follow_up": 5, "firm": 20, "escalation": 35})
    with pytest.raises(ValueError):
        s.set_template("firm", "Pay {amount} now")         # unknown field, no {lines}
    s.set_template("firm", "Dear {contact} ji, please pay:\n{lines}\nTotal {total}")
    assert s.ladder_approval is None


# --- S-083 / S-084 promises -------------------------------------------------------

def promise(store, parts, on=D9, refs=("INV-102", "INV-108")):
    store.today = on
    store.apply("CUST-01", {"kind": "promise", "refs": list(refs), "parts": parts})
    last = max(date.fromisoformat(p["date"]) for p in parts)
    store.apply("CUST-01", {"kind": "pause", "refs": list(refs),
                            "until": (last + timedelta(days=store.promise_grace_days)).isoformat()})


def test_broken_promise_message_and_stage_raised():
    s = Store()
    send_all(s, D9, opening=True)
    promise(s, [{"amount": "50000", "date": "2026-12-11"}])
    assert "CUST-01" not in by_customer(s, date(2026, 12, 12))     # paused: promised Fri + 1 grace day
    r = by_customer(s, D13)["CUST-01"]
    assert r["kind"] == "broken_promise" and "₹50,000 by Fri 11 Dec 2026" in r["text"]
    assert r["stage"] == "escalation"                              # INV-102 was firm on 13 Dec -> one up
    send_all(s, D13)
    assert s.promises[0]["status"] == "broken"
    assert s.stage_floor == {"INV-102": "escalation", "INV-108": "firm"}
    assert "CUST-01" not in by_customer(s, D13)                    # not sent twice


def test_kept_promise_is_marked_and_no_message():
    s = Store()
    send_all(s, D9, opening=True)
    promise(s, [{"amount": "50000", "date": "2026-12-11"}])
    s.record_receipt("CUST-01", Decimal(50000), date(2026, 12, 11))
    assert "CUST-01" not in by_customer(s, D13)
    assert s.promises[0]["status"] == "kept"


def test_split_promise_broken_when_the_first_part_is_missing():
    s = Store()
    promise(s, [{"amount": "20000", "date": "2026-12-10"}, {"amount": "30000", "date": "2026-12-31"}])
    s.record_receipt("CUST-01", Decimal(5000), D10)
    status, part = R.promise_result(s, s.promises[0], date(2026, 12, 12))
    assert status == "broken" and part["amount"] == "20000"


def test_promised_due_for_the_demo_receipts():
    s = Store()
    promise(s, [{"amount": "20000", "date": "2026-12-10"}, {"amount": "30000", "date": "2026-12-31"}])
    assert R.promised_due(s, D9) == []
    assert R.promised_due(s, D10) == [("CUST-01", Decimal(20000), ["INV-102", "INV-108"])]


# --- S-086 key accounts ------------------------------------------------------------

def test_key_account_waits_for_owner_above_follow_up():
    s = Store()
    send_all(s, D9, opening=True)
    out = by_customer(s, D10)
    assert out["CUST-04"]["stage"] == "firm" and out["CUST-04"]["hold"]
    assert not out["CUST-01"]["hold"]                              # not a key account


# --- through the page ------------------------------------------------------------------

@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["server.py"])
    import agents
    import server
    from backend.tests.test_collection_graph import FakeLLM
    monkeypatch.setattr(agents, "make_llm", lambda model: FakeLLM())
    server.save_setup({"agents": list(agents.AGENTS), "reset": True, "shadow": {a: False for a in agents.AGENTS}})
    for st in server.SETTINGS.values():
        st["paused"] = False
    yield server, agents
    server.move_clock({})


def test_page_opening_reminders_and_daily_job(page):
    server, agents = page
    opening = [m for m in server.MESSAGES if m["agent"] == "collection"]
    to = [server.PEOPLE[m["contact_id"]]["name"] for m in opening]
    assert sum(server.PEOPLE[m["contact_id"]]["role"] == "customer" for m in opening) == 5
    assert "INV-102" in opening[0]["body"]
    assert "Neha Kulkarni (Sales)" in to and "Rohit Jain (Sales)" in to     # heads-ups for tomorrow's firm reminders
    assert server.job("reminders")["note"].startswith("Nothing to send today")

    server.move_clock({"minutes": 1440})                           # 10 Dec
    before = len(server.MESSAGES)
    r = server.job("reminders")
    new = server.MESSAGES[before:]
    ramesh = next(m for m in new if "Ramesh" in server.PEOPLE[m["contact_id"]]["name"])
    mehta = next(m for m in new if "Mehta" in server.PEOPLE[m["contact_id"]]["name"])
    assert ramesh["status"] == "sent"                              # Shadow mode is off
    assert mehta["status"] == "held"                               # key account: always waits
    assert any(m["contact_id"] == 1 and "Key account" in m["body"] for m in new)   # the owner is told
    assert r["held"] == 1 and len(r["sent"]) == 1
    store = agents._stores["collection"]
    assert store.reminders_sent["INV-102"]["stage"] == "firm"
    assert store.reminders_sent["INV-104"]["stage"] == "follow_up"  # not saved until approved

    assert server.job("reminders")["note"].startswith("Nothing to send")   # Mehta's is still waiting
    server.decide(next(iter(server.APPROVALS)), {"as_contact_id": 1, "approve": True})
    assert mehta["status"] == "sent" and store.reminders_sent["INV-104"]["stage"] == "firm"


def test_page_receipts_job_keeps_the_promise(page):
    server, agents = page
    store = agents._stores["collection"]
    promise(store, [{"amount": "50000", "date": "2026-12-09"}])
    server.job("receipts")
    last = server.MESSAGES[-1]
    assert server.PEOPLE[last["contact_id"]]["name"] == "Accounts team" and "received ₹50,000" in last["body"]
    assert store.promises[0]["status"] == "kept" and store.open_invoices("CUST-01") == []
