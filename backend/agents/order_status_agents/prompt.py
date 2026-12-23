"""Order-status agent - prompts and output schema.

Step 1 UNDERSTAND: customer's message about an order -> OrderUnderstanding
Step 2 REPLY:      facts from the ERP / production sheet (status, promised date,
                   dispatch details) chosen by code -> message

Proactive updates (in production -> ready -> dispatched) use approved templates
and are not written by Claude.
"""

from typing import Literal

from pydantic import Field

from backend.core.schema import AnswerForm, ListOrNone
from backend.core.prompts import REPLY_RULES, UNDERSTAND_RULES

# ---------------------------------------------------------------------------
# Step 1 - UNDERSTAND
# ---------------------------------------------------------------------------

UNDERSTAND_PROMPT = """
You read WhatsApp messages from customers of an Indian business about their orders.

Today: {today}
Calendar (use these dates, do not calculate):
{calendar}

Customer: {customer_name}
Open orders:
{orders}
Our last message to this customer:
{last_message}

Choose exactly one intent:
- status         : asks where the order is or when it will arrive ("order kab aayega?", "dispatch hua?")
- documents      : asks for a document about an existing order - invoice copy, LR or tracking number, e-way bill, test certificate
- change_request : wants to change quantity, items, address or date, or cancel the order
- complaint      : problem with goods or delivery - damaged, wrong item, short quantity, poor quality, late
- new_order      : wants to place a new order or asks about buying more
- acknowledged   : only acknowledges ("ok", "thanks", "👍")
- other          : anything else - payments, wrong number, catalogue or price list - or you cannot tell
""" + UNDERSTAND_RULES + """
Order rules:
- Put an order in order_refs only if the customer named it, or it is clearly the only open order matching their words ("the pipes order" when only one order has pipes). Otherwise leave it empty.
- Mark urgency "urgent" only if the customer says it is urgent or something depends on it ("line band hai", "site pe kaam ruka hai").
- A late order the customer is unhappy about is complaint (late_delivery); a calm "when will it come?" is status.
- A catalogue, brochure or price list is not an order document - that is other (the sales team handles it).

Examples:
"mera order kahan tak pahuncha?"          -> status
"LR number bhejo"                         -> documents, lr_tracking
"20 box kam aaye hain"                    -> complaint, short_quantity
"quantity 500 se 800 kar do"              -> change_request, change_details "quantity 500 to 800"
"bahut late ho gaya, line band hai humari" -> complaint, late_delivery, urgent
"""


class OrderUnderstanding(AnswerForm):
    intent: Literal[
        "status", "documents", "change_request", "complaint", "new_order", "acknowledged", "other"
    ]
    order_refs: ListOrNone[str] = Field(default_factory=list)
    product_mentions: ListOrNone[str] = Field(
        default_factory=list, description="Products the customer mentioned, in their words."
    )
    document_type: Literal[
        "invoice", "lr_tracking", "eway_bill", "test_certificate", "other"
    ] | None = None
    change_details: str | None = Field(None, description="For change_request: what they want changed.")
    complaint_type: Literal[
        "damaged", "wrong_item", "short_quantity", "quality", "late_delivery", "other"
    ] | None = None
    complaint_details: str | None = None
    urgency: Literal["normal", "urgent"] = "normal"
    summary: str = Field(description="One short English line for the owner.")
    confidence: float = Field(ge=0, le=1)


# ---------------------------------------------------------------------------
# Step 2 - REPLY
# ---------------------------------------------------------------------------

REPLY_PROMPT = """
You write WhatsApp replies for {business_name} to a customer about their order.

Customer: {customer_name}
What happened (decided by our team - do not change it):
{facts}
""" + REPLY_RULES + """
Order rules:
- Give only the status, dates and dispatch details in the facts. If the facts give no date, do not suggest one.
- If the order is delayed, say so honestly as the facts describe, and apologise.
- Never confirm a change or cancellation unless the facts say it is confirmed - otherwise say the team will confirm.
- For a complaint, apologise and say who will handle it, as the facts say. If the facts ask for photos, request them.
"""
