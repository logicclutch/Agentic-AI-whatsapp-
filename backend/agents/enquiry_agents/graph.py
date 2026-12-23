"""Enquiry agent: what code decides for each message from a potential buyer.

The steps and safety checks are in backend/core/flow.py. Code picks the next
question, books calls in free slots, and leaves prices and stock to the sales team.
"""

from backend.agents.enquiry_agents import documents, sales
from backend.agents.enquiry_agents.prompt import (
    REPLY_PROMPT,
    UNDERSTAND_PROMPT,
    EnquiryUnderstanding,
)
from backend.core.dates import calendar_text
from backend.core.flow import build_flow, handoff, reply_with, task
from backend.core.formatting import nice_date
from backend.core.store import Store

# Asked in this order, at most two at a time.
QUESTIONS = [
    ("products", "which products and sizes are needed"),
    ("quantity", "what quantity is needed"),
    ("city", "which city to deliver to"),
    ("required_by", "by when the goods are needed"),
    ("buyer_type", "is it for own use, a project or resale"),
]
DETAIL_LABELS = {"contact_name": "Name", "company_name": "Company", "products": "Products",
                 "quantity": "Quantity", "city": "City", "buyer_type": "Buyer type",
                 "required_by": "Needed by"}


def _new_details(u: EnquiryUnderstanding) -> dict:
    """What this message tells us about the lead, without the empty fields."""
    found = {
        "contact_name": u.contact_name, "company_name": u.company_name, "city": u.city,
        "buyer_type": u.buyer_type,
        "required_by": nice_date(u.required_by) if u.required_by else None,
        "products": ", ".join(p.name + (f" ({p.specs})" if p.specs else "") for p in u.products),
        "quantity": ", ".join(p.quantity for p in u.products if p.quantity),
    }
    return {k: v for k, v in found.items() if v}


def details_text(details: dict) -> str:
    return ". ".join(f"{label}: {details[k]}" for k, label in DETAIL_LABELS.items() if details.get(k))


def _ask(details: dict) -> str:
    missing = [q for key, q in QUESTIONS if not details.get(key)][:2]
    return f" Ask: {'; '.join(missing)}?" if missing else ""


def decide(store: Store, who: str, u: EnquiryUnderstanding, message: str) -> dict:
    if u.intent == "not_interested":
        return reply_with("Lead closed as not interested. Thank them; no further messages.",
                          [{"kind": "lead_closed", "message": message}])

    lead = store.lead(who)
    new = _new_details(u)
    details = {**lead["details"], **new}
    signals = [s for s, intent in (("price", "price_request"), ("call", "meeting_request")) if u.intent == intent]
    owner = sales.owner_for(store, who)
    changes = [{"kind": "lead_details", "details": new, "signals": signals, "owner": owner}]
    summary = details_text(details) or "no details yet"
    name = details.get("contact_name") or who
    points = sales.score(details, {*lead["signals"], *signals}, store.today)

    def for_sales(text: str) -> dict:
        return {**task("sales", text), "person": owner}

    # Everything sales needs is known for the first time: tell them, and offer the buyer a call.
    qualified_now = sales.is_qualified(details) and lead["status"] not in ("qualified", "quoted", "ordered")
    ask = _ask(details)
    if qualified_now:
        changes.append({"kind": "lead_status", "status": "qualified"})
        if u.intent != "meeting_request":
            changes.append(for_sales(f"Qualified lead {name}, score {points} ({sales.label(points)}). {summary}. Send a quotation."))
            if not any(b["customer"] == who for b in store.bookings):
                ask = " " + sales.offers_text(store, owner, who)

    if u.intent == "greeting":
        return reply_with("Greet them and say we are glad to help." + (ask or " Ask how we can help."), changes)

    if u.intent == "price_request":
        what = ", ".join(x for x in (details.get("products"), details.get("quantity"), details.get("city")) if x)
        if not qualified_now:
            changes.append(for_sales(f"{name} asks for a price. {summary}. Send a quotation."))
        return reply_with(f"Price request noted{f': {what}' if what else ''}. The sales team will send a quotation." + ask, changes)

    if u.intent == "product_enquiry":
        wanted = " ".join(p.name for p in u.products)
        lines = documents.matching_lines(wanted)
        docs = documents.matching(wanted)[:2]
        facts = (f"We sell: {'; '.join(lines)}. The sales team will confirm stock. Share {documents.links_text(docs)}." if lines else
                 "The sales team will check if we can supply this and confirm.")
        if docs:
            changes.append({"kind": "document_sent", "ids": [d["id"] for d in docs]})
        return reply_with(facts + ask, changes + [for_sales(f"{name} asks: \"{message}\". {summary}.")])

    if u.intent == "catalogue_request":
        # the spec sheets for what they want (now, or said earlier), and always the full catalogue
        wanted = " ".join(p.name for p in u.products) or details.get("products", "")
        docs = [*documents.matching(wanted)[:2], documents.LIBRARY["catalogue"]]
        return reply_with(f"Share {documents.links_text(docs)}." + ask,
                          changes + [{"kind": "document_sent", "ids": [d["id"] for d in docs]}])

    if u.intent == "meeting_request":
        at = sales.asked_time(u.call_date, u.call_time)
        if at and sales.is_free(store, owner, at, who):
            when = sales.nice_time(at)
            return reply_with(
                f"Call booked with {owner} from sales on {when}.",
                changes + [{"kind": "call_booked", "with": owner, "at": at.isoformat()},
                           for_sales(f"Call booked with {name} ({lead['phone'] or 'no phone'}) on {when}. "
                                     f"Score {points} ({sales.label(points)}). {summary}.")])
        if at:
            return reply_with("That time is not available for a call. " + sales.offers_text(store, owner, who, u.call_date), changes)
        if u.preferred_call_time and not u.call_date:  # said a time we could not turn into a date
            when = u.preferred_call_time
            return reply_with(f"Call or visit request noted for {when}. The sales team will confirm the time.",
                              changes + [{"kind": "callback", "when": when},
                                         for_sales(f"{name} wants a call or visit: {when}. Confirm it. {summary}.")])
        return reply_with("They want a call or visit. " + sales.offers_text(store, owner, who, u.call_date), changes)

    if u.intent == "gives_details":
        if qualified_now:
            return reply_with(f"All details received. {owner} from the sales team will send a quotation." + ask, changes)
        if ask:
            return reply_with(f"Details noted: {details_text(new) or 'thank them'}." + ask, changes)
        return reply_with(f"Details noted: {details_text(new) or 'thank them'}. The sales team will use them for the quotation.",
                          changes + ([for_sales(f"New details from {name}. {summary}.")] if new else []))

    return handoff("not an enquiry")


def understand_prompt(store: Store, who: str) -> str:
    lead = store.lead(who)
    return UNDERSTAND_PROMPT.format(
        today=nice_date(store.today), calendar=calendar_text(store.today),
        business_name=store.business["name"],
        catalogue="\n".join(f"- {line}" for line in store.catalogue),
        source=lead["source"], lead_known=details_text(lead["details"]) or "Nothing known yet.",
        last_message=next((m["text"] for m in reversed(lead["log"]) if m["dir"] == "out"), None)
        or store.last_sent(who) or lead["last_message"])


def reply_prompt(store: Store, who: str, facts: str) -> str:
    return REPLY_PROMPT.format(
        business_name=store.business["name"],
        contact_name=store.lead(who)["details"].get("contact_name") or "(name not known)", facts=facts)


def build_graph(llm, store: Store, *, shadow_mode: bool = True, checkpointer=None):
    return build_flow(llm, store, schema=EnquiryUnderstanding, understand_prompt=understand_prompt,
                      reply_prompt=reply_prompt, decide=decide,
                      dates=lambda u: [d for d in (u.required_by, u.call_date) if d],
                      person_name=lambda s, who: s.lead(who)["details"].get("contact_name") or who,
                      shadow_mode=shadow_mode, checkpointer=checkpointer)
