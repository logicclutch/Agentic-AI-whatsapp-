"""Order-status agent: what code decides for each kind of message about an order.

The steps and safety checks are in backend/core/flow.py. The AI never confirms
a change, a cancellation or a date: those always go to a team as a task.
"""

import re

from backend.agents.order_status_agents.prompt import (
    REPLY_PROMPT,
    UNDERSTAND_PROMPT,
    OrderUnderstanding,
)
from backend.core.dates import calendar_text
from backend.core.flow import build_flow, handoff, no_reply, reply_with, task
from backend.core.formatting import nice_date
from backend.core.store import Store

DOCUMENTS = {
    "invoice": ("invoice copy", "accounts"), "eway_bill": ("e-way bill", "dispatch"),
    "lr_tracking": ("LR / tracking number", "dispatch"),
    "test_certificate": ("test certificate", "production"),
}
COMPLAINTS = {  # type -> (label, team, what to ask the customer for)
    "damaged": ("damaged goods", "dispatch", "a photo of the damaged goods"),
    "wrong_item": ("wrong item", "dispatch", "a photo of the goods received"),
    "short_quantity": ("short quantity", "dispatch", "a photo of the delivery challan"),
    "quality": ("quality problem", "production", "a photo of the problem"),
    "late_delivery": ("late delivery", "production", None),
    "other": ("problem with the order", "dispatch", None),
}


def _key(ref: str) -> str:
    """'SO-501', 'so 501' and '501' all mean the same order."""
    return re.sub(r"\D", "", ref)


def _line(o: dict) -> str:
    """One order as a fact sentence."""
    text = f"Order {o['ref']} ({o['items']}): status {o['status']}."
    if o["dispatch"]:
        text += f" {o['dispatch']}."
    if o["status"] == "delayed":
        text += f" It was promised for {nice_date(o['promised'])}."
    elif o["status"] != "delivered":
        text += f" Expected delivery {nice_date(o['promised'])}."
    return text


def _unknown_orders(store: Store, who: str, u: OrderUnderstanding) -> list[str]:
    known = {_key(o["ref"]) for o in store.open_orders(who)}
    bad = [r for r in u.order_refs if _key(r) not in known]
    return [f"order not found for this customer: {', '.join(bad)}"] if bad else []


def decide(store: Store, who: str, u: OrderUnderstanding, message: str) -> dict:
    if u.intent == "acknowledged":
        return no_reply()
    name = store.customer(who)["name"]
    if u.intent == "new_order":
        items = ", ".join(u.product_mentions)
        return reply_with(
            f"New order request{f' for {items}' if items else ''} noted. "
            "Our sales team will contact the customer to confirm the details.",
            [task("sales", f"{name} wants to place a new order: \"{message}\"")])

    orders = store.open_orders(who)
    named = {_key(r) for r in u.order_refs}
    if named:
        orders = [o for o in orders if _key(o["ref"]) in named]
    if not orders:
        return handoff("customer has no orders")
    refs = [o["ref"] for o in orders]
    which = " or ".join(f"{o['ref']} ({o['items']})" for o in orders)

    if u.intent == "status":
        return reply_with(" ".join(_line(o) for o in orders))

    if u.intent == "documents":
        if u.document_type not in DOCUMENTS:
            return handoff("document the agent cannot share")
        label, team = DOCUMENTS[u.document_type]
        if u.document_type == "lr_tracking":
            # The LR number is part of the dispatch details, so it can be given right away.
            return reply_with(" ".join(
                _line(o) if "LR" in (o["dispatch"] or "")
                else f"{_line(o)} No LR number is available for it yet." for o in orders))
        return reply_with(f"The {team} team will share the {label} for {' and '.join(refs)} on WhatsApp.",
                          [task(team, f"Send {name} the {label} for {' and '.join(refs)}.")])

    if u.intent == "change_request":
        if len(orders) > 1:
            return reply_with(f"Change request received. Ask which order it is for: {which}.")
        o = orders[0]
        what = u.change_details or message
        facts = (f"Change request for {o['ref']} sent to the sales team: {what}. "
                 "Not confirmed yet - the team will confirm.")
        if o["status"] in ("dispatched", "delivered"):
            facts += f" The order is already {o['status']}."
        return reply_with(facts, [
            {"kind": "order_change", "refs": refs, "details": what},
            task("sales", f"{name} asks to change {o['ref']} (status: {o['status']}): {what}. Confirm or refuse.")])

    if u.intent == "complaint":
        label, team, photo = COMPLAINTS.get(u.complaint_type or "other", COMPLAINTS["other"])
        urgent = u.urgency == "urgent"
        on = refs if len(orders) == 1 else []
        facts = f"Complaint logged{f' for {refs[0]}' if on else ''}: {label}."
        if u.complaint_type == "late_delivery":
            facts += " " + " ".join(_line(o) for o in orders)
        elif not on:
            facts += f" Ask which order it is about: {which}."
        if photo:
            facts += f" Ask for {photo}."
        facts += f" {'Marked urgent. ' if urgent else ' '}Our {team} team will check and contact the customer."
        return reply_with(" ".join(facts.split()), [
            {"kind": "complaint", "refs": on, "type": u.complaint_type, "urgent": urgent, "message": message},
            task(team, f"{'URGENT: ' if urgent else ''}{name} complains about {label}"
                       f" ({' or '.join(refs)}): \"{message}\"")])

    return handoff("not about an order")


def understand_prompt(store: Store, who: str) -> str:
    c = store.customer(who)
    lines = [f"- {o['ref']}: {o['items']} | status: {o['status']} | promised: {nice_date(o['promised'])}"
             + (f" | {o['dispatch']}" if o["dispatch"] else "") for o in store.open_orders(who)]
    return UNDERSTAND_PROMPT.format(
        today=nice_date(store.today), calendar=calendar_text(store.today),
        customer_name=f"{c['name']} ({c['contact']})", orders="\n".join(lines) or "(none)",
        last_message=store.last_sent(who) or "(none)")


def reply_prompt(store: Store, who: str, facts: str) -> str:
    return REPLY_PROMPT.format(business_name=store.business["name"],
                               customer_name=store.customer(who)["contact"], facts=facts)


def build_graph(llm, store: Store, *, shadow_mode: bool = True, checkpointer=None):
    return build_flow(llm, store, schema=OrderUnderstanding, understand_prompt=understand_prompt,
                      reply_prompt=reply_prompt, decide=decide, problems=_unknown_orders,
                      person_name=lambda s, who: s.customer(who)["name"],
                      shadow_mode=shadow_mode, checkpointer=checkpointer)
