"""Collection agent - the daily reminder run. Plain code, no AI.

Once a day (the "Send today's reminders" job on the page) plan() looks at every
buyer and returns the reminders to send:

1. Days overdue per invoice = today - due date, where due date = invoice date + the buyer's
   credit days (their own, or the default).
2. The stage of each invoice comes from the ladder of the buyer's type (dealer, retailer,
   contractor...): courtesy -> gentle -> follow_up -> firm -> escalation.
3. One message per buyer lists all their invoices that need a reminder. It is sent only when
   an invoice reached a stage it has not had a reminder for yet, so nobody gets the same
   reminder twice.
4. Invoices with reminders paused (a promise, a "paid" claim being checked, a dispute) are left out.
5. Promises: once the promised date plus the grace days has passed, the receipts are checked.
   Money in -> the promise is kept. Not in -> a broken-promise message, and the invoices move
   one stage up the ladder.
6. Key accounts: anything above follow_up waits for the owner's approval, always.
7. Sales: the buyer's sales owner gets a heads-up SALES_NOTICE_DAYS before a firm or
   escalation reminder, and can put those reminders on hold for SALES_HOLD_DAYS.
8. Every reminder has a payment link for the amount in it.

Nothing is saved by plan(). Each reminder carries its "changes"; they are saved with
apply() only when the reminder really goes out (sent, or approved by the owner).
"""

from datetime import date, timedelta
from decimal import Decimal

from backend.core import payments
from backend.core.formatting import inr, nice_date
from backend.core.store import Store

STAGES = ["courtesy", "gentle", "follow_up", "firm", "escalation"]
STAGE_NAMES = {"courtesy": "Courtesy", "gentle": "Gentle", "follow_up": "Follow-up", "firm": "Firm",
               "escalation": "Escalation", "broken_promise": "Broken promise"}
KEY_ACCOUNT_LIMIT = "follow_up"  # key accounts never go past this stage without the owner's approval


def _rank(stage: str | None) -> int:
    return STAGES.index(stage) if stage in STAGES else -1


def stage_by_days(ladder: dict[str, int], days_overdue: int) -> str | None:
    """The highest stage whose start day has been reached, or None (too early for any reminder)."""
    reached = [s for s in STAGES if days_overdue >= ladder[s]]
    return reached[-1] if reached else None


def invoice_stage(store: Store, invoice: dict, on: date) -> str | None:
    """Stage by days, but never below the floor a broken promise set."""
    ladder = store.ladders[store.customer(invoice["customer"]).get("buyer_type", "dealer")]
    by_days = stage_by_days(ladder, store.days_overdue(invoice, on))
    floor = store.stage_floor.get(invoice["ref"])
    return max(by_days, floor, key=_rank) if (by_days or floor) else None


def _line(store: Store, i: dict, on: date) -> str:
    days = store.days_overdue(i, on)
    when = (f"{days} day{'s' if days != 1 else ''} overdue" if days > 0 else "due today" if days == 0
            else f"due in {-days} day{'s' if days != -1 else ''}")
    return f"• {i['ref']}: {inr(i['amount'])}, due {i['due'].strftime('%-d %b')} ({when})"


def _message(store: Store, customer_id: str, template: str, invoices: list[dict], on: date, **extra) -> str:
    c = store.customer(customer_id)
    total = sum((i["amount"] for i in invoices), Decimal(0))
    text = store.templates[template].format(
        contact=c["contact"], business=store.business["name"], total=inr(total),
        lines="\n".join(_line(store, i, on) for i in invoices), **extra)
    link = pay_link(store, customer_id, [i["ref"] for i in invoices], total)
    return f"{text}\nPay {inr(total)} in one tap: {link['url']}" if link else text


def pay_link(store: Store, customer_id: str, refs: list[str], amount: Decimal) -> dict | None:
    """The same unpaid link is used again for the same invoices and amount."""
    if not store.payment_provider:
        return None
    for link in store.payment_links.values():
        if (link["customer"], link["refs"], link["amount"], link["status"]) == (customer_id, refs, amount, "created"):
            return link
    return payments.create(store, customer_id, refs, amount)


# --- promises ------------------------------------------------------------------------

def promise_result(store: Store, promise: dict, on: date) -> tuple[str, dict | None]:
    """("kept" | "broken" | "open", the part that was missed)."""
    grace = timedelta(days=store.promise_grace_days)
    made = date.fromisoformat(promise["made_on"])
    received = [r for r in store.receipts if r["customer"] == promise["customer"] and r["on"] >= made]
    parts = sorted(promise["parts"], key=lambda p: p["date"])
    if sum((r["amount"] for r in received), Decimal(0)) >= sum(Decimal(p["amount"]) for p in parts):
        return "kept", None
    needed = Decimal(0)
    for part in parts:
        needed += Decimal(part["amount"])
        last_day = date.fromisoformat(part["date"]) + grace
        if on <= last_day:
            return "open", None  # still waiting for this part
        got = sum((r["amount"] for r in received if r["on"] <= last_day), Decimal(0))
        if got < needed:
            return "broken", part
    return "kept", None


def check_promises(store: Store, on: date) -> list[dict]:
    """Marks kept promises (nothing to send) and returns the broken ones, still marked open."""
    broken = []
    for n, p in enumerate(store.promises):
        if p.get("status") != "open":
            continue
        result, part = promise_result(store, p, on)
        if result == "kept":
            store.apply(p["customer"], {"kind": "promise_status", "index": n, "status": "kept"})
        elif result == "broken":
            broken.append({"index": n, "promise": p, "part": part})
    return broken


# --- the daily plan ---------------------------------------------------------------------

FIRM = "firm"  # from this stage on, the sales owner is told first and can ask for a hold


def _told(store: Store, ref: str, stage: str, by: date | None = None) -> bool:
    """Was the sales owner told about this invoice reaching `stage` (or later), on or before `by`?"""
    return any(_rank(n["stages"].get(ref)) >= _rank(stage) and (by is None or date.fromisoformat(n["on"]) <= by)
               for n in store.sales_notices)


def _headsup(store: Store, cid: str, invoices: list[dict], on: date, opening: bool = False) -> dict | None:
    """A note to the sales owner for invoices that will reach firm or escalation soon."""
    owner = store.customer(cid).get("sales_owner")
    if not owner:
        return None
    soon = on + timedelta(days=store.sales_notice_days)
    found = {}
    for i in invoices:
        target = invoice_stage(store, i, soon)
        sent = store.reminders_sent.get(i["ref"], {}).get("stage")
        if opening:  # what goes out in the opening run needs no heads-up
            sent = max(sent, invoice_stage(store, i, on), key=_rank)
        if _rank(target) >= _rank(FIRM) and _rank(target) > _rank(sent) and not _told(store, i["ref"], target):
            found[i["ref"]] = (i, target)
    if not found:
        return None
    lines = []
    for ref, (i, stage) in found.items():
        ladder = store.ladders[store.customer(cid).get("buyer_type", "dealer")]
        starts = max(i["due"] + timedelta(days=ladder[stage]), soon)
        lines.append(f"• {ref}: {inr(i['amount'])}, {STAGE_NAMES[stage].lower()} reminder from {nice_date(starts)}")
    c = store.customer(cid)
    text = (f"*Heads-up* for your account {c['name']} ({c['contact']}):\n" + "\n".join(lines) +
            f"\nTo hold firm reminders for {store.sales_hold_days} days, press Hold on the Collection desk.")
    return {"customer": cid, "to": owner, "text": text,
            "changes": [{"kind": "sales_notice", "to": owner, "stages": {r: s for r, (_, s) in found.items()}}]}


def plan(store: Store, on: date, skip: set[str] = frozenset(), opening: bool = False) -> dict:
    """What to send today.

    Returns {"blocked": reason or None, "reminders": [...], "headsups": [...], "waiting": [(customer, why)]}.
    A reminder is {"customer", "stage", "text", "refs", "hold", "why", "changes"}.
    hold=True: it must wait for the owner even when Shadow mode is off (key account).
    A heads-up is {"customer", "to" (a sales person), "text", "changes"}: an internal note, sent at once.
    skip: buyers who already have a reminder waiting for approval.
    opening: the run before the demo starts - no heads-up is needed for what went out then.
    """
    if not store.ladder_approval:
        return {"blocked": "The reminder ladder was changed and the owner has not approved it yet.",
                "reminders": [], "headsups": [], "waiting": []}
    broken = {b["promise"]["customer"]: b for b in check_promises(store, on)}
    out, headsups, waiting = [], [], []
    told_by = on - timedelta(days=store.sales_notice_days)
    for cid, c in store.customers.items():
        if cid in skip:
            continue
        due_now = [i for i in store.open_invoices(cid) if not store.reminders_paused(i["ref"], on)]
        staged = [(i, invoice_stage(store, i, on)) for i in due_now]
        staged = [(i, s) for i, s in staged if s]
        h = _headsup(store, cid, due_now, on, opening)
        if h:
            headsups.append(h)
        held = store.on_hold(cid, on)
        b = broken.get(cid)
        if b:
            if held:
                waiting.append((cid, f"broken promise, but sales put firm reminders on hold until {store.sales_holds[cid]['until']}"))
                continue
            out.append(_broken_reminder(store, cid, b, on))
            continue
        new = [(i, s) for i, s in staged if _rank(s) > _rank(store.reminders_sent.get(i["ref"], {}).get("stage"))]
        if not new:
            continue
        firm_new = [(i, s) for i, s in new if _rank(s) >= _rank(FIRM)]
        if firm_new and not opening:
            if held:
                waiting.append((cid, f"on hold by {store.sales_holds[cid]['by']} until {store.sales_holds[cid]['until']}"))
                continue
            if c.get("sales_owner") and not all(_told(store, i["ref"], s, told_by) for i, s in firm_new):
                waiting.append((cid, f"{c['sales_owner']} gets {store.sales_notice_days} day(s) notice before a firm reminder"))
                continue
        stage = max((s for _, s in staged), key=_rank)
        invoices = [i for i, _ in staged]
        changes = [{"kind": "reminder_sent", "stages": {i["ref"]: s for i, s in staged}}]
        out.append(_finish(store, cid, stage, _message(store, cid, stage, invoices, on), invoices, changes,
                           f"{', '.join(i['ref'] for i, _ in new)} reached the {STAGE_NAMES[stage].lower()} stage"))
    return {"blocked": None, "reminders": out, "headsups": headsups, "waiting": waiting}


def _broken_reminder(store: Store, cid: str, b: dict, on: date) -> dict:
    """The money did not come: say so, and move the promised invoices one stage up."""
    p, part = b["promise"], b["part"]
    open_refs = {i["ref"]: i for i in store.open_invoices(cid)}
    invoices = [open_refs[r] for r in p["refs"] if r in open_refs] or list(open_refs.values())
    raised = {}
    for i in invoices:
        now = invoice_stage(store, i, on)
        raised[i["ref"]] = STAGES[min(max(_rank(now), _rank("gentle")) + 1, len(STAGES) - 1)]
    stage = max(raised.values(), key=_rank)
    promised = f"{inr(Decimal(part['amount']))} by {nice_date(date.fromisoformat(part['date']))}"
    changes = [{"kind": "promise_status", "index": b["index"], "status": "broken"},
               {"kind": "stage_floor", "stages": raised},
               {"kind": "reminder_sent", "stages": raised}]
    text = _message(store, cid, "broken_promise", invoices, on, promise=promised)
    return _finish(store, cid, stage, text, invoices, changes,
                   f"promise of {promised} not kept: moved up to {STAGE_NAMES[stage].lower()}", kind="broken_promise")


def _finish(store, cid, stage, text, invoices, changes, why, kind=None) -> dict:
    key = bool(store.customer(cid).get("key_account"))
    hold = key and _rank(stage) > _rank(KEY_ACCOUNT_LIMIT)
    if hold:
        why += " - key account: waits for the owner's approval"
    return {"customer": cid, "stage": stage, "kind": kind or stage, "text": text,
            "refs": [i["ref"] for i in invoices], "hold": hold, "why": why, "changes": changes}


def apply(store: Store, reminder: dict, text: str | None = None) -> None:
    """The reminder went out: save its changes and the message."""
    for change in reminder["changes"]:
        store.apply(reminder["customer"], change)
    if "stage" in reminder or reminder.get("kind") == "notice":  # a message to the buyer (not a heads-up to sales)
        store.send(reminder["customer"], text or reminder["text"])


def promised_due(store: Store, on: date) -> list[tuple[str, Decimal, list[str]]]:
    """For the demo: money still missing for promise parts dated up to `on`. [(customer, amount, refs)]"""
    out = []
    for p in store.promises:
        if p.get("status") != "open":
            continue
        made = date.fromisoformat(p["made_on"])
        due = sum((Decimal(x["amount"]) for x in p["parts"] if date.fromisoformat(x["date"]) <= on), Decimal(0))
        got = sum((r["amount"] for r in store.receipts if r["customer"] == p["customer"] and r["on"] >= made), Decimal(0))
        if due > got:
            out.append((p["customer"], due - got, p["refs"]))
    return out
