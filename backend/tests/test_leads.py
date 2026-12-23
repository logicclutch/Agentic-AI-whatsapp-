"""Tests for the Enquiry stories S-130 to S-136, without a real AI. Demo "today" is Wed 9 Dec 2026, 10 am."""

import csv
import io
from datetime import date, datetime, timedelta

import pytest

from backend import fake_data as fd
from backend.agents.enquiry_agents import capture as C
from backend.agents.enquiry_agents import followups, funnel, sales
from backend.agents.enquiry_agents import graph as enquiry
from backend.agents.enquiry_agents.prompt import EnquiryUnderstanding, ProductInterest
from backend.core import leads as L
from backend.core.store import Store
from backend.tests.test_collection_graph import FakeLLM
from backend.tests.test_order_enquiry_graphs import E, run
from backend.tests.test_reminders import page  # noqa: F401 - a fixture

D9 = date(2026, 12, 9)
FULL = {"products": [ProductInterest(name="PVC pipes", quantity="500 pcs")], "city": "Pune", "required_by": date(2026, 12, 20)}


def demo(source, n=0):
    return fd.DEMO_LEADS[source][n]


# --- S-130 capture and merge -------------------------------------------------------------

def test_each_source_creates_a_lead():
    for source in C.SOURCES:
        s = Store()
        r = C.capture(s, source, demo(source))
        assert r["new"] and r["write"] and s.leads[r["lead"]]["sources"] == [C.SOURCES[source]]
        assert s.leads[r["lead"]]["status"] == "new"
    s = Store()
    lead = s.leads[C.capture(s, "email", demo("email"))["lead"]]
    assert lead["phone"] == "+919800000024" and lead["email"] == "meera@example.com"
    assert lead["details"]["quantity"] == "10 tanks" and lead["details"]["products"] == "Water tanks"


@pytest.mark.parametrize("first,second", [("indiamart", "website"), ("website", "indiamart")])
def test_same_phone_in_another_spelling_is_merged(first, second):
    s = Store()
    a, b = C.capture(s, first, demo(first)), C.capture(s, second, demo(second))
    lead = s.leads[a["lead"]]
    assert a["lead"] == b["lead"] and not b["new"] and len(s.leads) == 4
    assert lead["status"] == "new" and "talking" not in lead["reached"]   # enquiring twice is not answering us
    assert lead["email"] == "suresh@example.com" and lead["details"]["city"] == "Ahmedabad" and lead["details"]["quantity"] == "300 pcs"


def test_email_only_lead_joins_the_phone_lead_later():
    s = Store()
    a = C.capture(s, "email", {"from": "anita@example.com", "subject": "Hello", "body": "Need details"})
    assert not a["write"] and "answer by email" in a["tell"]
    b = C.capture(s, "website", demo("website", 1))
    assert len(s.leads) == 4 and s.leads[b["lead"]]["sources"] == ["Email", "Website form"] or a["lead"] == b["lead"]


def test_phone_lead_absorbs_an_older_email_lead():
    s = Store()
    C.capture(s, "email", {"from": "anita@example.com", "body": "hello"})
    b = C.capture(s, "missed_call", {"caller": "9800000023"})
    assert len(s.leads) == 5
    C.capture(s, "website", demo("website", 1))   # has both: phone decides, the email lead joins it
    assert len(s.leads) == 4 and len(s.leads[b["lead"]]["log"]) == 3


def test_repeat_query_bad_contact_and_existing_customer():
    s = Store()
    C.capture(s, "indiamart", demo("indiamart"))
    assert C.capture(s, "indiamart", demo("indiamart"))["lead"] is None
    with pytest.raises(ValueError):
        C.capture(s, "website", {"name": "No contact", "phone": "12"})
    with pytest.raises(ValueError):
        C.capture(s, "facebook", {})
    assert C.capture(s, "missed_call", demo("missed_call", 1))["lead"] == "CUST-01"


def test_opted_out_lead_is_not_written_to_again():
    s = Store()
    L.received(s.leads["LEAD-01"], "STOP", s.clock())
    r = C.capture(s, "missed_call", {"caller": "9800000011"})
    assert r["lead"] == "LEAD-01" and not r["write"] and "opted out" in r["tell"]


# --- S-131 / S-132 questions and documents ----------------------------------------------------

def test_hello_gets_the_first_questions():
    r, _ = run(enquiry, E("greeting"), "LEAD-02")
    assert r["status"] == "sent" and "which products" in r["facts"] and "what quantity" in r["facts"]


def test_matching_sheet_is_sent_even_if_the_ai_forgets_the_link():
    r, s = run(enquiry, E("catalogue_request"), "LEAD-03", reply="Sure ji.")
    assert "/docs/water-tanks" in r["reply"] and "/docs/catalogue" in r["reply"] and "/docs/pvc" not in r["reply"]
    assert s.leads["LEAD-03"]["documents"] == ["water-tanks", "catalogue"]


def test_a_price_in_the_reply_is_blocked():
    r, s = run(enquiry, E("price_request", **FULL), "LEAD-01", reply="The price is 240 per pc.")
    assert r["status"] == "handed_over" and s.outbox == []


def test_the_word_none_means_empty():
    u = EnquiryUnderstanding.model_validate({"intent": "greeting", "summary": "None", "confidence": 0.9, "required_by": "None",
                                             "buyer_type": "null", "products": "None", "call_date": ""})
    dated = EnquiryUnderstanding.model_validate({"intent": "greeting", "summary": "x", "confidence": 1, "required_by": "Sun 20 Dec 2026"})
    assert dated.required_by == date(2026, 12, 20)
    dated = EnquiryUnderstanding.model_validate({"intent": "greeting", "summary": "x", "confidence": 1, "required_by": "20 December 2026"})
    assert dated.required_by == date(2026, 12, 20)
    assert u.required_by is u.buyer_type is u.call_date is None and u.products == [] and u.summary == "None"
    with pytest.raises(ValueError):
        EnquiryUnderstanding.model_validate({"intent": "None", "summary": "x", "confidence": 0.9})


def test_an_empty_reply_is_tried_once_more():
    r, _ = run(enquiry, E("greeting"), "LEAD-02", reply=["", "Hello ji."])
    assert r["status"] == "sent" and r["reply"] == "Hello ji."
    r, _ = run(enquiry, E("greeting"), "LEAD-02", reply="")
    assert r["status"] == "handed_over"


# --- S-133 score and call --------------------------------------------------------------------------

def test_qualified_lead_is_scored_assigned_and_offered_a_call():
    r, s = run(enquiry, E("price_request", buyer_type="contractor", **FULL), "LEAD-01")
    lead = s.leads["LEAD-01"]
    # products 10 + quantity 15 + city 10 + date 10 + contractor 15 + asked price 10 + needed soon 10
    # + large order 20 (500 pcs) = 100 (20 Dec is 11 days away: soon, not urgent)
    assert sales.score(lead["details"], lead["signals"], D9) == 100
    assert lead["status"] == "qualified" and lead["owner"] == s.tasks[0]["person"] and "score 100 (hot)" in s.tasks[0]["text"]
    assert "Wed 9 Dec 2026 at 12:00 pm or Wed 9 Dec 2026 at 3:00 pm" in r["facts"] and len(s.tasks) == 1


def test_scoring_rules_are_configurable(monkeypatch):
    monkeypatch.setitem(fd.LEAD_SCORING, "asked_price", 50)
    assert sales.score({}, ["price"], D9) == 50


def test_call_is_booked_once_per_slot():
    ask = E("meeting_request", call_date=date(2026, 12, 10), call_time="11:00")
    r, s = run(enquiry, ask, "LEAD-01")
    assert "Call booked with Neha Kulkarni" in r["facts"] and s.bookings[0]["at"] == "2026-12-10T11:00:00"
    s.leads["LEAD-02"]["owner"] = "Neha Kulkarni"
    r, _ = run(enquiry, ask, "LEAD-02", store=s)
    assert "not available" in r["facts"] and "11:00 am" not in r["facts"] and len(s.bookings) == 1


@pytest.mark.parametrize("day,at", [(date(2026, 12, 13), "11:00"), (date(2026, 12, 10), "21:00"), (D9, "10:30"), (date(2026, 12, 8), "11:00")])
def test_no_call_on_sunday_at_night_too_soon_or_in_the_past(day, at):
    r, s = run(enquiry, E("meeting_request", call_date=day, call_time=at), "LEAD-01")
    assert "not available" in r["facts"] and s.bookings == []


def test_four_baje_is_pm():
    assert sales.asked_time(D9, "4:00") == sales.asked_time(D9, "16:00") == datetime(2026, 12, 9, 16)
    assert sales.asked_time(D9, "soon") is None


# --- S-134 follow-ups ----------------------------------------------------------------------------------

def test_schedule_until_cold():
    s, sent = Store(), []
    for i in range(16):
        on = D9 + timedelta(days=i)
        s.today = on
        p = followups.plan(s, on)
        for who, n, text in p["followups"]:
            L.sent(s.leads[who], text, s.clock(), "followup", n)
            sent.append((i, n)) if who == "LEAD-01" else None
        if "LEAD-01" in p["cold"]:
            sent.append((i, "cold"))
            break
    assert sent == [(1, 1), (3, 2), (7, 3), (14, "cold")]


def test_missed_days_send_one_message_not_three():
    p = followups.plan(Store(), D9 + timedelta(days=8))
    assert [n for who, n, _ in p["followups"] if who == "LEAD-01"] == [3]


@pytest.mark.parametrize("text,out", [
    ("STOP", True), ("please stop", True), ("stop messaging me", True), ("don't message me", True), ("message mat karo", True),
    ("Do not send any more messages", True), ("stop valve 10 pcs", False), ("do not send PVC, send CPVC", False), ("bus stop ke paas delivery", False)])
def test_opt_out_words(text, out):
    lead = Store().leads["LEAD-01"]
    L.received(lead, text, datetime(2026, 12, 9, 10))
    assert lead["opted_out"] is out


def test_a_reply_stops_follow_ups_and_reminds_sales_instead():
    s = Store()
    L.received(s.leads["LEAD-01"], "ok", s.clock())
    p = followups.plan(s, D9 + timedelta(days=1))
    assert "LEAD-01" not in [f[0] for f in p["followups"]] and p["nudges"] == [("LEAD-01", 1)]


# --- S-135 / S-136 export, saving, funnel ----------------------------------------------------------------

def test_export_is_safe_and_complete():
    s = Store()
    C.capture(s, "website", {"name": "=HYPERLINK(1)", "phone": "9800000030", "message": "नमस्ते"})
    rows = list(csv.DictReader(io.StringIO(L.leads_csv(s, lambda d: 1).decode("utf-8-sig"))))
    assert len(rows) == 4 and rows[3]["Name"].startswith("'=") and rows[3]["Phone"] == "919800000030"
    assert "नमस्ते" in L.conversations_csv(s).decode("utf-8-sig")


def test_saved_leads_come_back_and_a_broken_file_is_kept(tmp_path):
    path, s = tmp_path / "leads.json", Store()
    C.capture(s, "indiamart", demo("indiamart"))
    L.save(path, s)
    again = Store()
    assert L.load(path, again) and again.leads == s.leads and again.seen_queries == ["DEMO-1"]
    path.write_text("{oops")
    assert not L.load(path, Store()) and (tmp_path / "leads.broken.json").exists()


def test_funnel_and_response_time():
    s = Store()
    who = C.capture(s, "indiamart", demo("indiamart"))["lead"]
    L.sent(s.leads[who], "Hi", s.clock() + timedelta(minutes=5), "first")
    L.set_status(s.leads["LEAD-01"], "ordered", s.clock())      # straight to an order: counts in every step
    assert funnel.counts(s) == {"new": 4, "talking": 1, "qualified": 1, "quoted": 1, "ordered": 1}
    rows = {r[0]: r for r in funnel.rows(s)}
    assert rows["Response time"][1:] == ("5 min on average", "1 of 1 answers within 15 min")


# --- on the page ---------------------------------------------------------------------------------------------

def pid(server, ref):
    return next(p["id"] for p in server.PEOPLE.values() if p.get("ref") == ref)


def test_page_new_lead_becomes_a_person_and_gets_a_message(page):
    server, agents = page
    server.job("lead_indiamart")
    m = server.MESSAGES[-1]
    assert m["contact_id"] == pid(server, "LEAD-04") and "CPVC" in m["body"] and m["status"] == "sent"
    before = len(server.PEOPLE)
    server.job("lead_website")                                   # the same buyer: merged, no second welcome
    assert len(server.PEOPLE) == before and server.MESSAGES[-1]["contact_id"] != m["contact_id"]
    server.save_setup({"agents": list(agents.AGENTS), "reset": True})
    assert "LEAD-04" not in [p.get("ref") for p in server.PEOPLE.values()]


def test_page_reply_withdraws_a_waiting_follow_up(page, monkeypatch):
    server, agents = page
    server.change("shadow_mode", {"agent": "enquiry"}, True)
    server.move_clock({"minutes": 1440})
    server.job("followups")
    assert len(server.APPROVALS) == 3
    monkeypatch.setattr(agents, "make_llm", None)
    agents._graphs["enquiry"] = enquiry.build_graph(FakeLLM(E("not_interested"), "Thank you ji."), agents._stores["enquiry"])
    server.send({"contact_id": pid(server, "LEAD-01"), "text": "no need", "agent": "enquiry"})
    # closed before the thank-you is approved; its follow-up is gone, the other two and the thank-you wait
    assert agents._stores["enquiry"].leads["LEAD-01"]["status"] == "declined" and len(server.APPROVALS) == 3
    server.job("followups")
    assert len(server.APPROVALS) == 3                            # nothing is drafted twice


def test_page_unclear_message_gets_one_holding_reply_a_day(page):
    server, agents = page
    agents._graphs["enquiry"] = enquiry.build_graph(FakeLLM(E("other")), agents._stores["enquiry"])
    for _ in range(2):
        server.send({"contact_id": pid(server, "LEAD-02"), "text": "??", "agent": "enquiry"})
    assert sum("get back to you" in m["body"] for m in server.MESSAGES) == 1
    assert agents._stores["enquiry"].leads["LEAD-02"]["asked_at"]   # still waits for a real answer


def test_page_paused_agent_keeps_the_lead_and_writes_later(page):
    server, agents = page
    server.change("paused", {"agent": "enquiry"}, True)
    server.new_lead("indiamart", {"RESPONSE": [demo("indiamart"), {"SENDER_NAME": "bad"}, demo("indiamart", 1)]})
    assert server.MESSAGES[-1]["status"] == "blocked"
    server.change("paused", {"agent": "enquiry"}, False)
    n = len(server.MESSAGES)
    server.job("followups")
    assert [m["contact_id"] for m in server.MESSAGES[n:]] == [pid(server, "LEAD-04"), pid(server, "LEAD-05")]


def test_page_buttons_move_the_lead(page):
    server, agents = page
    for step in ("lead_quoted", "lead_ordered"):
        server.press({"action": step, "id": "LEAD-01", "as_contact_id": 1})
    assert agents._stores["enquiry"].leads["LEAD-01"]["status"] == "ordered"
    with pytest.raises(server.Problem):
        server.press({"action": "lead_quoted", "id": "LEAD-99", "as_contact_id": 1})
