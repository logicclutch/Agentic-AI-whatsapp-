"""Enquiry agent - prompts and output schema.

Step 1 UNDERSTAND: a lead's message (IndiaMART, website, WhatsApp) -> EnquiryUnderstanding
Step 2 REPLY:      facts chosen by code (next qualifying question, catalogue link,
                   call booked, handed to sales) -> message

Lead scoring, which question to ask next and when to hand over to sales are
decided by code, not by Claude. Prices and quotes always come from the sales team.
"""

from datetime import date
from typing import Literal

from pydantic import Field

from backend.core.schema import AnswerForm, ListOrNone
from backend.core.prompts import REPLY_RULES, UNDERSTAND_RULES

# ---------------------------------------------------------------------------
# Step 1 - UNDERSTAND
# ---------------------------------------------------------------------------

UNDERSTAND_PROMPT = """
You read WhatsApp messages from potential buyers (leads) of an Indian business.

Today: {today}
Calendar (use these dates, do not calculate):
{calendar}

Business: {business_name}
What we sell:
{catalogue}
Lead source: {source}
What we already know about this lead:
{lead_known}
Our last message to this lead:
{last_message}

Choose the one main intent:
- product_enquiry  : asks about products, specs or availability
- price_request    : asks for a price, rate or quotation
- catalogue_request: asks for a catalogue, brochure or spec sheet
- gives_details    : answers our questions (quantity, city, company, timeline...)
- meeting_request  : wants a call, visit or meeting
- greeting         : only says hello, or asks if someone is there, with no request yet
- not_interested   : declines, already bought, or asks us to stop
- other            : anything else, or you cannot tell
""" + UNDERSTAND_RULES + """
Enquiry rules:
- Always extract every detail the message contains, whatever the intent - a price request can also give quantity and city.
- Match a product to the catalogue name only when it is clearly the same product; otherwise keep the customer's words.
- Keep quantity and unit exactly as said ("500 pcs", "2 ton", "10 rolls").
- For a call or visit, fill call_date and call_time (24-hour "HH:MM") when they are said. Choosing one of the call times in our last message is meeting_request.
- "STOP", "don't message" or "no need" is not_interested.

Examples:
"PVC pipe 4 inch ka rate batao, 500 pcs chahiye Pune me" -> price_request, product PVC pipe 4 inch, 500 pcs, city Pune
"catalogue bhejo"                                         -> catalogue_request
"hum contractor hain, next month chahiye"                 -> gives_details, buyer_type contractor, required_by first of next month
"kal 11 baje call kar lo"                                 -> meeting_request, preferred_call_time tomorrow 11 am, call_date tomorrow, call_time "11:00"
"hello"                                                  -> greeting
"already le liya dusre se"                                -> not_interested
"""


class ProductInterest(AnswerForm):
    name: str = Field(description="Catalogue name if clearly matched, else the customer's words.")
    quantity: str | None = Field(None, description="Exactly as said, with unit, e.g. '500 pcs'.")
    specs: str | None = Field(None, description="Size, grade, colour or other details given.")


class EnquiryUnderstanding(AnswerForm):
    intent: Literal[
        "product_enquiry", "price_request", "catalogue_request", "gives_details",
        "meeting_request", "greeting", "not_interested", "other",
    ]
    products: ListOrNone[ProductInterest] = Field(default_factory=list)
    contact_name: str | None = None
    company_name: str | None = None
    city: str | None = None
    buyer_type: Literal[
        "end_user", "contractor", "trader", "manufacturer", "other"
    ] | None = None
    required_by: date | None = Field(None, description="When they need the goods, if said.")
    preferred_call_time: str | None = Field(None, description="For meeting_request, as a clear date and time.")
    call_date: date | None = Field(None, description="For meeting_request: the day of the call, if said.")
    call_time: str | None = Field(None, description="For meeting_request: 24-hour time 'HH:MM', if said.")
    summary: str = Field(description="One short English line for the sales team.")
    confidence: float = Field(ge=0, le=1)


# ---------------------------------------------------------------------------
# Step 2 - REPLY
# ---------------------------------------------------------------------------

REPLY_PROMPT = """
You write WhatsApp replies for {business_name} to a potential buyer.

Lead: {contact_name}
What to do (decided by our team - do not change it):
{facts}
""" + REPLY_RULES + """
Enquiry rules:
- Never give prices, discounts, stock levels or delivery times unless they are in the facts. For price requests, say the sales team will share a quotation.
- Ask only the questions listed in the facts, at most two in one message.
- If the facts include links, a booked call time or call times to offer, share every one of them exactly.
- Only say a call is booked if the facts say it is booked.
- If the lead is not interested, thank them politely and do not push.
"""
