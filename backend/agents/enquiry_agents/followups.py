"""Follow-ups until a lead orders, declines or goes cold (S-134). Plain code, no AI.

plan() changes nothing. A follow-up is counted only when it is sent (or rejected by the owner,
which means: skip this one).
"""

from datetime import date, datetime

from backend import fake_data as fd
from backend.core.leads import FINISHED, can_message

QUESTIONS_SHORT = {"products": "which products and sizes you need", "quantity": "the quantity you need",
                   "city": "the delivery city", "required_by": "by when you need it",
                   "buyer_type": "if it is for your own use, a project or resale"}


def hi(lead: dict) -> str:
    name = lead["details"].get("contact_name") or lead["contact"]
    return f"Hi {name.split()[0]} ji" if name else "Hello ji"


def question(details: dict) -> str:
    missing = [text for key, text in QUESTIONS_SHORT.items() if not details.get(key)][:2]
    return f"Could you please tell us {' and '.join(missing)}?" if missing else "Can we help you with anything else?"


def text_for(lead: dict, number: int) -> str:
    texts = fd.FOLLOW_UP_TEMPLATES["quoted" if lead["status"] == "quoted" else "talking"]
    return texts[min(number, len(texts)) - 1].format(
        hi=hi(lead), products=lead["details"].get("products") or "our products", question=question(lead["details"]))


def plan(store, on: date, waiting=()) -> dict:
    """waiting: leads with a draft that is not decided yet.

    Returns {"first": [lead], "followups": [(lead, number, text)], "cold": [lead], "nudges": [(lead, days)]}.
    """
    result = {"first": [], "followups": [], "cold": [], "nudges": []}
    for who, lead in store.leads.items():
        if lead["status"] in FINISHED or lead["opted_out"] or who in waiting:
            continue
        if lead["first_message"] == "due" and can_message(lead):
            result["first"].append(who)
            continue
        since = lead["status_at"] if lead["status"] == "qualified" else lead["asked_at"]
        if since:  # our turn: remind the sales person, not the buyer
            days = (on - datetime.fromisoformat(since).date()).days
            if days >= 1 and lead["nudged_on"] != on.isoformat():
                result["nudges"].append((who, days))
            continue
        if not lead["waiting_since"] or not can_message(lead):
            continue
        days = (on - date.fromisoformat(lead["waiting_since"])).days
        number = sum(d <= days for d in fd.FOLLOW_UP_DAYS)  # a missed day is skipped, never sent twice
        if days >= fd.COLD_AFTER_DAYS and lead["followups_sent"]:
            result["cold"].append(who)
        elif number > lead["followups_sent"]:
            result["followups"].append((who, number, text_for(lead, number)))
    return result
