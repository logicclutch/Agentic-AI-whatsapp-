"""Formatting helpers used when we put our data into prompts and messages."""

from datetime import date
from decimal import Decimal


def inr(amount: Decimal | int | str) -> str:
    """Indian rupee format: 150000 -> '₹1,50,000', 1234.5 -> '₹1,234.50'."""
    q = Decimal(str(amount)).quantize(Decimal("0.01"))
    sign = "-" if q < 0 else ""
    whole, paise = f"{abs(q):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}₹{whole}" + ("" if paise == "00" else f".{paise}")


def nice_date(d: date) -> str:
    """'Fri 11 Dec 2026' - includes the weekday so Claude can resolve 'Friday'."""
    return d.strftime("%a %-d %b %Y")
