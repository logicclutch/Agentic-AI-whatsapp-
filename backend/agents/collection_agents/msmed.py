"""MSMED Act, 2006 - interest on late payment to a micro or small enterprise (S-090). Plain code.

What the Act says (Sections 15 and 16), as used here:
- The buyer must pay by the agreed date, and that date may be at most 45 days after the day
  the goods were accepted. Here we take the invoice date as the acceptance date.
- If not paid, interest runs from the day after that date ("appointed day"), at three times
  the bank rate notified by the RBI, compounded with monthly rests.

Here: full months are compounded; the days left over get simple interest at the same rate.
The notice is only a DRAFT for the owner: it never goes out without the owner's approval.
Check the rate, the dates and the text with your CA before using it for real.
"""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from backend.core.formatting import inr, nice_date
from backend.core.store import Store


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    days = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return date(y, m, min(d.day, days[m - 1]))


def act_due_date(store: Store, invoice: dict) -> date:
    """The Act's latest due date: the agreed credit days, but never more than 45 days."""
    days = min(store.credit_days(invoice["customer"]), store.msmed["max_days"])
    return invoice["date"] + timedelta(days=days)


def interest(store: Store, invoice: dict, on: date) -> dict:
    """Interest on the unpaid amount of one invoice, up to `on`."""
    rate = store.msmed["bank_rate"] * 3 / 100            # a year
    start = act_due_date(store, invoice) + timedelta(days=1)  # the appointed day
    principal = Decimal(invoice["amount"])
    if on < start:
        return {"from": start, "months": 0, "days": 0, "rate": rate, "interest": Decimal(0)}
    months = 0
    while _add_months(start, months + 1) <= on:
        months += 1
    days = (on - _add_months(start, months)).days
    grown = principal * (1 + rate / 12) ** months
    grown *= 1 + rate * days / 365
    amount = (grown - principal).quantize(Decimal("1"), ROUND_HALF_UP)
    return {"from": start, "months": months, "days": days, "rate": rate, "interest": amount}


def notice(store: Store, customer_id: str, invoices: list[dict], on: date) -> dict | None:
    """A draft formal notice, or None if no interest is due."""
    if not store.msmed["registered"]:
        return None
    rows = [(i, interest(store, i, on)) for i in invoices]
    rows = [(i, x) for i, x in rows if x["interest"] > 0]
    if not rows:
        return None
    c, b = store.customer(customer_id), store.business
    principal = sum((Decimal(i["amount"]) for i, _ in rows), Decimal(0))
    total_interest = sum((x["interest"] for _, x in rows), Decimal(0))
    lines = "\n".join(
        f"• {i['ref']} dated {nice_date(i['date'])}: {inr(i['amount'])} unpaid, interest from "
        f"{nice_date(x['from'])}: {inr(x['interest'])}" for i, x in rows)
    rate = (rows[0][1]["rate"] * 100).normalize()
    text = (f"*Notice under Section 16 of the MSMED Act, 2006*\n"
            f"To: {c['name']} (attn. {c['contact']})\n"
            f"From: {b['name']}, {b['city']} - Udyam registration {store.msmed['udyam']}\n\n"
            f"The following invoices are unpaid beyond the period allowed under Section 15 of the Act:\n{lines}\n\n"
            f"Principal: {inr(principal)}\n"
            f"Interest to {nice_date(on)} at {rate}% a year (three times the RBI bank rate), "
            f"compounded monthly: {inr(total_interest)}\n"
            f"Total payable: {inr(principal + total_interest)}\n\n"
            f"Please pay within 15 days. Interest continues until payment. If unpaid, we may refer "
            f"the matter to the Micro and Small Enterprises Facilitation Council under Section 18.\n"
            f"- {b['name']}")
    return {"customer": customer_id, "refs": [i["ref"] for i, _ in rows], "principal": principal,
            "interest": total_interest, "text": text}
