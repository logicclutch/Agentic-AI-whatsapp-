"""Tests for dispute cases (S-085), numbers and baseline (S-087/088), payment links (S-089),
MSMED interest (S-090) and sales heads-ups (S-091). Plain code, no AI. Demo "today" is Wed 9 Dec 2026."""

from datetime import date
from decimal import Decimal

import pytest

from backend.agents.collection_agents import metrics as M
from backend.agents.collection_agents import msmed
from backend.agents.collection_agents import reminders as R
from backend.core import payments
from backend.core.store import Store
from backend.tests.test_reminders import D9, D10, by_customer, page, send_all  # noqa: F401 - page is a fixture


def inv(store, ref):
    return next(i for i in store.open_invoices() if i["ref"] == ref)


# --- S-085 dispute cases ----------------------------------------------------------

def dispute(store, refs=("INV-102",)):
    store.apply("CUST-01", {"kind": "dispute", "refs": list(refs), "type": "wrong_amount", "message": "rate galat"})
    store.apply("CUST-01", {"kind": "pause", "refs": list(refs), "until": None})


def test_dispute_is_a_case_assigned_to_the_accountant_and_stops_chasing():
    s = Store()
    dispute(s)
    case = s.disputes[0]
    assert case["id"] == "CASE-1" and case["assigned_to"] == "Priya Deshmukh" and case["status"] == "open"
    assert by_customer(s, D9, opening=True)["CUST-01"]["refs"] == ["INV-108"]


def test_resolving_the_case_restarts_chasing():
    s = Store()
    dispute(s)
    s.resolve_case("CASE-1", "Priya Deshmukh (Accountant)")
    assert s.disputes[0]["status"] == "resolved" and "INV-102" not in s.paused
    assert by_customer(s, D9, opening=True)["CUST-01"]["refs"] == ["INV-102", "INV-108"]
    with pytest.raises(ValueError):
        s.resolve_case("CASE-1", "Owner")                      # already resolved


def test_invoice_in_two_open_cases_stays_stopped_until_both_are_resolved():
    s = Store()
    dispute(s)
    dispute(s, ("INV-102", "INV-108"))
    s.resolve_case("CASE-1", "Owner")
    assert s.paused == {"INV-102": None, "INV-108": None}
    s.resolve_case("CASE-2", "Owner")
    assert s.paused == {}


# --- S-087 / S-088 numbers and baseline ---------------------------------------------

def test_numbers_match_a_hand_count():
    s = Store()
    n = M.snapshot(s, D9)
    # owed: 30,000 + 20,000 + 1,20,000 + 45,500 + 18,750 + 2,50,000 + 62,000
    assert Decimal(n["owed"]) == Decimal(546250) == Decimal(n["overdue"])
    assert n["over_45_invoices"] == [] and Decimal(n["over_45"]) == 0     # oldest is 40 days late
    # sales in the 90 days to 9 Dec: all but INV-090 (31 Aug) = 4,84,250 -> 546250 / 484250 x 90 = 101.5
    assert n["dso"] == 102
    s.record_receipt("CUST-01", Decimal(30000), D9)
    assert Decimal(M.snapshot(s, D9)["recovered"]) == 30000


def test_over_45_days_and_monthly_comparison():
    s = Store()
    M.save_baseline(s, D9)
    later = date(2026, 12, 20)
    n = M.snapshot(s, later)
    assert n["over_45_invoices"] == ["INV-090"]                # 51 days late on 20 Dec
    s.today = later
    s.record_receipt("CUST-05", Decimal(62000), later)
    report = M.monthly_report(s, later)
    assert "₹5,46,250 → ₹4,84,250" in report and "down ₹62,000 ✅" in report


def test_promises_kept_rate():
    s = Store()
    s.promises = [{"status": "kept"}, {"status": "kept"}, {"status": "broken"}, {"status": "open"}]
    assert M.kept_rate(M.snapshot(s, D9)) == "2 of 3 (67%)"


# --- S-089 payment links ---------------------------------------------------------------

def test_one_link_per_message_reused_until_paid():
    s = Store()
    a = by_customer(s, D9, opening=True)["CUST-01"]["text"]
    b = by_customer(s, D9, opening=True)["CUST-01"]["text"]
    assert a == b and len(s.payment_links) == 5                # one per buyer, not one per run


def test_paying_the_link_records_the_money_and_shows_status():
    s = Store()
    link = R.pay_link(s, "CUST-01", ["INV-102", "INV-108"], Decimal(50000))
    payments.paid(s, link["id"], D9)
    assert link["status"] == "paid" and s.open_invoices("CUST-01") == []
    assert payments.paid(s, link["id"], D9)["status"] == "paid"   # paying twice changes nothing
    assert len(s.receipts) == 1


def test_link_for_invoices_already_paid_is_refused():
    s = Store()
    link = R.pay_link(s, "CUST-03", ["INV-099"], Decimal(18750))
    s.record_receipt("CUST-03", Decimal(18750), D9)
    with pytest.raises(ValueError):
        payments.paid(s, link["id"], D9)


# --- S-090 MSMED interest --------------------------------------------------------------

def test_msmed_due_date_is_capped_at_45_days():
    s = Store()
    assert msmed.act_due_date(s, inv(s, "INV-090")) == date(2026, 10, 15)   # 31 Aug + 45, not + 60
    assert msmed.act_due_date(s, inv(s, "INV-102")) == date(2026, 11, 20)   # 30 days agreed


def test_msmed_interest_compounded_monthly():
    s = Store()
    x = msmed.interest(s, inv(s, "INV-090"), D9)
    # 3 x 5.5% = 16.5% a year, from 16 Oct: 1 full month (to 16 Nov) + 23 days
    # 62,000 x (1 + 0.165/12) = 62,852.50; x (1 + 0.165 x 23/365) = 63,506.04 -> interest 1,506
    assert x["from"] == date(2026, 10, 16) and (x["months"], x["days"]) == (1, 23)
    assert x["interest"] == Decimal(1506)
    assert msmed.interest(s, inv(s, "INV-102"), date(2026, 11, 20))["interest"] == 0


def test_msmed_notice_text_and_off_switch():
    s = Store()
    n = msmed.notice(s, "CUST-05", [inv(s, "INV-090")], D9)
    assert "Section 16" in n["text"] and "₹1,506" in n["text"] and "₹63,506" in n["text"]
    s.msmed["registered"] = False
    assert msmed.notice(s, "CUST-05", [inv(s, "INV-090")], D9) is None


# --- S-091 sales heads-up and hold ---------------------------------------------------------

def test_sales_told_a_day_before_firm_and_firm_waits_for_it():
    s = Store()
    s.today = D9
    for r in R.plan(s, D9, opening=True)["reminders"]:      # reminders only, no heads-ups
        R.apply(s, r)
    # 10 Dec and sales was never told: firm reminders wait, heads-ups go out now
    result = R.plan(s, D10)
    assert result["reminders"] == []
    assert {h["to"] for h in result["headsups"]} == {"Neha Kulkarni", "Rohit Jain"}
    assert "INV-102: ₹30,000, firm reminder from Fri 11 Dec 2026" in result["headsups"][0]["text"]
    assert {c for c, _ in result["waiting"]} == {"CUST-01", "CUST-04"}
    s.today = D10
    for h in result["headsups"]:
        R.apply(s, h)
    assert set(by_customer(s, date(2026, 12, 11))) == {"CUST-01", "CUST-04"}   # one day later


def test_heads_up_the_day_before_lets_firm_go_on_time():
    s = Store()
    send_all(s, D9, opening=True)                           # heads-ups sent on 9 Dec
    assert {n["to"] for n in s.sales_notices} == {"Neha Kulkarni", "Rohit Jain"}
    assert set(by_customer(s, D10)) == {"CUST-01", "CUST-04"}


def test_sales_hold_stops_firm_reminders():
    s = Store()
    send_all(s, D9, opening=True)
    s.hold_firm_reminders("CUST-01", "Neha Kulkarni (Sales)")
    result = R.plan(s, D10)
    assert "CUST-01" not in {r["customer"] for r in result["reminders"]}
    assert any(c == "CUST-01" and "on hold" in why for c, why in result["waiting"])
    assert "CUST-01" in by_customer(s, date(2026, 12, 17))    # hold ended after 7 days


# --- through the page ---------------------------------------------------------------------

def test_page_buttons_jobs_and_pay_link(page):
    server, agents = page
    store = agents._stores["collection"]
    dispute(store)
    r = server.press({"action": "resolve", "id": "CASE-1", "as_contact_id": 1})
    assert "resolved" in r["note"] and store.disputes[0]["resolved_by"] == "Owner"
    r = server.press({"action": "hold", "id": "CUST-04", "as_contact_id": 1})
    assert "until 2026-12-16" in r["note"]
    with pytest.raises(server.Problem):
        server.press({"action": "resolve", "id": "CASE-9", "as_contact_id": 1})

    assert "Collections summary" in (server.job("summary"), server.MESSAGES[-1]["body"])[1]
    server.job("monthly")
    assert "go-live" in server.MESSAGES[-1]["body"]
    sections = {sec["title"].split(" (")[0] for sec in server.desk("collection")["sections"]}
    assert {"Collections numbers", "Dispute cases", "Sales heads-ups", "Payment links"} <= sections

    r = server.job("notices")                                 # Patil and Kumar are at escalation
    held = [m for m in server.MESSAGES if m["status"] == "held" and "Section 16" in m["body"]]
    assert len(held) == 2 and "wait for your approval" in r["note"]   # even with Shadow mode off

    link = next(l for l in store.payment_links.values() if l["customer"] == "CUST-03")
    page_html = server.pay(link["id"]).decode()
    assert "Paid on" in page_html and store.open_invoices("CUST-03") == []
    assert "Paid by link" in server.MESSAGES[-1]["body"]
