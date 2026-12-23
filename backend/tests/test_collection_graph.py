"""Tests for the Collection agent's flowchart (graph.py), using a fake AI.

No API key, no cost, runs in about a second:
    ./venv/bin/python -m pytest backend/tests -q

These check the CODE around the AI: routing, safety checks, owner approval,
what gets saved. How well the real AI understands messages is checked
separately by backend/evals/run.py.
"""

import itertools
from datetime import date
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage
from langgraph.types import Command

from backend.agents.collection_agents.graph import build_graph
from backend.agents.collection_agents.prompt import CollectionUnderstanding, PaymentPart
from backend.core.store import Store

FRI = date(2026, 12, 11)   # fake "today" is Wed 9 Dec 2026
SAT = date(2026, 12, 12)
_ids = itertools.count()


class FakeLLM:
    """Returns a fixed understanding and a fixed reply, and counts the calls."""

    def __init__(self, understanding=None, reply="Thank you Ramesh ji, noted.", error=None):
        self.understanding, self.reply, self.error = understanding, reply, error
        self.reply_calls = 0

    def with_structured_output(self, schema, method=None):
        outer = self

        class Structured:
            def invoke(self, messages):
                if outer.error:
                    raise outer.error
                return outer.understanding

        return Structured()

    def invoke(self, messages):
        # `reply` can be a list: one draft per call (to test the retry).
        replies = self.reply if isinstance(self.reply, list) else [self.reply]
        text = replies[min(self.reply_calls, len(replies) - 1)]
        self.reply_calls += 1
        return AIMessage(content=text)


def understood(intent, **kw):
    return CollectionUnderstanding(intent=intent, summary="test", confidence=kw.pop("confidence", 0.95), **kw)


def run(llm, message, customer="CUST-01", owner=None, shadow_mode=True):
    """Run one message. `owner` is the owner's answer if the run stops for approval."""
    store = Store()
    graph = build_graph(llm, store, shadow_mode=shadow_mode)
    config = {"configurable": {"thread_id": f"t{next(_ids)}"}}
    result = graph.invoke({"customer_id": customer, "message": message}, config)
    paused = "__interrupt__" in result
    if paused and owner is not None:
        result = graph.invoke(Command(resume=owner), config)
    return result, store, paused


APPROVE = {"action": "approve"}

# --- the normal paths ---------------------------------------------------------------


def test_promise_approved_is_saved_and_sent():
    llm = FakeLLM(understood("promise", promise_parts=[PaymentPart(pay_date=FRI)]),
                  reply="Thank you Ramesh ji, noted ₹50,000 by Fri 11 Dec.")
    result, store, paused = run(llm, "Friday tak pakka kar dunga", owner=APPROVE)

    assert paused, "shadow mode must wait for the owner"
    assert result["status"] == "sent"
    assert "₹50,000" in result["facts"]                      # INV-102 + INV-108, filled by code
    assert store.outbox == [{"customer": "CUST-01", "text": llm.reply}]
    assert store.promises[0]["parts"] == [{"amount": "50000", "date": "2026-12-11"}]
    # paused until the promised Friday plus 1 grace day
    assert store.paused == {"INV-102": "2026-12-12", "INV-108": "2026-12-12"}
    assert store.reminders_paused("INV-102", SAT) and not store.reminders_paused("INV-102", date(2026, 12, 13))


def test_split_promise_fills_the_rest():
    parts = [PaymentPart(pay_date=date(2026, 12, 14), amount=Decimal(20000)),
             PaymentPart(pay_date=date(2026, 12, 31))]
    llm = FakeLLM(understood("promise", promise_parts=parts), reply="Noted ji.")
    result, store, _ = run(llm, "20k Monday, baaki month end", owner=APPROVE)
    assert [p["amount"] for p in store.promises[0]["parts"]] == ["20000", "30000"]
    assert store.paused["INV-102"] == "2027-01-01"


def test_paid_without_reference_asks_for_utr_and_makes_task():
    llm = FakeLLM(understood("paid", paid_amount=Decimal(25000)), reply="Ji, please share the UTR.")
    result, store, _ = run(llm, "Paid 25k yesterday via UPI", owner=APPROVE)
    assert "UTR" in result["facts"]
    assert store.payment_claims[0]["amount"] == "25000"
    assert store.tasks[0]["team"] == "accounts"
    assert store.paused["INV-102"] == "2026-12-12"           # paused 3 days while accounts checks


def test_dispute_pauses_reminders_until_resolved():
    llm = FakeLLM(understood("dispute", dispute_type="wrong_amount", invoice_refs=["INV-102"]),
                  reply="Sorry for the trouble, our accounts team will call you.")
    result, store, _ = run(llm, "INV-102 me rate galat lagaya hai", owner=APPROVE)
    assert store.paused == {"INV-102": None}                 # only the disputed invoice
    assert store.disputes[0]["refs"] == ["INV-102"]


def test_bank_details_come_from_our_data():
    llm = FakeLLM(understood("question", question_type="bank_details"),
                  reply="A/c 50200012345678, IFSC HDFC0001234.")
    result, store, _ = run(llm, "bank details bhej do", owner=APPROVE)
    assert "50200012345678" in result["facts"]
    assert result["status"] == "sent"


def test_ok_gets_no_reply():
    llm = FakeLLM(understood("acknowledged"))
    result, store, paused = run(llm, "ok")
    assert result["status"] == "no_reply" and not paused
    assert store.outbox == [] and llm.reply_calls == 0

# --- the owner's choices ---------------------------------------------------------------


def test_owner_edit_sends_the_edited_text():
    llm = FakeLLM(understood("promise", promise_parts=[PaymentPart(pay_date=FRI)]))
    result, store, _ = run(llm, "Friday tak", owner={"action": "edit", "text": "Thik hai ji, dhanyavaad."})
    assert store.outbox[0]["text"] == "Thik hai ji, dhanyavaad."


def test_owner_reject_saves_nothing():
    llm = FakeLLM(understood("promise", promise_parts=[PaymentPart(pay_date=FRI)]))
    result, store, _ = run(llm, "Friday tak", owner={"action": "reject"})
    assert result["status"] == "handed_over"
    assert store.outbox == [] and store.promises == [] and store.paused == {}


def test_without_shadow_mode_it_sends_directly():
    llm = FakeLLM(understood("promise", promise_parts=[PaymentPart(pay_date=FRI)]))
    result, store, paused = run(llm, "Friday tak", shadow_mode=False)
    assert not paused and result["status"] == "sent"

# --- the safety checks: each must hand over to a person and send nothing ------------


@pytest.mark.parametrize("message, understanding, reason", [
    ("kuch samajh nahi aaya", understood("promise", confidence=0.5,
                                         promise_parts=[PaymentPart(pay_date=FRI)]), "not sure"),
    ("Friday tak", understood("promise", promise_parts=[PaymentPart(pay_date=SAT)]), "Friday"),
    ("INV-999 ka kya", understood("question", question_type="amount_due",
                                  invoice_refs=["INV-999"]), "INV-999"),
    ("Mon ko 90k", understood("promise", promise_parts=[
        PaymentPart(pay_date=date(2026, 12, 14), amount=Decimal(90000))]), "only ₹50,000 is due"),
    ("paid on 1st", understood("promise", promise_parts=[PaymentPart(pay_date=date(2026, 12, 1))]), "past"),
    ("March me", understood("promise", promise_parts=[PaymentPart(pay_date=date(2027, 3, 31))]), "60 days"),
    ("who is this", understood("other"), "not about payment"),
    ("send me the GST certificate", understood("question", question_type="other"), "cannot answer"),
])
def test_unsure_cases_go_to_a_person(message, understanding, reason):
    llm = FakeLLM(understanding)
    result, store, paused = run(llm, message)
    assert result["status"] == "handed_over" and not paused
    assert reason in result["handoff_reason"]
    assert store.outbox == [] and store.handoffs and llm.reply_calls == 0


def test_invented_number_in_reply_is_blocked():
    llm = FakeLLM(understood("promise", promise_parts=[PaymentPart(pay_date=FRI)]),
                  reply="Noted ji, ₹45,000 by Friday.")          # ₹45,000 is not in the facts
    result, store, paused = run(llm, "Friday tak")
    assert result["status"] == "handed_over" and not paused
    assert "45000" in result["handoff_reason"]
    assert store.handoffs[0]["draft"] == llm.reply              # the person can see the bad draft


def test_ai_error_goes_to_a_person():
    llm = FakeLLM(error=RuntimeError("rate limit"))
    result, store, _ = run(llm, "Friday tak")
    assert result["status"] == "handed_over" and "rate limit" in result["handoff_reason"]


def test_every_step_is_in_the_audit_log():
    llm = FakeLLM(understood("promise", promise_parts=[PaymentPart(pay_date=FRI)]))
    _, store, _ = run(llm, "Friday tak", owner=APPROVE)
    events = [a["event"] for a in store.audit]
    assert events == ["received", "understood", "decided", "saved promise", "saved pause", "sent"]


# --- reply must use the same alphabet as the customer -------------------------------

HINDI_REPLY = "रमेश जी, असुविधा के लिए क्षमा करें। हमारी टीम संपर्क करेगी।"
HINGLISH_REPLY = "Ramesh ji, takleef ke liye maafi. Hamari accounts team aapse baat karegi."


def test_wrong_alphabet_is_retried_once():
    llm = FakeLLM(understood("dispute", dispute_type="wrong_amount", invoice_refs=["INV-102"]),
                  reply=[HINDI_REPLY, HINGLISH_REPLY])
    result, store, _ = run(llm, "INV-102 me rate galat lagaya hai", owner=APPROVE)
    assert llm.reply_calls == 2
    assert store.outbox[0]["text"] == HINGLISH_REPLY


def test_wrong_alphabet_twice_goes_to_a_person():
    llm = FakeLLM(understood("dispute", dispute_type="wrong_amount", invoice_refs=["INV-102"]),
                  reply=HINDI_REPLY)
    result, store, paused = run(llm, "INV-102 me rate galat lagaya hai")
    assert llm.reply_calls == 2 and not paused
    assert "alphabet" in result["handoff_reason"] and store.outbox == []


def test_devanagari_message_gets_devanagari_reply():
    llm = FakeLLM(understood("dispute", dispute_type="wrong_amount", invoice_refs=["INV-102"]),
                  reply=HINDI_REPLY)
    result, store, _ = run(llm, "INV-102 में रेट गलत लगाया है", owner=APPROVE)
    assert llm.reply_calls == 1 and store.outbox[0]["text"] == HINDI_REPLY


def test_pause_never_gets_shorter():
    store = Store()
    store.apply("CUST-01", {"kind": "pause", "refs": ["INV-102"], "until": None})          # dispute
    store.apply("CUST-01", {"kind": "pause", "refs": ["INV-102", "INV-108"], "until": "2026-12-12"})
    store.apply("CUST-01", {"kind": "pause", "refs": ["INV-108"], "until": "2026-12-10"})
    assert store.paused == {"INV-102": None, "INV-108": "2026-12-12"}
