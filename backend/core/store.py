"""A fake in-memory database for building and testing the agents.

It starts with the fake business data (backend/fake_data.py) and records what
the agents do: promises, payment claims, disputes, paused reminders, tasks for
the team, messages sent, hand-offs and an audit log of every step.

Everything is lost when the program stops. Later this is replaced by
PostgreSQL with the same methods, so the agents don't change.
"""

import copy
import string
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from backend import fake_data as fd
from backend.core import billing as B
from backend.core.leads import new_lead, set_status


class Store:
    def __init__(self, today: date = fd.TODAY, billing: dict | None = None):
        """billing: customers, invoices and payments imported from Excel (backend/core/billing.py). None = the demo data."""
        self.today = today
        self.business = dict(fd.BUSINESS)
        self.source = f"Excel: {billing['file']}" if billing else "demo data"
        self.customers = B.customers_of(billing) if billing else copy.deepcopy(fd.CUSTOMERS)
        self.invoices = B.invoices_of(billing) if billing else copy.deepcopy(fd.INVOICES)
        self.orders = [o for o in copy.deepcopy(fd.ORDERS) if o["customer"] in self.customers]
        self.clock = lambda: datetime.combine(self.today, time(10))  # agents.py puts the page's clock here
        self.leads = {ref: self._demo_lead(lead) for ref, lead in fd.LEADS.items()}
        self.bookings: list[dict] = []           # calls with a sales person: {"customer", "with", "at"}
        self.seen_queries: list[str] = []        # IndiaMART enquiry ids we already have
        self.catalogue = list(fd.CATALOGUE)

        # Collection settings: credit terms, reminder ladder, grace after a promised date
        self.default_credit_days = fd.DEFAULT_CREDIT_DAYS
        self.ladders = copy.deepcopy(fd.LADDERS)
        self.templates = dict(fd.REMINDER_TEMPLATES)
        self.ladder_approval: dict | None = dict(fd.LADDER_APPROVAL) if fd.LADDER_APPROVAL else None
        self.promise_grace_days = fd.PROMISE_GRACE_DAYS
        self.sales_notice_days = fd.SALES_NOTICE_DAYS
        self.sales_hold_days = fd.SALES_HOLD_DAYS
        self.accountant = fd.ACCOUNTANT
        self.payment_provider = fd.PAYMENT_PROVIDER
        self.msmed = {"registered": fd.MSME_REGISTERED, "udyam": fd.UDYAM_NUMBER,
                      "bank_rate": Decimal(fd.RBI_BANK_RATE), "max_days": fd.MSMED_MAX_DAYS}
        self._set_due_dates()

        self.promises: list[dict] = []
        self.payment_claims: list[dict] = []
        self.disputes: list[dict] = []
        self.complaints: list[dict] = []         # about orders
        self.order_changes: list[dict] = []      # change or cancel requests, not confirmed yet
        self.callbacks: list[dict] = []          # leads who want a call or visit
        self.paused: dict[str, str | None] = {}  # invoice ref -> paused until (ISO date), None = until resolved
        self.tasks: list[dict] = []              # work for a person, e.g. "check this payment"
        self.outbox: list[dict] = []             # WhatsApp messages "sent"
        self.handoffs: list[dict] = []           # conversations a person must take over
        self.audit: list[dict] = []
        self.receipts: list[dict] = []           # money received (from Tally)
        self.reminders_sent: dict[str, dict] = {}  # invoice ref -> {"stage", "on"}: the last reminder stage sent
        self.stage_floor: dict[str, str] = {}    # invoice ref -> lowest stage from now on (raised by a broken promise)
        self.sales_notices: list[dict] = []      # heads-ups to sales before firm reminders
        self.sales_holds: dict[str, dict] = {}   # customer -> {"until", "by"}: no firm reminders until then
        self.payment_links: dict[str, dict] = {} # link id -> {"customer", "refs", "amount", "status", "url"...}
        self.notices: list[dict] = []            # formal MSMED interest notices sent
        self.baseline: dict | None = None        # collections numbers on the go-live day
        self._last_outgoing: dict[str, str] = {}
        if billing:
            for r in B.receipts_of(billing):
                if billing.get("receipts_applied"):
                    self.record_receipt(r["customer"], r["amount"], r["on"], r["refs"])
                else:  # the invoices' balance already counts it: keep it only as history
                    self.receipts.append({"customer": r["customer"], "amount": r["amount"], "on": r["on"]})
            self.baseline = billing.get("baseline")

    def _demo_lead(self, lead: dict) -> dict:
        at = self.clock()
        record = new_lead(lead["contact"], lead["source"], phone=lead["phone"], details=lead["details"],
                          last_message=lead["last_message"], at=at)
        record["waiting_since"] = at.date().isoformat()  # they already have our last message
        record["log"].append({"at": at.isoformat(timespec="seconds"), "dir": "out", "text": lead["last_message"]})
        return record

    # --- reading -------------------------------------------------------------

    def customer(self, customer_id: str) -> dict:
        return self.customers[customer_id]

    def open_invoices(self, customer_id: str | None = None) -> list[dict]:
        """Unpaid invoices. "amount" is what is still due (after any part payment)."""
        return [{**i, "amount": i["amount"] - i.get("paid", Decimal(0))} for i in self.invoices
                if customer_id in (None, i["customer"]) and i["amount"] > i.get("paid", Decimal(0))]

    def credit_days(self, customer_id: str) -> int:
        return self.customers[customer_id].get("credit_days") or self.default_credit_days

    def days_overdue(self, invoice: dict, on: date | None = None) -> int:
        """Minus means not due yet."""
        return ((on or self.today) - invoice["due"]).days

    def open_orders(self, customer_id: str) -> list[dict]:
        return [o for o in self.orders if o["customer"] == customer_id]

    def lead(self, lead_id: str) -> dict:
        """A potential buyer. An existing customer who enquires becomes a lead too."""
        if lead_id not in self.leads:
            c = self.customers[lead_id]
            self.leads[lead_id] = new_lead(
                c["contact"], "Existing customer", phone=c["phone"], at=self.clock(),
                details={"contact_name": c["contact"], "company_name": c["name"]})
        return self.leads[lead_id]

    def last_sent(self, person_id: str) -> str | None:
        """The last message sent in this run, or None."""
        return self._last_outgoing.get(person_id)

    def last_outgoing(self, customer_id: str) -> str:
        """The last message we sent this customer (the payment reminder at the start)."""
        if customer_id in self._last_outgoing:
            return self._last_outgoing[customer_id]
        if self.source == "demo data" and customer_id in fd.CUSTOMERS:
            return fd.reminder_text(customer_id)
        c, invoices = self.customers[customer_id], self.open_invoices(customer_id)
        total = sum((i["amount"] for i in invoices), Decimal(0))
        refs = ", ".join(i["ref"] for i in invoices) or "none"
        return (f"Dear {c['contact']} ji, invoices {refs} totalling Rs. {total:,.0f} are due. "
                f"Kindly arrange the payment. - {self.business['name']}")

    def reminders_paused(self, ref: str, on: date) -> bool:
        if ref not in self.paused:
            return False
        until = self.paused[ref]
        return until is None or on <= date.fromisoformat(until)

    # --- collection settings --------------------------------------------------

    def _set_due_dates(self) -> None:
        for i in self.invoices:  # a due date from the billing software wins over the credit days
            i["due"] = i.get("due_on") or i["date"] + timedelta(days=self.credit_days(i["customer"]))

    def set_credit_days(self, customer_id: str, days: int | None) -> None:
        """A buyer's own credit terms; None goes back to the default."""
        if days is not None and not 0 <= days <= 365:
            raise ValueError("credit days must be between 0 and 365")
        self.customers[customer_id]["credit_days"] = days
        self._set_due_dates()
        self.log(customer_id, "credit days changed", days)

    def set_ladder(self, buyer_type: str, days: dict[str, int]) -> None:
        """Change one ladder. The owner must approve the ladder again before reminders go out."""
        stages = list(fd.LADDERS["dealer"])
        if list(days) != stages:
            raise ValueError(f"give the stages in this order: {', '.join(stages)}")
        values = list(days.values())
        if any(b <= a for a, b in zip(values, values[1:])):
            raise ValueError("each stage must start later than the one before")
        self.ladders[buyer_type] = dict(days)
        self.ladder_approval = None
        self.log("-", "ladder changed", {buyer_type: days})

    def set_template(self, stage: str, text: str) -> None:
        """Change one reminder text. The owner must approve again before reminders go out."""
        if stage not in self.templates:
            raise ValueError(f"unknown stage: {stage}")
        allowed = {"contact", "business", "lines", "total"} | ({"promise"} if stage == "broken_promise" else set())
        used = {f for _, f, _, _ in string.Formatter().parse(text) if f is not None}
        if used - allowed or "lines" not in used:
            raise ValueError(f"use only {{{'}, {'.join(sorted(allowed))}}} and include {{lines}}")
        self.templates[stage] = text
        self.ladder_approval = None
        self.log("-", "reminder text changed", stage)

    def approve_ladder(self, by: str, on: date | None = None) -> None:
        self.ladder_approval = {"by": by, "on": on or self.today}
        self.log("-", "ladder approved", by)

    def record_receipt(self, customer_id: str, amount: Decimal, on: date | None = None,
                       refs: list[str] | None = None) -> None:
        """Money received (from Tally). Paid off oldest invoice first, the named ones first."""
        on = on or self.today
        self.receipts.append({"customer": customer_id, "amount": Decimal(amount), "on": on})
        left = Decimal(amount)
        mine = sorted((i for i in self.invoices if i["customer"] == customer_id),
                      key=lambda i: (i["ref"] not in (refs or []), i["due"]))
        for i in mine:
            take = min(left, i["amount"] - i.get("paid", Decimal(0)))
            if take > 0:
                i["paid"] = i.get("paid", Decimal(0)) + take
                left -= take
        self.log(customer_id, "receipt", {"amount": str(amount), "on": on.isoformat()})

    def resolve_case(self, case_id: str, by: str, note: str = "") -> dict:
        """The accountant marks a dispute solved. Chasing restarts for its invoices."""
        case = next((d for d in self.disputes if d["id"] == case_id), None)
        if case is None:
            raise ValueError(f"no case {case_id}")
        if case["status"] != "open":
            raise ValueError(f"{case_id} is already resolved")
        case.update(status="resolved", resolved_by=by, resolved_on=self.today.isoformat(), note=note)
        still = {r for d in self.disputes if d["status"] == "open" for r in d["refs"]}
        for ref in case["refs"]:
            if ref not in still and ref in self.paused and self.paused[ref] is None:
                del self.paused[ref]
        self.log(case["customer"], "case resolved", {"case": case_id, "by": by})
        return case

    def hold_firm_reminders(self, customer_id: str, by: str) -> str:
        """Sales asked to hold firm reminders for a buyer. Returns the last day of the hold."""
        until = (self.today + timedelta(days=self.sales_hold_days)).isoformat()
        self.sales_holds[customer_id] = {"until": until, "by": by}
        self.log(customer_id, "firm reminders on hold", {"until": until, "by": by})
        return until

    def on_hold(self, customer_id: str, on: date) -> bool:
        h = self.sales_holds.get(customer_id)
        return bool(h) and on <= date.fromisoformat(h["until"])

    # --- writing -------------------------------------------------------------

    def log(self, customer_id: str, event: str, detail=None) -> None:
        self.audit.append({"at": datetime.now().isoformat(timespec="seconds"),
                           "customer": customer_id, "event": event, "detail": detail})

    def apply(self, customer_id: str, change: dict) -> None:
        """Save one change decided by an agent (after the owner approved the reply)."""
        kind = change["kind"]
        record = {"customer": customer_id, **change}
        if kind == "promise":
            self.promises.append({**record, "made_on": self.today.isoformat(), "status": "open"})
        elif kind == "payment_claim":
            self.payment_claims.append(record)
        elif kind == "dispute":
            # a dispute is a case, assigned to the accountant; chasing restarts only when it is resolved
            self.disputes.append({**record, "id": f"CASE-{len(self.disputes) + 1}", "assigned_to": self.accountant,
                                  "status": "open", "opened_on": self.today.isoformat()})
        elif kind == "task":
            self.tasks.append(record)
        elif kind == "complaint":
            self.complaints.append(record)
        elif kind == "order_change":
            self.order_changes.append(record)
        elif kind == "callback":
            self.callbacks.append(record)
        elif kind == "lead_details":
            lead = self.lead(customer_id)
            lead["details"].update(change["details"])
            lead["signals"] = sorted({*lead["signals"], *change.get("signals", [])})
            lead["owner"] = lead["owner"] or change.get("owner")
            if lead["status"] in ("new", "declined", "cold"):  # they are asking again
                set_status(lead, "talking", self.clock())
        elif kind == "lead_status":
            set_status(self.lead(customer_id), change["status"], self.clock())
        elif kind == "lead_closed":
            set_status(self.lead(customer_id), "declined", self.clock())
        elif kind == "document_sent":
            lead = self.lead(customer_id)
            lead["documents"] += [d for d in change["ids"] if d not in lead["documents"]]
        elif kind == "call_booked":
            # one call per lead: a new time replaces the old one
            self.bookings = [b for b in self.bookings if b["customer"] != customer_id]
            self.bookings.append({"customer": customer_id, "with": change["with"], "at": change["at"]})
        elif kind == "promise_status":
            self.promises[change["index"]]["status"] = change["status"]
        elif kind == "reminder_sent":
            for ref, stage in change["stages"].items():
                self.reminders_sent[ref] = {"stage": stage, "on": self.today.isoformat()}
        elif kind == "stage_floor":
            self.stage_floor.update(change["stages"])
        elif kind == "sales_notice":
            self.sales_notices.append({**record, "on": self.today.isoformat()})
        elif kind == "notice":
            self.notices.append({**record, "on": self.today.isoformat()})
        elif kind == "pause":
            # A pause only ever gets longer: a "paid" claim (3 days) must not
            # shorten a dispute pause (until resolved).
            for ref in change["refs"]:
                current, new = self.paused.get(ref, ""), change["until"]
                if ref not in self.paused or (current is not None and (new is None or new > current)):
                    self.paused[ref] = new
        else:
            raise ValueError(f"unknown change: {kind}")
        self.log(customer_id, f"saved {kind}", change)

    def send(self, customer_id: str, text: str) -> None:
        """Pretend to send a WhatsApp message. The real version calls the WhatsApp API."""
        self.outbox.append({"customer": customer_id, "text": text})
        self._last_outgoing[customer_id] = text
        self.log(customer_id, "sent", text)

    def handoff(self, customer_id: str, message: str, reason: str, draft: str | None) -> None:
        self.handoffs.append({"id": f"H-{len(self.handoffs) + 1}", "customer": customer_id, "message": message,
                              "reason": reason, "draft": draft, "status": "open", "on": self.today.isoformat()})
        self.log(customer_id, "handed to a person", reason)

    def answer_handoff(self, handoff_id: str, by: str, text: str | None) -> dict:
        """A person answered (text) or closed it without a message (None). The answer counts as our last message."""
        h = next((x for x in self.handoffs if x["id"] == handoff_id), None)
        if h is None:
            raise ValueError(f"no conversation {handoff_id}")
        if h["status"] != "open":
            raise ValueError(f"this was already {h['status']} by {h.get('by')}")
        h.update(status="answered" if text else "closed", by=by, answer=text, done_on=self.today.isoformat())
        if text:
            self.send(h["customer"], text)
        self.log(h["customer"], "hand-off " + h["status"], {"by": by, "text": text})
        return h
