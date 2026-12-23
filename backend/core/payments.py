"""Payment links (S-089): one link per reminder, so the buyer can pay in one tap.

Only the "demo" provider exists: server.py shows the link at /pay/<id> with a "Pay (demo)"
button. No real money moves and no card or bank details are asked for.

To use a real provider (Razorpay, Cashfree, PayU...), add a create function for it here
that calls the provider's "payment link" API and returns the same dict, and have the
provider's webhook call paid() when the money arrives.
"""

import secrets
from datetime import date
from decimal import Decimal

BASE_URL = "http://localhost:8081"  # server.py sets this to its own address


def create(store, customer_id: str, refs: list[str], amount: Decimal) -> dict:
    if store.payment_provider != "demo":
        raise NotImplementedError(f"payment provider {store.payment_provider!r} is not set up")
    link_id = "plink_" + secrets.token_hex(5)
    link = {"id": link_id, "customer": customer_id, "refs": list(refs), "amount": Decimal(amount),
            "status": "created", "created_on": store.today.isoformat(), "url": f"{BASE_URL}/pay/{link_id}"}
    store.payment_links[link_id] = link
    return link


def paid(store, link_id: str, on: date | None = None) -> dict:
    """The provider says the money came in: record it like a Tally receipt."""
    link = store.payment_links.get(link_id)
    if link is None:
        raise KeyError(link_id)
    if link["status"] == "paid":
        return link
    if link["status"] != "created":
        raise ValueError(f"this link is {link['status']}")
    open_now = sum((i["amount"] for i in store.open_invoices(link["customer"]) if i["ref"] in link["refs"]), Decimal(0))
    amount = min(link["amount"], open_now)
    if amount <= 0:
        link["status"] = "not needed"
        raise ValueError("these invoices are already paid")
    store.record_receipt(link["customer"], amount, on or store.today, link["refs"])
    link.update(status="paid", paid_on=(on or store.today).isoformat(), paid_amount=amount)
    return link
