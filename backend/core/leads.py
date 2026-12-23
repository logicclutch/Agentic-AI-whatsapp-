"""One lead's record: status, conversation, follow-up state. Also saves the leads to a file and exports them.

Dates are kept as ISO text so that a lead can be written to the file as it is.
"""

import csv
import io
import json
import os
import re
from datetime import datetime
from pathlib import Path

STATUSES = {"new": "New", "talking": "In conversation", "qualified": "Qualified", "quoted": "Quoted",
            "ordered": "Ordered", "declined": "Not interested", "cold": "Gone cold"}
FUNNEL = ["new", "talking", "qualified", "quoted", "ordered"]
FINISHED = ("ordered", "declined", "cold")  # no more follow-ups

# Only when the message is about our messages: "stop valve 10 pcs" is a product.
_STOP = re.compile(
    r"^\W*(please\s+|pls\s+)?(stop|unsubscribe|opt[ -]?out)(\s+(it|this|please|pls|karo|kijiye|messages?|messaging)(\s+me)?)*\W*$"
    r"|\b(don'?t|do not|stop|mat)\s+(message|messaging|msg)\b"
    r"|\b(don'?t|do not|stop)\s+send(ing)?\s+(me\s+)?(any\s+)?(more\s+)?(messages?|msgs?)\b"
    r"|\b(messages?|msgs?)\s+(mat|band)\b", re.I)


def new_lead(contact, source, *, phone=None, email=None, telegram=None, details=None, last_message="(none)", at: datetime) -> dict:
    return {
        "contact": contact, "source": source, "sources": [source], "phone": phone, "email": email,
        "telegram": telegram,    # their Telegram chat id: answers go there
        "other_phones": [], "details": dict(details or {}), "last_message": last_message,
        "status": "new", "status_at": _iso(at), "reached": {"new": _iso(at)}, "closed": False, "opted_out": False,
        "owner": None, "signals": [], "documents": [], "created_at": _iso(at),
        "asked_at": None,        # they wrote or enquired, and we have not answered yet
        "responses": [],         # minutes we took to answer, one number per answer
        "first_message": None,   # "due" until our first message to a captured lead is sent or rejected
        "waiting_since": None,   # the day of our last message, while we wait for their reply
        "followups_sent": 0, "nudged_on": None, "holding_on": None,
        "log": [],               # {"at", "dir": "in" | "out", "text"}
    }


def can_message(lead: dict) -> bool:
    return bool(lead["phone"] or lead["telegram"])


def _iso(at: datetime) -> str:
    return at.isoformat(timespec="seconds")


def set_status(lead: dict, status: str, at: datetime) -> None:
    lead["status"], lead["closed"] = status, status == "declined"
    lead["status_at"] = _iso(at)
    if status in FUNNEL:  # an order without a quotation still counts as every step before it
        for step in FUNNEL[:FUNNEL.index(status) + 1]:
            lead["reached"].setdefault(step, _iso(at))
    if status in FINISHED:
        lead["waiting_since"] = lead["asked_at"] = lead["first_message"] = None


def received(lead: dict, text: str, at: datetime) -> None:
    """They wrote to us. Follow-ups stop now, before the AI has even read the message."""
    lead["log"].append({"at": _iso(at), "dir": "in", "text": text})
    lead.update(waiting_since=None, followups_sent=0, first_message=None, asked_at=lead["asked_at"] or _iso(at))
    if _STOP.search(text):
        lead["opted_out"] = True
        set_status(lead, "declined", at)
    elif lead["status"] in ("new", "cold"):
        set_status(lead, "talking", at)


def sent(lead: dict, text: str, at: datetime, kind: str = "reply", number: int = 0) -> None:
    """Our message went out. kind: reply | first | followup | holding."""
    lead["log"].append({"at": _iso(at), "dir": "out", "text": text, **({"kind": kind, "number": number} if kind == "followup" else {})})
    if kind == "followup":
        lead["followups_sent"] = number
        # kept for good: followups_sent starts again at 0 when they write back
        lead.setdefault("followup_history", []).append({"number": number, "at": _iso(at)})
        return
    if kind == "holding":  # "our team will get back to you" is not an answer
        lead["holding_on"] = at.date().isoformat()
        return
    if lead["asked_at"]:
        waited = (at - datetime.fromisoformat(lead["asked_at"])).total_seconds() / 60
        lead["responses"].append(round(max(waited, 0), 1))
    lead.update(asked_at=None, first_message=None, followups_sent=0,
                waiting_since=None if lead["status"] in FINISHED else at.date().isoformat())


# --- the file -------------------------------------------------------------------------

_SAVED = ("leads", "bookings", "seen_queries")


def save(path: Path, store) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(".tmp")
    with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump({k: getattr(store, k) for k in _SAVED}, f, ensure_ascii=False, indent=1)
    draft.replace(path)  # never leaves a half-written file


def load(path: Path, store) -> bool:
    """Puts the saved leads in the store. False if there is nothing saved."""
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text("utf-8"))
        values = {k: data[k] for k in _SAVED}
        for lead in values["leads"].values():
            lead.setdefault("telegram", None)  # saved before Telegram was added
    except (ValueError, KeyError, TypeError, AttributeError):
        broken = path.with_suffix(".broken.json")
        path.replace(broken)
        print(f"Could not read the saved leads. The file was kept as {broken}; starting with the demo leads.")
        return False
    for k, v in values.items():
        setattr(store, k, v)
    return True


# --- CSV (opens in Excel; Google Sheets: File > Import) --------------------------------------

def _cell(value) -> str:
    """Text from outside must not run as a formula in the spreadsheet."""
    text = "" if value is None else str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def _csv(header, rows) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows([_cell(v) for v in row] for row in rows)
    return out.getvalue().encode("utf-8-sig")  # the mark lets Excel show Hindi correctly


def leads_csv(store, score) -> bytes:
    keys = ["company_name", "products", "quantity", "city", "buyer_type", "required_by"]
    calls = {b["customer"]: b["at"] for b in store.bookings}
    return _csv(
        ["Lead", "Name", "Phone", "Email", "Sources", "Status", "Score", "Sales person", "Company", "Products", "Quantity",
         "City", "Buyer type", "Needed by", "Created", "Qualified", "Quoted", "Ordered", "Call booked", "Follow-ups sent", "Follow-up dates", "Opted out"],
        [[ref, d["details"].get("contact_name") or d["contact"], (d["phone"] or "").lstrip("+"), d["email"], ", ".join(d["sources"]),
          STATUSES[d["status"]], score(d), d["owner"], *(d["details"].get(k) for k in keys), d["created_at"],
          *(d["reached"].get(s) for s in ("qualified", "quoted", "ordered")), calls.get(ref), len(d.get("followup_history", [])),
          ", ".join(f"#{f['number']} {f['at'][:10]}" for f in d.get("followup_history", [])), "yes" if d["opted_out"] else "no"] for ref, d in store.leads.items()])


def conversations_csv(store) -> bytes:
    rows = [[ref, d["details"].get("contact_name") or d["contact"], m["at"],
             "Lead" if m["dir"] == "in" else f"Us (follow-up {m['number']})" if m.get("kind") == "followup" else "Us", m["text"]]
            for ref, d in store.leads.items() for m in d["log"]]
    return _csv(["Lead", "Name", "Time", "From", "Message"], rows)
