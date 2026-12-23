"""Turns an enquiry from IndiaMART, Telegram, the website form, an email or a missed call into a lead (S-130).

capture() is the one way in. A real connection only has to call it (or POST to
/chat/api/leads/<source>) with the fields that parse_<source> reads.
"""

import re
from email.utils import parseaddr

from backend.agents.enquiry_agents import documents, sales
from backend.agents.enquiry_agents.followups import hi, question
from backend.core.leads import FINISHED, can_message, new_lead, received, set_status

SOURCES = {"indiamart": "IndiaMART", "telegram": "Telegram", "website": "Website form", "email": "Email", "missed_call": "Missed call"}
_QUANTITY = re.compile(r"\b\d[\d,]*\s*(?:pcs|pieces|nos|units|meters?|metres?|mtrs?|kgs?|tons?|rolls?|tanks?|boxes|bags)\b", re.I)
_PHONE = re.compile(r"(?<![\w])\+?\d[\d\s\-]{8,15}\d(?!\w)")


def clean(value, limit=80) -> str | None:
    """One line of plain text: this comes from outside."""
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit] or None


def clean_phone(value) -> str | None:
    """'098000 00021' and '+91-9800000021' are the same number: '+919800000021'."""
    digits = re.sub(r"\D", "", str(value or "")).lstrip("0")
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    return "+" + digits if 11 <= len(digits) <= 15 else None


def clean_email(value) -> str | None:
    address = parseaddr(str(value or ""))[1].lower()
    return address if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address) else None


def parse_indiamart(d: dict) -> dict:
    """One enquiry in the format of IndiaMART's Lead Manager API (also when it is inside RESPONSE)."""
    if isinstance(d.get("RESPONSE"), dict):
        d = d["RESPONSE"]
    name, message = d.get("SENDER_NAME"), re.sub(r"<br\s*/?>", " ", str(d.get("QUERY_MESSAGE") or ""), flags=re.I)
    kind = {"P": "[called through IndiaMART]", "BIZ": "[looked at our IndiaMART catalogue]"}.get(d.get("QUERY_TYPE"))
    return {"name": None if name == "IndiaMART Buyer" else name, "phone": d.get("SENDER_MOBILE"), "email": d.get("SENDER_EMAIL"),
            "company": d.get("SENDER_COMPANY"), "city": d.get("SENDER_CITY"), "product": d.get("QUERY_PRODUCT_NAME"),
            "message": message.strip() or kind, "query_id": d.get("UNIQUE_QUERY_ID")}


def parse_website(d: dict) -> dict:
    return {k: d.get(k) for k in ("name", "phone", "email", "company", "city", "product", "quantity", "message")}


def parse_email(d: dict) -> dict:
    body = f"{d.get('subject') or ''}\n{d.get('body') or ''}"
    phone = next((p for p in map(clean_phone, _PHONE.findall(body)) if p), None)
    quantity = _QUANTITY.search(body)
    return {"name": parseaddr(str(d.get("from") or ""))[0], "email": d.get("from"), "phone": phone,
            "product": ", ".join(line.split(" - ")[0] for line in documents.matching_lines(body)),
            "quantity": quantity and quantity[0], "message": body.strip()}


def parse_telegram(d: dict) -> dict:
    """answer_next: the AI answers this message, so no standard first message is needed."""
    text = str(d.get("message") or "")
    quantity = _QUANTITY.search(text)
    return {"telegram": str(d.get("chat") or "") or None, "name": d.get("name"), "message": text,
            "product": ", ".join(line.split(" - ")[0] for line in documents.matching_lines(text)),
            "quantity": quantity and quantity[0], "answer_next": d.get("answer_next")}


def parse_missed_call(d: dict) -> dict:
    return {"phone": d.get("caller"), "message": "[missed call]"}


_PARSE = {"indiamart": parse_indiamart, "telegram": parse_telegram, "website": parse_website, "email": parse_email, "missed_call": parse_missed_call}


def _find(store, phone, email, telegram=None) -> str | None:
    """The lead or customer we already have. The phone number decides before the email."""
    if telegram:  # Telegram gives no phone number
        return next((who for who, lead in store.leads.items() if telegram == lead["telegram"]), None)
    if phone:
        for who, lead in store.leads.items():
            if phone == lead["phone"] or phone in lead["other_phones"]:
                return who
        for who, c in store.customers.items():
            if phone == clean_phone(c["phone"]):
                store.lead(who)
                return who
    if email:
        return next((who for who, lead in store.leads.items() if email == lead["email"]), None)
    return None


def _absorb(store, who: str, email: str | None) -> None:
    """The same buyer came by email first (no phone) and now with a phone: keep one lead."""
    other = next((k for k, x in store.leads.items() if k != who and email and x["email"] == email and not x["phone"]), None)
    if other is None:
        return
    old, lead = store.leads.pop(other), store.leads[who]
    lead["details"] = {**old["details"], **lead["details"]}
    lead["sources"] += [s for s in old["sources"] if s not in lead["sources"]]
    lead["log"] = sorted(old["log"] + lead["log"], key=lambda m: m["at"])
    lead["created_at"] = min(old["created_at"], lead["created_at"])
    lead["owner"] = lead["owner"] or old["owner"]
    lead["opted_out"] = lead["opted_out"] or old["opted_out"]


def first_message(store, who: str) -> str:
    lead = store.leads[who]
    details, came = lead["details"], lead["sources"][-1]
    products = details.get("products")
    if came == "Missed call":
        opening = f"{hi(lead)}, we missed your call to {store.business['name']}. Sorry about that!"
    else:
        opening = (f"{hi(lead)}, thank you for contacting {store.business['name']}"
                   + (f" about {products}" if products else "") + ".")
    docs = documents.matching(products or "")
    sheet = f" {documents.links_text(docs[:2])}." if docs else ""
    ask = ("Our sales team will send you a quotation." if sales.is_qualified(details) else question(details))
    return f"{opening}{sheet} {ask}"


def capture(store, source: str, data: dict, owner: str | None = None) -> dict:
    """Creates or updates one lead. owner: the sales person who gets new leads from this source.

    Returns {"lead": id or None, "new": bool, "write": send a first message?, "tell": text for the sales person, "note"}.
    """
    if source not in _PARSE:
        raise ValueError(f"unknown lead source: {source}")
    if not isinstance(data, dict):
        raise ValueError("send one enquiry as a JSON object")
    d = _PARSE[source](data)
    phone, email = clean_phone(d.get("phone")), clean_email(d.get("email"))
    telegram = d.get("telegram")
    if not phone and not email and not telegram:
        raise ValueError("a lead needs a valid phone number or email address")
    query = clean(d.get("query_id"))
    if query and query in store.seen_queries:
        return {"lead": None, "new": False, "write": False, "tell": None, "note": f"Enquiry {query} is already in the list."}

    at, came = store.clock(), SOURCES[source]
    found = {"contact_name": clean(d.get("name")), "company_name": clean(d.get("company")), "city": clean(d.get("city")),
             "products": clean(d.get("product"), 200), "quantity": clean(d.get("quantity"))}
    found = {k: v for k, v in found.items() if v}
    who = _find(store, phone, email, telegram)
    is_new = who is None
    if is_new:
        numbers = [int(k[5:]) for k in store.leads if re.fullmatch(r"LEAD-\d+", k)]
        who = f"LEAD-{max(numbers, default=0) + 1:02d}"
        store.leads[who] = new_lead(found.get("contact_name"), came, phone=phone, email=email, telegram=telegram, at=at)
    lead = store.leads[who]
    before = "opted out" if lead["opted_out"] else lead["status"]
    if query:
        store.seen_queries.append(query)
    if came not in lead["sources"]:
        lead["sources"].append(came)
    if phone and lead["phone"] and phone != lead["phone"] and phone not in lead["other_phones"]:
        lead["other_phones"].append(phone)
    lead["phone"], lead["email"] = lead["phone"] or phone, lead["email"] or email
    _absorb(store, who, email)

    details = lead["details"]
    if found.get("products") and details.get("products") and found["products"].lower() not in details["products"].lower():
        details["products"] += f", {found['products']}"  # they want something more
    for k, v in found.items():
        details.setdefault(k, v)  # what they told us in the chat wins over a form
    if owner and who not in store.customers:  # an existing customer stays with their own sales person
        lead["owner"] = lead["owner"] or owner
    lead["owner"] = sales.owner_for(store, who)

    message = clean(d.get("message"), 1000) or "(no message)"
    if before == "opted out":
        lead["log"].append({"at": at.isoformat(timespec="seconds"), "dir": "in", "text": f"[{came}] {message}"})
    elif not d.get("answer_next"):
        if before in FINISHED:  # an old lead is back
            set_status(lead, "talking", at)
        status = lead["status"]
        received(lead, f"[{came}] {message}", at)
        if status == "new" and not lead["opted_out"]:  # they enquired, but have not answered us yet
            lead["status"] = status
            lead["reached"].pop("talking", None)
    # Someone we are already talking to does not need a second welcome.
    write = can_message(lead) and not lead["opted_out"] and not d.get("answer_next") and (
        before in FINISHED or not any(m["dir"] == "out" for m in lead["log"]))
    if write:
        lead["first_message"] = "due"
    if sales.is_qualified(details) and lead["status"] in ("new", "talking"):
        set_status(lead, "qualified", at)

    name = details.get("contact_name") or lead["phone"] or lead["email"] or came
    head = f"*New lead* {who}" if is_new else f"*{who} enquired again*"
    advice = ("They opted out of messages, so the agent will not write. Call them if you think it is right." if lead["opted_out"]
              else "" if write or d.get("answer_next") else "No phone number: please answer by email." if not can_message(lead)
              else "They are already talking to us, so no second welcome is sent.")
    contact = ", ".join(x for x in (lead["phone"], lead["email"]) if x) or f"{came} chat"
    tell = f"{head} from {came}: {name} ({contact}).\n{message}\n{advice}".strip()
    note = f"{'New lead' if is_new else 'Merged into'} {who} ({name}) from {came}."
    return {"lead": who, "new": is_new, "write": write, "tell": tell, "note": note}
