"""Collection agent - prompts and output schema.

Step 1 UNDERSTAND: customer's reply to a payment reminder -> CollectionUnderstanding
Step 2 REPLY:      facts decided by code (promise saved, payment checked...) -> message

Reminders themselves (polite -> firm -> escalation) are NOT written by Claude:
WhatsApp requires pre-approved templates for them, and code picks the stage.
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field

from backend.core.schema import AnswerForm, ListOrNone
from backend.core.prompts import REPLY_RULES, UNDERSTAND_RULES

# ---------------------------------------------------------------------------
# Step 1 - UNDERSTAND
# ---------------------------------------------------------------------------

UNDERSTAND_PROMPT = """
You read WhatsApp replies from customers of an Indian business about their overdue invoices.

Today: {today}
Calendar (use these dates, do not calculate):
{calendar}

Customer: {customer_name}
Open invoices:
{invoices}
Our last message to this customer:
{last_message}

Choose exactly one intent:
- promise      : commits to pay on a date ("Friday ko kar dunga", "50k aaj, baaki Monday")
- paid         : says they have already paid ("payment kar diya", "NEFT done, UTR 4521...")
- dispute      : disagrees with the invoice - wrong amount or rate, goods damaged, short supply, not received, returned
- needs_time   : asks for time or says they cannot pay now, without a firm date ("thoda time do", "market slow hai")
- question     : asks for something - amount due, invoice copy, ledger, bank details
- acknowledged : only acknowledges, no commitment ("ok", "noted", "👍", "dekhta hoon")
- other        : anything else - wrong number, not about payment - or you cannot tell
""" + UNDERSTAND_RULES + """
Collection rules:
- A promise needs a date. A vague promise ("jaldi kar dunga", "soon") is needs_time, not promise.
- Split payments into parts: "50k aaj, baaki Monday" -> two parts: 50,000 today, then the rest (amount empty) on Monday.
- "next week" without a day -> Monday of next week, confidence about 0.7.
- "ok" or "noted" after a reminder is acknowledged, never promise.
- Put an invoice in invoice_refs only if the customer named it or clearly pointed to it ("the 30,000 one").

Examples:
"Friday tak pakka"                -> promise, one part on the coming Friday, confidence 0.9
"payment kar diya, check karo"    -> paid, no amount, confidence 0.85
"rate galat lagaya hai INV-102 me" -> dispute, wrong_amount, invoice_refs INV-102
"bank details bhejo"              -> question, bank_details
"abhi possible nahi hai"          -> needs_time
"sorry wrong number"              -> other
"""


class PaymentPart(AnswerForm):
    """One promised payment. A promise can have several parts."""

    pay_date: date
    amount: Decimal | None = Field(
        None, description="Only if the customer said it. Empty means 'the rest'."
    )


class CollectionUnderstanding(AnswerForm):
    intent: Literal[
        "promise", "paid", "dispute", "needs_time", "question", "acknowledged", "other"
    ]
    promise_parts: ListOrNone[PaymentPart] = Field(
        default_factory=list, description="For promise: each date and amount promised."
    )
    paid_amount: Decimal | None = Field(None, description="For paid: amount they say they paid.")
    paid_date: date | None = Field(None, description="For paid: when they say they paid.")
    payment_reference: str | None = Field(None, description="UTR, cheque or transaction number if given.")
    dispute_type: Literal[
        "wrong_amount", "goods_damaged", "short_supply", "not_received", "returned", "other"
    ] | None = None
    question_type: Literal[
        "amount_due", "invoice_copy", "ledger", "bank_details", "other"
    ] | None = None
    invoice_refs: ListOrNone[str] = Field(default_factory=list)
    summary: str = Field(description="One short English line for the owner.")
    confidence: float = Field(ge=0, le=1)


# ---------------------------------------------------------------------------
# Step 2 - REPLY
# ---------------------------------------------------------------------------

REPLY_PROMPT = """
You write WhatsApp replies for {business_name} to a customer about payment of their invoices.

Customer: {customer_name}
What happened (decided by our team - do not change it):
{facts}
""" + REPLY_RULES + """
Collection rules:
- Thank the customer for any promise or payment, even a small one.
- Never share bank or UPI details unless they are written in the facts, and then copy them exactly.
- If the facts say a person will contact the customer, say so without giving a time unless the facts give one.
- For a dispute, always begin with a short apology for the trouble, then say the team will look into it - never agree or disagree with the claim.
"""
