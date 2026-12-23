"""Collection agent - the LangGraph flowchart.

One run handles one WhatsApp message from a customer who got a payment reminder.

    understand (AI) -> safety (code) -> decide (code) -> write_reply (AI)
        -> check_reply (code) -> approval (owner, shadow mode) -> send

At any step, if something is unsure or wrong, the run goes to `handoff` and a
person takes over. The AI only reads the message and words the reply; every
decision (what to save, what to promise, what numbers to say) is made by code.

Nothing is saved until the reply is approved and sent. So if the AI misread
the message and the owner rejects the draft, no wrong promise is stored.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from backend.agents.collection_agents.prompt import (
    REPLY_PROMPT,
    UNDERSTAND_PROMPT,
    CollectionUnderstanding,
)
from backend.core.dates import calendar_text, weekday_problems
from backend.core.formatting import inr, nice_date
from backend.core.guards import script_of, undouble, unknown_numbers, wrong_script
from backend.core.store import Store

LOW_CONFIDENCE = 0.7    # below this, a person reads the message
MAX_PROMISE_DAYS = 60   # a promise further away than this goes to the owner
PAID_CHECK_DAYS = 3     # reminders pause this long while accounts checks a "paid" claim

# Added to the reply prompt: answer in the same alphabet the customer used.
SCRIPT_RULE = {
    "latin": "\nThe customer wrote in English letters. Write the reply ONLY in English letters "
             "(Roman script), even if it is Hindi or Hinglish. No Devanagari.",
    "devanagari": "\nThe customer wrote in Devanagari. Write the reply in Devanagari.",
}

DISPUTE_LABELS = {
    "wrong_amount": "amount or rate", "goods_damaged": "damaged goods",
    "short_supply": "short supply", "not_received": "goods not received",
    "returned": "returned goods", "other": "other issue",
}


class State(TypedDict, total=False):
    customer_id: str
    message: str            # what the customer wrote
    understanding: dict     # CollectionUnderstanding, as plain JSON data
    action: str             # "reply" | "no_reply" | "handoff"
    facts: str              # what code decided; the AI words this into a reply
    changes: list[dict]     # what to save once the reply is sent
    draft: str              # the AI's reply
    attempts: int           # how many drafts the AI has written (one retry allowed)
    reply: str              # what was actually sent (after owner edits)
    handoff_reason: str
    status: str             # final result: "sent" | "no_reply" | "handed_over"


def _handoff(reason: str) -> dict:
    return {"action": "handoff", "handoff_reason": reason}


def _text(content) -> str:
    """AI message content can be a string or a list of parts."""
    if isinstance(content, str):
        return content.strip()
    return "".join(p.get("text", "") for p in content if isinstance(p, dict)).strip()


def _dates(u: CollectionUnderstanding) -> list[date]:
    found = [p.pay_date for p in u.promise_parts if p.pay_date]
    return found + ([u.paid_date] if u.paid_date else [])


def _join(refs: list[str]) -> str:
    return " and ".join(refs) if len(refs) <= 2 else ", ".join(refs[:-1]) + " and " + refs[-1]


def understand_context(store: Store, customer_id: str) -> dict:
    """The data our code puts into the UNDERSTAND prompt."""
    c = store.customer(customer_id)
    lines = [
        f"- {i['ref']}  {inr(i['amount'])}  due {nice_date(i['due'])}  "
        f"({(store.today - i['due']).days} days overdue)"
        for i in store.open_invoices(customer_id)
    ]
    return {
        "today": nice_date(store.today),
        "calendar": calendar_text(store.today),
        "customer_name": f"{c['name']} ({c['contact']})",
        "invoices": "\n".join(lines),
        "last_message": store.last_outgoing(customer_id),
    }


# --- decide: one function per intent ------------------------------------------
# Each returns the facts for the reply and the changes to save, or a hand-off.

def _promise(u, invoices, refs, total, today, grace_days=0) -> dict:
    parts = u.promise_parts
    if not parts or any(p.pay_date is None for p in parts):
        return _needs_time(refs, total)
    for p in parts:
        if p.pay_date < today:
            return _handoff(f"promised date {nice_date(p.pay_date)} is in the past")
        if p.pay_date > today + timedelta(days=MAX_PROMISE_DAYS):
            return _handoff(f"promised date {nice_date(p.pay_date)} is more than {MAX_PROMISE_DAYS} days away")

    named = sum((p.amount for p in parts if p.amount is not None), Decimal(0))
    blanks = [p for p in parts if p.amount is None]
    if named > total:
        return _handoff(f"promised {inr(named)} but only {inr(total)} is due")
    if len(blanks) > 1:
        return _handoff("more than one promise part without an amount")
    rest = total - named
    if blanks and rest <= 0:
        return _handoff("promise for 'the rest' but nothing is left")

    filled = [(p.amount if p.amount is not None else rest, p.pay_date) for p in parts]
    filled.sort(key=lambda x: x[1])
    until = filled[-1][1]
    money = ", ".join(f"{inr(a)} on {nice_date(d)}" for a, d in filled)
    facts = f"Promise saved: {money} ({_join(refs)}). Reminders paused until {nice_date(until)}."
    if not blanks and named < total:
        facts += f" Remaining {inr(total - named)} is still due."
    changes = [
        {"kind": "promise", "refs": refs,
         "parts": [{"amount": str(a), "date": d.isoformat()} for a, d in filled]},
        # paused a little past the date (grace), so the money has time to show in the bank
        {"kind": "pause", "refs": refs, "until": (until + timedelta(days=grace_days)).isoformat()},
    ]
    return {"action": "reply", "facts": facts, "changes": changes}


def _paid(u, refs, today) -> dict:
    amount = f"of {inr(u.paid_amount)} " if u.paid_amount else ""
    until = today + timedelta(days=PAID_CHECK_DAYS)
    changes = [
        {"kind": "payment_claim", "refs": refs, "amount": str(u.paid_amount) if u.paid_amount else None,
         "paid_date": u.paid_date.isoformat() if u.paid_date else None,
         "reference": u.payment_reference},
        {"kind": "pause", "refs": refs, "until": until.isoformat()},
        {"kind": "task", "team": "accounts",
         "text": f"Customer says payment {amount}made for {_join(refs)}"
                 + (f", reference {u.payment_reference}" if u.payment_reference else ", no reference yet")
                 + ". Check the bank statement and mark it in Tally."},
    ]
    if u.payment_reference:
        facts = (f"Payment {amount}with reference {u.payment_reference} noted for {_join(refs)}. "
                 "The accounts team will check it and confirm.")
    else:
        facts = (f"Payment {amount}not yet found in our records. Ask for the UPI transaction "
                 "reference (UTR) so the accounts team can match it.")
    return {"action": "reply", "facts": facts, "changes": changes}


def _dispute(u, refs, message, accountant=None) -> dict:
    label = DISPUTE_LABELS.get(u.dispute_type or "other", "other issue")
    changes = [
        {"kind": "dispute", "refs": refs, "type": u.dispute_type, "message": message},
        {"kind": "pause", "refs": refs, "until": None},
        {"kind": "task", "team": "accounts", "person": accountant,
         "text": f"Dispute on {_join(refs)} ({label}): \"{message}\". Call the customer, "
                 "then mark the case resolved so reminders start again."},
    ]
    facts = (f"Dispute raised for {_join(refs)} ({label}). Reminders for {_join(refs)} paused. "
             "Our accounts team will contact the customer.")
    return {"action": "reply", "facts": facts, "changes": changes}


def _needs_time(refs, total) -> dict:
    facts = (f"No payment date given yet. Amount due: {inr(total)} ({_join(refs)}). "
             "Ask politely by which date they can pay.")
    return {"action": "reply", "facts": facts, "changes": []}


def _question(u, invoices, refs, total, business) -> dict:
    qt = u.question_type
    if qt == "amount_due":
        lines = ", ".join(f"{i['ref']} {inr(i['amount'])} (due {nice_date(i['due'])})" for i in invoices)
        return {"action": "reply", "facts": f"Amount due: {inr(total)} - {lines}.", "changes": []}
    if qt == "bank_details":
        facts = f"Bank details: {business['bank_details']}. Amount due: {inr(total)} ({_join(refs)})."
        return {"action": "reply", "facts": facts, "changes": []}
    if qt in ("invoice_copy", "ledger"):
        what = f"invoice copy of {_join(refs)}" if qt == "invoice_copy" else "ledger statement"
        changes = [{"kind": "task", "team": "accounts", "text": f"Send the {what} on WhatsApp."}]
        facts = f"The accounts team will share the {what} on WhatsApp shortly."
        return {"action": "reply", "facts": facts, "changes": changes}
    return _handoff("question the agent cannot answer")


# --- the graph -------------------------------------------------------------------

def build_graph(llm, store: Store, *, shadow_mode: bool = True, checkpointer=None):
    """Build the Collection agent.

    llm         - a LangChain chat model (real, or a fake one in tests)
    store       - where data is read from and saved to
    shadow_mode - True: the owner approves every reply before it is sent
    """
    understander = llm.with_structured_output(CollectionUnderstanding, method="function_calling")

    def understand(state: State) -> dict:
        cid = state["customer_id"]
        store.log(cid, "received", state["message"])
        prompt = UNDERSTAND_PROMPT.format(**understand_context(store, cid))
        try:
            out = understander.invoke([("system", prompt), ("human", state["message"])])
        except Exception as e:  # rate limit, bad answer from the model, network...
            return _handoff(f"AI could not read the message ({type(e).__name__}: {str(e)[:120]})")
        if out is None:
            return _handoff("AI returned nothing")
        data = out.model_dump(mode="json")
        store.log(cid, "understood", data)
        return {"understanding": data}

    def safety(state: State) -> dict:
        cid = state["customer_id"]
        u = CollectionUnderstanding.model_validate(state["understanding"])
        problems = []
        if u.confidence < LOW_CONFIDENCE:
            problems.append(f"AI not sure ({u.confidence:.2f})")
        if u.intent == "other":
            problems.append("message is not about payment")
        problems += weekday_problems(state["message"], _dates(u))
        known = {i["ref"] for i in store.open_invoices(cid)}
        unknown = [r for r in u.invoice_refs if r.upper().replace(" ", "") not in known]
        if unknown:
            problems.append(f"invoice not found for this customer: {', '.join(unknown)}")
        return _handoff("; ".join(problems)) if problems else {}

    def decide(state: State) -> dict:
        cid = state["customer_id"]
        u = CollectionUnderstanding.model_validate(state["understanding"])
        invoices = store.open_invoices(cid)
        named = {r.upper().replace(" ", "") for r in u.invoice_refs}
        if named:
            invoices = [i for i in invoices if i["ref"] in named]
        if not invoices:
            return _handoff("customer has no open invoices")
        refs = [i["ref"] for i in invoices]
        total = sum((i["amount"] for i in invoices), Decimal(0))

        if u.intent == "promise":
            result = _promise(u, invoices, refs, total, store.today, store.promise_grace_days)
        elif u.intent == "paid":
            result = _paid(u, refs, store.today)
        elif u.intent == "dispute":
            result = _dispute(u, refs, state["message"], store.accountant)
        elif u.intent == "needs_time":
            result = _needs_time(refs, total)
        elif u.intent == "question":
            result = _question(u, invoices, refs, total, store.business)
        elif u.intent == "acknowledged":
            result = {"action": "no_reply", "status": "no_reply", "changes": []}
        else:
            result = _handoff("not about payment")
        store.log(cid, "decided", {k: result.get(k) for k in ("action", "facts", "handoff_reason")})
        return result

    def write_reply(state: State) -> dict:
        cid = state["customer_id"]
        prompt = REPLY_PROMPT.format(business_name=store.business["name"],
                                     customer_name=store.customer(cid)["contact"],
                                     facts=state["facts"])
        prompt += SCRIPT_RULE[script_of(state["message"])]
        attempts = state.get("attempts", 0) + 1
        if attempts > 1:
            prompt += ("\nYour last draft used the wrong alphabet. Follow the alphabet rule above." if state.get("draft")
                       else "\nYour last draft was empty. Write the message now.")
        try:
            msg = llm.invoke([("system", prompt), ("human", state["message"])])
        except Exception as e:
            return _handoff(f"AI could not write the reply ({type(e).__name__})")
        return {"draft": undouble(_text(msg.content)), "attempts": attempts}

    def check_reply(state: State) -> dict:
        draft = state.get("draft", "")
        if not draft:
            if state.get("attempts", 1) < 2:
                return {"action": "retry"}
            return _handoff("AI wrote an empty reply")
        invented = unknown_numbers(draft, state["facts"])
        if invented:
            return _handoff(f"reply had numbers that are not in the facts: {', '.join(invented)}")
        if wrong_script(state["message"], draft):
            if state.get("attempts", 1) < 2:
                return {"action": "retry"}
            return _handoff("reply is in a different alphabet than the customer used")
        return {"action": "reply"}

    def approval(state: State) -> dict:
        # Pauses the run here. The owner's answer comes back as `decision`.
        # Keep this node free of side effects: LangGraph re-runs it on resume.
        decision = interrupt({
            "customer": store.customer(state["customer_id"])["name"],
            "message": state["message"],
            "summary": state["understanding"].get("summary"),
            "facts": state["facts"],
            "draft": state["draft"],
        })
        choice = (decision or {}).get("action")
        if choice == "approve":
            return {"reply": state["draft"]}
        if choice == "edit" and (decision.get("text") or "").strip():
            return {"reply": decision["text"].strip()}
        return _handoff("owner rejected the draft")

    def send(state: State) -> dict:
        cid = state["customer_id"]
        reply = state.get("reply") or state["draft"]
        for change in state.get("changes", []):
            store.apply(cid, change)
        store.send(cid, reply)
        return {"reply": reply, "status": "sent"}

    def handoff(state: State) -> dict:
        store.handoff(state["customer_id"], state["message"],
                      state["handoff_reason"], state.get("draft"))
        return {"status": "handed_over"}

    def go(next_step: str):
        """Route to `handoff` if the last step asked for it, else to next_step."""
        return lambda s: "handoff" if s.get("action") == "handoff" else next_step

    def after_decide(s: State) -> str:
        return {"handoff": "handoff", "no_reply": END}.get(s.get("action"), "write_reply")

    g = StateGraph(State)
    for name, fn in [("understand", understand), ("safety", safety), ("decide", decide),
                     ("write_reply", write_reply), ("check_reply", check_reply),
                     ("approval", approval), ("send", send), ("handoff", handoff)]:
        g.add_node(name, fn)

    g.add_edge(START, "understand")
    g.add_conditional_edges("understand", go("safety"), ["safety", "handoff"])
    g.add_conditional_edges("safety", go("decide"), ["decide", "handoff"])
    g.add_conditional_edges("decide", after_decide, ["write_reply", "handoff", END])
    g.add_conditional_edges("write_reply", go("check_reply"), ["check_reply", "handoff"])
    after_check = "approval" if shadow_mode else "send"

    def after_check_reply(s: State) -> str:
        return {"handoff": "handoff", "retry": "write_reply"}.get(s.get("action"), after_check)

    g.add_conditional_edges("check_reply", after_check_reply, [after_check, "write_reply", "handoff"])
    if shadow_mode:
        g.add_conditional_edges("approval", go("send"), ["send", "handoff"])
    g.add_edge("send", END)
    g.add_edge("handoff", END)

    # The checkpointer remembers a paused run (waiting for the owner) by thread id.
    return g.compile(checkpointer=checkpointer or InMemorySaver())
