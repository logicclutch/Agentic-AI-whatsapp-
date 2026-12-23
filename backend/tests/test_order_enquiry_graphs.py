"""Tests for the Order-status and Enquiry agents' decisions, using a fake AI (no API key needed)."""

import itertools
from datetime import date

from langgraph.types import Command

from backend.agents.enquiry_agents import graph as enquiry
from backend.agents.enquiry_agents.prompt import EnquiryUnderstanding, ProductInterest
from backend.agents.order_status_agents import graph as order
from backend.agents.order_status_agents.prompt import OrderUnderstanding
from backend.core.store import Store
from backend.tests.test_collection_graph import APPROVE, FakeLLM

_ids = itertools.count()


def O(intent, **kw):
    return OrderUnderstanding(intent=intent, summary="t", confidence=kw.pop("confidence", 0.95), **kw)


def E(intent, **kw):
    return EnquiryUnderstanding(intent=intent, summary="t", confidence=0.95, **kw)


def run(module, u, who, message="hello", owner=APPROVE, reply="Thank you, noted.", store=None):
    store = store or Store()
    graph = module.build_graph(FakeLLM(u, reply), store)
    config = {"configurable": {"thread_id": f"x{next(_ids)}"}}
    result = graph.invoke({"customer_id": who, "message": message}, config)
    if "__interrupt__" in result:
        result = graph.invoke(Command(resume=owner), config)
    return result, store


# --- orders ---

def test_status_gives_dispatch_details():
    r, _ = run(order, O("status"), "CUST-01")
    assert r["status"] == "sent" and "LR 88412" in r["facts"] and "10 Dec 2026" in r["facts"]


def test_order_ref_in_any_spelling():
    r, _ = run(order, O("status", order_refs=["so 498"]), "CUST-02")
    assert "SO-498" in r["facts"] and "SO-503" not in r["facts"]


def test_other_customers_order_goes_to_a_person():
    r, s = run(order, O("status", order_refs=["SO-498"]), "CUST-01")
    assert r["status"] == "handed_over" and s.outbox == []


def test_cancel_is_never_confirmed():
    r, s = run(order, O("change_request", change_details="cancel the order"), "CUST-05")
    assert "Not confirmed yet" in r["facts"]
    assert s.order_changes[0]["refs"] == ["SO-505"] and s.tasks[0]["team"] == "sales"


def test_change_with_two_orders_asks_which_one():
    r, s = run(order, O("change_request", change_details="cancel"), "CUST-02")
    assert "Ask which order" in r["facts"] and s.order_changes == []


def test_urgent_late_complaint():
    r, s = run(order, O("complaint", complaint_type="late_delivery", urgency="urgent"), "CUST-04")
    assert "12 Dec" in r["facts"] and s.complaints[0]["urgent"] and s.tasks[0]["text"].startswith("URGENT")


def test_order_rejected_draft_saves_nothing():
    r, s = run(order, O("complaint", complaint_type="damaged"), "CUST-03", owner={"action": "reject"})
    assert r["status"] == "handed_over" and s.complaints == s.tasks == s.outbox == []


def test_order_invented_number_is_blocked():
    r, s = run(order, O("status"), "CUST-01", reply="It arrives 25 Dec.")
    assert r["status"] == "handed_over" and "25" in r["handoff_reason"] and s.outbox == []


def test_order_low_confidence_other_and_ok():
    assert run(order, O("status", confidence=0.5), "CUST-01")[0]["status"] == "handed_over"
    assert run(order, O("other"), "CUST-01")[0]["status"] == "handed_over"
    assert run(order, O("acknowledged"), "CUST-01")[0]["status"] == "no_reply"


# --- enquiries ---

def test_price_request_never_gives_a_price():
    u = E("price_request", products=[ProductInterest(name="PVC pipe 4 inch", quantity="500 pcs")], city="Pune")
    r, s = run(enquiry, u, "LEAD-01")
    assert "sales team will send a quotation" in r["facts"] and "₹" not in r["facts"]
    assert s.lead("LEAD-01")["details"]["city"] == "Pune" and s.tasks[0]["team"] == "sales"


def test_lead_is_remembered_and_questions_move_on():
    s = Store()
    r, _ = run(enquiry, E("gives_details", products=[ProductInterest(name="Water tank", quantity="5")]), "LEAD-03", store=s)
    assert "which city" in r["facts"] and "quantity is needed" not in r["facts"]
    r, _ = run(enquiry, E("gives_details", city="Pune", required_by=date(2026, 12, 20)), "LEAD-03", store=s)
    assert "All details received" in r["facts"] and len(s.tasks) == 1


def test_catalogue_link_and_product_match():
    r, _ = run(enquiry, E("catalogue_request"), "LEAD-02")
    assert "/docs/catalogue" in r["facts"]
    r, _ = run(enquiry, E("product_enquiry", products=[ProductInterest(name="CPVC pipe 1 inch")]), "LEAD-02")
    assert "CPVC pipes" in r["facts"] and "; PVC" not in r["facts"] and "Water tanks" not in r["facts"]


def test_call_is_not_confirmed_and_not_interested_closes():
    r, s = run(enquiry, E("meeting_request", preferred_call_time="Thu 10 Dec 11 am"), "LEAD-01")
    assert "will confirm the time" in r["facts"] and s.callbacks
    r, s = run(enquiry, E("not_interested"), "LEAD-01")
    assert s.lead("LEAD-01")["closed"]


def test_existing_customer_can_enquire():
    r, s = run(enquiry, E("catalogue_request"), "CUST-01")
    assert r["status"] == "sent" and s.lead("CUST-01")["source"] == "Existing customer"


def test_reply_written_twice_is_sent_once():
    r, _ = run(order, O("status"), "CUST-01", reply="Aapka order raste mein hai ji." * 2)
    assert r["reply"] == "Aapka order raste mein hai ji."
