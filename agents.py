"""Connects the chat page (server.py + studio.js) to the three agents in backend/.

1. AGENTS, ROLES, PEOPLE, SUGGESTIONS: what the page shows.
2. choose(): which agent answers a message in Team chat or in a person's own chat.
3. reply(): runs the agent. Its draft goes back to the server with a "ticket".
4. finish(): called when the draft is sent, approved, edited or rejected. Only then is anything saved.

Restart server.py after a change. Customers and invoices are the invented ones in backend/fake_data.py, or the ones
imported from Excel on the "Billing data" page (saved in data/billing.json).
"""

import copy
import itertools
import os
import re
import threading
from datetime import date, datetime, time
from decimal import Decimal

from langgraph.types import Command

from backend import fake_data as fd
from backend.agents.collection_agents import metrics as M
from backend.agents.collection_agents import msmed
from backend.agents.collection_agents import reminders as R
from backend.agents.enquiry_agents import capture as C
from backend.agents.enquiry_agents import documents, followups, funnel, sales
from backend.core import billing as B
from backend.core import leads as L
from backend.core import payments
from backend.core import pdf
from backend.agents.collection_agents.graph import build_graph as build_collection
from backend.agents.enquiry_agents.graph import build_graph as build_enquiry
from backend.agents.enquiry_agents.graph import details_text
from backend.agents.order_status_agents.graph import build_graph as build_order
from backend.core.formatting import inr, nice_date
from backend.core.guards import script_of
from backend.core import speech  # noqa: F401 - server.py uses it for voice notes
from backend.core.llm import backup_model, default_model, load_env, make_safe_llm as make_llm, provider_of
from backend.core.store import Store

load_env()
COMPANY = fd.BUSINESS["name"]
MODEL = default_model()  # from .env
BACKUP = backup_model(MODEL)  # answers when MODEL fails
START_DATE = fd.TODAY    # the demo clock starts on this day, to match the invoices and orders
BILLING_FILE = None      # server.py sets these: imported Excel data, invoice PDFs, statement PDFs
INVOICE_DIR = None
STATEMENT_DIR = None
_billing = None          # the imported data, or None for the demo data

# id: lower-case letters, digits and _ only
AGENTS = {
    "collection": {
        "name": "Collection", "icon": "💰", "color": "#0d9488",
        "tagline": "Follows up overdue invoices",
        "pitch": "Sends payment reminders up a ladder, reads the replies, notes promises and payments, "
                 "and passes disputes to accounts.",
        "does": ["Sends one reminder a buyer, stage by stage", "Notes promises and checks they are kept",
                 "Asks for the UTR when a customer says they paid", "Passes disputes to the accounts team"],
        "users": ["customer"],       # roles that usually talk to it; the first is the default
        "files": ["English, Hindi or Hinglish text", "Voice note"],
        "outside": "customers",      # shows the Shadow mode switch
        "shadow": True,              # Shadow mode at the start
        "keywords": ["payment", "pay ", "paid", "invoice", "inv-", "bill", "utr", "upi", "neft", "bank", "ledger",
                     "due", "paise", "paisa", "amount", "rate galat", "k aaj", "pakka",
                     # voice notes in Hindi arrive in Devanagari
                     "पेमेंट", "पेमंट", "भुगतान", "पैसे", "पैसा", "बिल", "इनवॉइस", "इन्वॉइस", "बैंक", "यूपीआई", "रुपये", "रुपए"],
    },
    "order": {
        "name": "Order status", "icon": "📦", "color": "#ea580c",
        "tagline": "Answers questions about orders",
        "pitch": "Tells customers where their order is, and passes changes and complaints to the right team.",
        "does": ["Gives status, dates and LR numbers", "Passes change and cancel requests to sales",
                 "Logs complaints"],
        "users": ["customer"],
        "files": ["English, Hindi or Hinglish text", "Voice note"],
        "outside": "customers", "shadow": True,
        "keywords": ["order", "so-", "dispatch", "deliver", "lr ", "tracking", "maal", "saaman", "e-way", "eway",
                     "cancel", "damage", "toot", "kam aaye", "late", "certificate", "kab aayega", "pahunch", "quantity",
                     "ऑर्डर", "आर्डर", "ऑडर", "डिलीवरी", "डिलिवरी", "डिस्पैच", "माल", "सामान", "कैंसल", "कैंसिल",
                     "टूटा", "टूटी", "कब आएगा", "पहुंच", "पहुँच"],
    },
    "enquiry": {
        "name": "Enquiry", "icon": "🧲", "color": "#4f46e5",
        "tagline": "Looks after new leads",
        "pitch": "Answers new buyers, asks the next question and hands quotations to sales.",
        "does": ["Takes in leads from IndiaMART, Telegram, website, email and missed calls", "Asks for product, quantity, city and date",
                 "Sends the matching spec sheet, never a price", "Scores leads and books calls with sales",
                 "Follows up until they order, decline or go cold"],
        "users": ["lead"],
        "files": ["English, Hindi or Hinglish text", "Voice note"],
        "outside": "leads", "shadow": True,
        "keywords": ["catalogue", "catalog", "brochure", "quotation", "price list"],
    },
}

# "outside" people are not in the company: in Shadow mode, messages to them wait for approval.
ROLES = {
    "owner": {"title": "Owner", "color": "#4f46e5", "approves": True, "outside": False},
    "staff": {"title": "Team", "color": "#0f766e", "approves": False, "outside": False},
    "customer": {"title": "Customer", "color": "#0369a1", "approves": False, "outside": True},
    "lead": {"title": "Lead", "color": "#9333ea", "approves": False, "outside": True},
}

TEAMS = {"accounts": "Accounts team", "sales": "Sales team", "dispatch": "Dispatch team",
         "production": "Production team"}


def _digits(phone):
    return phone.lstrip("+")


# "ref" is the person's id in the backend data
PEOPLE = [
    {"name": "Owner", "role": "owner", "phone": "910000000001"},
    *({"name": name, "role": "staff", "phone": f"91000000001{i}"} for i, name in enumerate(TEAMS.values())),
    *({"name": f"{name} ({job})", "role": "staff", "phone": f"91000000002{i}"} for i, (name, job) in enumerate(fd.STAFF.items())),
    *({"name": f"{lead['contact'] or 'New visitor'} ({lead['source']})", "role": "lead",
       "phone": _digits(lead["phone"]), "ref": ref} for ref, lead in fd.LEADS.items()),
]
_NAMES = {p["ref"]: p["name"] for p in PEOPLE if "ref" in p}  # customers are added by customer_people()
_STAFF = {name: f"{name} ({job})" for name, job in fd.STAFF.items()}  # "Priya Deshmukh" -> her name on the page

# role -> [(suggested message, the agent it is for)]
SUGGESTIONS = {
    "owner": [], "staff": [],
    "customer": [("Friday tak pakka kar dunga", "collection"), ("payment kar diya, check karo", "collection"),
                 ("bank details bhejo", "collection"), ("mera order kab aayega?", "order"),
                 ("order cancel kar do", "order"), ("maal toota hua aaya hai", "order")],
    "lead": [("PVC pipe 4 inch ka rate batao, 500 pcs chahiye Pune me", "enquiry"),
             ("catalogue bhejo", "enquiry"), ("kal 11 baje call kar lo", "enquiry")],
}

_BUILD = {"collection": build_collection, "order": build_order, "enquiry": build_enquiry}
_LOCK = threading.RLock()
_ids = itertools.count(1)
_stores, _graphs, _last_agent = {}, {}, {}
clock = lambda: datetime.combine(start_date(), time(10))  # server.py puts the demo clock here
SOURCE_OWNER = lambda source: None  # server.py: the sales person chosen on the Lead sources page
LEADS_FILE = None  # server.py sets this: where leads and their conversations are kept after a restart
_lead_drafts = {}  # ticket -> a first message, follow-up or holding reply waiting to go out
_reminders = {}    # ticket -> a reminder waiting to go out (see finish)
_opening = []      # the messages people got before the demo starts

# Buttons on the agent's desk. Normally these run on a schedule.
JOBS = [
    {"name": "reminders", "label": "Send today's reminders", "agent": "collection"},
    {"name": "summary", "label": "Daily summary to the owner", "agent": "collection"},
    {"name": "monthly", "label": "Monthly report: go-live vs now", "agent": "collection"},
    {"name": "notices", "label": "Draft MSMED interest notices", "agent": "collection"},
    {"name": "receipts", "label": "Demo: promised money arrives", "agent": "collection"},
    {"name": "followups", "label": "Send today's follow-ups", "agent": "enquiry"},
    {"name": "lead_indiamart", "label": "Demo: IndiaMART enquiry arrives", "agent": "enquiry"},
    {"name": "lead_telegram", "label": "Demo: Telegram enquiry arrives", "agent": "enquiry"},
    {"name": "lead_website", "label": "Demo: website form arrives", "agent": "enquiry"},
    {"name": "lead_email", "label": "Demo: email enquiry arrives", "agent": "enquiry"},
    {"name": "lead_missed_call", "label": "Demo: missed call", "agent": "enquiry"},
]


_ALL_JOBS = list(JOBS)


def start_date():
    """Demo data: the fixed demo day, so the fake invoices are overdue. Imported data: the real date."""
    return date.today() if _billing else START_DATE


def problem():
    """Why the agents cannot run, or None."""
    key = {"anthropic": "ANTHROPIC_API_KEY", "nvidia": "NVIDIA_API_KEY", "groq": "GROQ_API_KEY"}[provider_of(MODEL)]
    return None if os.environ.get(key) else f"No AI key found: add GROQ_API_KEY, NVIDIA_API_KEY or {key} to .env"


def reset(keep_leads=False):
    """Start again with clean data. Each agent has its own store. keep_leads: read the saved leads (server start)."""
    global _billing
    with _LOCK:
        llm = make_llm(MODEL)
        _last_agent.clear()
        _reminders.clear()
        _lead_drafts.clear()
        _demo_next.clear()
        _billing = B.load(BILLING_FILE)
        # with real data there is no pretend money: payments come with the next Excel
        JOBS[:] = [j for j in _ALL_JOBS if not (_billing and j["name"] == "receipts")]
        for agent, build in _BUILD.items():
            _stores[agent] = Store(start_date(), _billing)
            # Always stop before sending: the server decides if the draft is held or sent at once.
            _graphs[agent] = build(llm, _stores[agent], shadow_mode=True)
        enquiry = _stores["enquiry"]
        enquiry.clock = lambda: clock()
        if LEADS_FILE and keep_leads:
            L.load(LEADS_FILE, enquiry)
        elif LEADS_FILE and LEADS_FILE.exists():  # a reset must not lose real work by accident
            LEADS_FILE.replace(LEADS_FILE.with_suffix(f".before-reset-{datetime.now():%Y%m%d-%H%M%S}.json"))
        customer_people()
        lead_people()
        _save_leads()
        _opening.clear()
        store = _stores["collection"]
        if _billing:  # real data: nothing was sent yet; the first "Send today's reminders" sends the first ones
            if not store.baseline:
                _billing["baseline"] = M.save_baseline(store, start_date())
                B.save(BILLING_FILE, _billing)
            return
        # The reminders that went out before the demo starts (as if the daily run had happened)
        first = R.plan(store, START_DATE, opening=True)
        for r in first["reminders"]:
            R.apply(store, r)
            _opening.append(("collection", _NAMES[r["customer"]], r["text"]))
        for h in first["headsups"]:
            R.apply(store, h)
            _opening.append(("collection", _STAFF[h["to"]], h["text"]))
        M.save_baseline(store, START_DATE)  # the go-live numbers, compared with later


def opening():
    """Earlier messages: [(agent, person's name, text)], or with ("in" or "out", time) added for a saved conversation."""
    return (list(_opening)
            + [("enquiry", _NAMES[ref], m["text"], m["dir"], m["at"])
               for ref, lead in _stores["enquiry"].leads.items() if L.can_message(lead) for m in lead["log"]])


# --- leads --------------------------------------------------------------------------------

_demo_next = {}  # source -> how many of its demo leads have arrived


def _save_leads():
    if LEADS_FILE:
        L.save(LEADS_FILE, _stores["enquiry"])


def customer_people():
    """The customers (demo or imported), as people for the page."""
    with _LOCK:
        used, result = {p["name"] for p in PEOPLE}, []
        for ref, c in _stores["collection"].customers.items():
            name = c["name"] if c["contact"] in (c["name"], None, "") else f"{c['contact']} ({c['name']})"
            if name in used:
                name = f"{name} {ref}"
            used.add(name)
            _NAMES[ref] = name
            result.append({"name": name, "role": "customer", "phone": _digits(c.get("phone") or ""), "ref": ref})
        return result


def dynamic_people():
    """Everyone who is not fixed in PEOPLE: customers, then leads. server.py adds them to the page."""
    return customer_people() + lead_people()


def lead_people():
    """Everyone who came in as a lead, as people for the page. Leads with only an email address have no chat."""
    with _LOCK:
        known, result = {p["ref"] for p in PEOPLE if "ref" in p} | set(_stores["collection"].customers), []
        used = {p["name"] for p in PEOPLE} | {_NAMES[c] for c in _stores["collection"].customers if c in _NAMES}
        for ref, lead in _stores["enquiry"].leads.items():
            if ref in known:
                continue
            name = f"{lead['contact'] or lead['phone'] or lead['email']} ({lead['source']})"
            if name in used:  # two people with one name
                name = f"{lead['contact']} {lead['phone'][-4:] if lead['phone'] else ref} ({lead['source']})"
            used.add(name)
            _NAMES[ref] = name
            if L.can_message(lead):
                result.append({"name": name, "role": "lead", "phone": _digits(lead["phone"] or ""), "ref": ref})
        return result


def _draft(who, kind, text, number=0):
    """A message to a lead that is counted only when it goes out."""
    ticket = f"lead:{next(_ids)}"
    _lead_drafts[ticket] = {"lead": who, "kind": kind, "text": text, "number": number}
    return {"person": _NAMES[who], "text": text, "ticket": ticket}


def _withdraw(who):
    """Our waiting drafts to this lead are out of date: the server takes them off the approval list."""
    old = [t for t, d in _lead_drafts.items() if d["lead"] == who]
    for t in old:
        del _lead_drafts[t]
    return old


def incoming(agent, person, text, file):
    """A lead wrote. Follow-ups stop at once, even while the reply still waits for approval. Returns old tickets."""
    ref = person.get("ref")
    if agent != "enquiry" or not ref:
        return []
    with _LOCK:
        store = _stores["enquiry"]
        L.received(store.lead(ref), text or f"[file: {file['name']}]", clock())
        _save_leads()
        return _withdraw(ref)


def capture(source, data):
    """An enquiry from outside. Returns {"parts", "withdraw", "note", "lead"}. ValueError if it cannot be a lead."""
    with _LOCK:
        store = _stores["enquiry"]
        store.today = clock().date()
        r = C.capture(store, source, data, SOURCE_OWNER(source))
        parts, old, who = [], [], r["lead"]
        if who:
            lead_people()
            lead = store.leads[who]
            points = sales.score(lead["details"], lead["signals"], store.today)
            parts.append({"to": _STAFF[lead["owner"]], "text": f"{r['tell']}\nScore: {points} ({sales.label(points)})"})
            if r["write"]:
                old = _withdraw(who)
                parts.append(_draft(who, "first", C.first_message(store, who)))
            _save_leads()
        return {"parts": parts, "withdraw": old, "note": r["note"], "lead": who}


def telegram_lead(chat):
    """The lead who writes from this Telegram chat, or None."""
    with _LOCK:
        return C._find(_stores["enquiry"], None, None, str(chat))


def telegram_chat(ref):
    """The real Telegram chat of a lead, or None (also for the demo leads: nothing is really sent to them)."""
    with _LOCK:
        lead = _stores["enquiry"].leads.get(ref)
        chat = lead and lead["telegram"]
        return chat if chat and chat.isdigit() else None


def lead_list():
    """Every lead for the Lead sources page, newest first."""
    with _LOCK:
        store, rows = _stores["enquiry"], []
        today = clock().date()
        for ref, lead in store.leads.items():
            d = lead["details"]
            points = sales.score(d, lead["signals"], today)
            rows.append({"ref": ref, "name": d.get("contact_name") or lead["contact"] or "New visitor",
                         "contact": lead["phone"] or lead["email"] or "Telegram chat", "sources": lead["sources"],
                         "wants": ", ".join(x for x in (d.get("products"), d.get("quantity"), d.get("city")) if x),
                         "status": L.STATUSES[lead["status"]], "score": points, "label": sales.label(points),
                         "owner": lead["owner"], "at": lead["created_at"], "waiting": bool(lead["asked_at"])})
        return sorted(reversed(rows), key=lambda r: r["at"], reverse=True)


def _follow_up(today):
    with _LOCK:
        store = _stores["enquiry"]
        store.today = today
        plan = followups.plan(store, today, {d["lead"] for d in _lead_drafts.values() if d["kind"] != "holding"})
        lead_people()
        parts = [_draft(who, "first", C.first_message(store, who)) for who in plan["first"]]
        parts += [_draft(who, "followup", text, number) for who, number, text in plan["followups"]]
        for who in plan["cold"]:
            L.set_status(store.leads[who], "cold", clock())
        for who, days in plan["nudges"]:
            lead = store.leads[who]
            lead["nudged_on"] = today.isoformat()
            what = "is qualified and waits for a quotation" if lead["status"] == "qualified" else "waits for our answer"
            parts.append({"to": _STAFF[sales.owner_for(store, who)],
                          "text": f"*Reminder*: {_NAMES[who]} {what} since {days} day{'s' if days > 1 else ''}. {details_text(lead['details'])}"})
        _save_leads()
        said = [f"{n} {word}" for n, word in ((len(plan["first"]) + len(plan["followups"]), "message(s) to leads"),
                                              (len(plan["nudges"]), "reminder(s) to sales"), (len(plan["cold"]), "lead(s) marked cold")) if n]
        waits = f" {len(_lead_drafts)} draft(s) wait for approval if Shadow mode is on." if _lead_drafts else ""
        return {"parts": parts, "note": f"Follow-ups: {', '.join(said)}.{waits}" if said else "No lead needs a follow-up today." + waits}


def export(name):
    with _LOCK:
        store = _stores["enquiry"]
        store.today = clock().date()
        if name == "leads":
            return L.leads_csv(store, lambda d: sales.score(d["details"], d["signals"], store.today))
        return L.conversations_csv(store)


_LEAD_STEPS = {"lead_quoted": ("quoted", "Quotation sent"), "lead_ordered": ("ordered", "Order received"),
               "lead_declined": ("declined", "Not interested")}


def _lead_act(action, who, by):
    store = _stores["enquiry"]
    lead = store.leads.get(who)
    if lead is None:
        raise ValueError("this lead is not in the list any more")
    at = clock()
    if action == "lead_answered":  # a person called or wrote to them outside this page
        L.sent(lead, f"[answered by {by}]", at)
        note = f"{_NAMES[who]}: marked as answered."
    else:
        status, words = _LEAD_STEPS[action]
        L.set_status(lead, status, at)
        if status == "quoted":  # now we wait for them: follow-ups start from today
            lead.update(asked_at=None, waiting_since=at.date().isoformat(), followups_sent=0)
        lead["log"].append({"at": at.isoformat(timespec="seconds"), "dir": "out", "text": f"[{words}, noted by {by}]"})
        note = f"{_NAMES[who]}: {words.lower()}."
    old = _withdraw(who)
    _save_leads()
    return {"agent": "enquiry", "parts": [], "withdraw": old, "note": note}


def document(doc_id):
    doc = documents.LIBRARY.get(doc_id)
    return doc and {**doc, "business": COMPANY}


def choose(person, text):
    """Returns the id of the agent that answers. Not used inside an agent's own channel: that agent answers there."""
    if person["role"] == "lead":
        return "enquiry"
    words = text.lower() + " "
    scores = {a: sum(k in words for k in card["keywords"]) for a, card in AGENTS.items()}
    best = max(scores, key=scores.get)
    # No clear word ("ok", "kal"): stay with the agent they were already talking to.
    return best if scores[best] else _last_agent.get(person.get("ref"), "collection")


HOLDING = {"latin": "Thank you for your message. Our team will get back to you shortly.",
           "devanagari": "आपके संदेश के लिए धन्यवाद। हमारी टीम जल्द ही आपसे संपर्क करेगी।"}


def _clean(reason):
    return re.sub(r"\s+", " ", reason or "unknown reason")


def _handed_over(person, text, reason, agent):
    return {"to": "Owner", "text": f"*{person['name']}* needs a person.\nThey wrote: {text}\nReason: {_clean(reason)}\n"
                                   f"To answer: {AGENTS[agent]['name']} desk → Handed to a person → ↩ Reply."}


def reply(agent, person, text, file, history, today):
    """Runs the agent on one message.

    Returns {"parts": [...], "intent": what the AI understood, "note": a short message for the screen}.
    A part is {"text", "to"?, "ticket"?}. "to" is a role or a person's exact name (left out: the person
    who wrote). A part with a ticket is a draft: the server calls finish(ticket, ...) when it is decided.
    """
    ref = person.get("ref")
    if ref is None:
        return {"parts": [], "note": "The agents answer customers and leads. Choose one under “You are”."}
    if agent != "enquiry" and ref not in _stores["collection"].customers:
        return {"parts": [], "note": f"{AGENTS[agent]['name']} only knows existing customers. Leads talk to Enquiry."}

    parts = []
    if file:  # the agents read text only (a voice note arrives here as text), so a person looks at the file
        parts.append({"to": "Owner", "text": f"*{person['name']}* sent a file: {file['name']}. Please check it."})
        if not text:
            return {"parts": parts, "note": "The agents can't read files: passed to the owner."}

    with _LOCK:
        store, graph = _stores[agent], _graphs[agent]
        store.today = today
        _last_agent[ref] = agent
        ticket = f"{agent}:{next(_ids)}"
    result = graph.invoke({"customer_id": ref, "message": text}, {"configurable": {"thread_id": ticket}})
    intent = (result.get("understanding") or {}).get("intent")

    if "__interrupt__" in result:
        draft = result["__interrupt__"][0].value["draft"]
        part = {"text": draft, "ticket": ticket}
        if agent == "enquiry":  # the catalogue or spec sheets it chose go with the reply as PDF files
            ids = [i for c in result.get("changes") or [] if c["kind"] == "document_sent" for i in c["ids"]]
            files = documents.files([documents.LIBRARY[i] for i in ids if i in documents.LIBRARY])
            if files:
                part["after"] = files
        if agent == "enquiry" and intent == "not_interested":  # closed now, not only after the thank-you is approved
            with _LOCK:
                L.set_status(store.lead(ref), "declined", clock())
                _save_leads()
        return {"parts": [*parts, part], "intent": intent}
    if result.get("status") == "no_reply":
        return {"parts": parts, "intent": intent, "note": "Understood. No reply is needed for this message."}
    if agent == "enquiry":  # a new buyer should not be left without any answer
        with _LOCK:
            lead = store.lead(ref)
            if lead["holding_on"] != today.isoformat() and not lead["opted_out"]:
                _NAMES.setdefault(ref, person["name"])
                parts.append({**_draft(ref, "holding", HOLDING[script_of(text)]), "person": None})
    return {"parts": [*parts, _handed_over(person, text, result.get("handoff_reason"), agent)], "intent": intent,
            "note": "Handed to a person: the owner got a message."}


def finish(ticket, approve, text=None):
    """The draft was sent (approve=True, perhaps with the owner's own text) or rejected.

    Saves what the agent decided and returns messages for the teams: [{"to", "text"}].
    """
    agent = ticket.split(":")[0]
    if agent == "reminder":
        with _LOCK:
            r = _reminders.pop(ticket, None)
            if r and approve:
                R.apply(_stores["collection"], r, text)
        return []
    if agent == "lead":
        with _LOCK:
            d = _lead_drafts.pop(ticket, None)
            lead = d and _stores["enquiry"].leads.get(d["lead"])
            if lead and approve:
                L.sent(lead, text or d["text"], clock(), d["kind"], d["number"])
            elif lead and d["kind"] == "followup":  # rejected: skip this one, do not suggest it again tomorrow
                lead["followups_sent"] = d["number"]
            elif lead and d["kind"] == "first":
                lead["first_message"] = None
            _save_leads()
        return []
    with _LOCK:
        store, graph = _stores[agent], _graphs[agent]
        before = len(store.tasks)
        decision = {"action": "edit", "text": text} if approve and text else {"action": "approve" if approve else "reject"}
        result = graph.invoke(Command(resume=decision), {"configurable": {"thread_id": ticket}})
        if agent == "enquiry":
            if result.get("status") == "sent":
                L.sent(store.lead(result["customer_id"]), result["reply"], clock())
            _save_leads()
        return [{"to": _STAFF.get(t.get("person")) or TEAMS[t["team"]], "text": f"*Task* for {_NAMES[t['customer']]}:\n{t['text']}"}
                for t in store.tasks[before:]]


# --- scheduled jobs ----------------------------------------------------------------------

def run_job(name, today):
    """A job from JOBS. Returns {"parts": [...], "note"}.

    A part is {"person": a person's exact name, "text", "ticket", "hold"} for a message to a buyer
    (saved by finish() when it goes out), or {"to", "text"} for a message to our own people.
    """
    if name == "followups":
        return _follow_up(today)
    if name.startswith("lead_"):
        source = name.removeprefix("lead_")
        number = _demo_next.get(source, 0)
        if number >= len(fd.DEMO_LEADS[source]):
            return {"parts": [], "note": f"No more demo leads from {C.SOURCES[source]}. Reset the demo to start again."}
        _demo_next[source] = number + 1
        return capture(source, fd.DEMO_LEADS[source][number])
    with _LOCK:
        store = _stores["collection"]
        store.today = today
        if name == "receipts":
            parts = []
            for cid, amount, refs in R.promised_due(store, today):
                store.record_receipt(cid, amount, today, refs)
                parts.append({"to": TEAMS["accounts"], "text": f"*Tally (demo)*: received {inr(amount)} from "
                                                                 f"{store.customer(cid)['name']} against {', '.join(refs)}."})
            R.check_promises(store, today)
            return {"parts": parts, "note": None if parts else "No promised payment is due by today."}
        if name == "summary":
            R.check_promises(store, today)
            return {"parts": [{"to": "Owner", "text": M.daily_summary(store, today)}], "note": "Summary sent to the owner."}
        if name == "monthly":
            return {"parts": [{"to": "Owner", "text": M.monthly_report(store, today)}], "note": "Report sent to the owner."}
        waiting = {r["customer"] for r in _reminders.values()}
        if name == "notices":
            return _notices(store, today, waiting)
        if name != "reminders":
            raise KeyError(name)
        result = R.plan(store, today, skip=waiting)
        if result["blocked"]:
            return {"parts": [], "note": result["blocked"]}
        parts = []
        for h in result["headsups"]:  # our own sales people: sent at once
            R.apply(store, h)
            parts.append({"to": _STAFF[h["to"]], "text": h["text"]})
        for r in result["reminders"]:
            parts += _ticket(store, r)
            if r["hold"]:
                parts.append({"to": "Owner", "text": f"*Key account* {store.customer(r['customer'])['name']}: "
                                                     f"{R.STAGE_NAMES[r['stage']].lower()} reminder waits for your approval "
                                                     f"({r['why'].split(' - ')[0]})."})
        later = "; ".join(f"{store.customer(c)['name']}: {why}" for c, why in result["waiting"])
        if result["reminders"]:
            note = None
        elif later:
            note = f"No reminder sent today. Waiting: {later}."
        else:
            note = ("Nothing to send today: every buyer already has the reminder for their stage"
                    + (", or one is waiting for approval." if waiting else "."))
        if note and result["headsups"]:
            note += f" {len(result['headsups'])} heads-up(s) sent to sales."
        return {"parts": parts, "note": note}


def _ticket(store, r):
    """A message to a buyer that is saved only when it goes out. A reminder comes with a statement PDF,
    and the copies of its invoices that were uploaded follow it once it is sent."""
    ticket = f"reminder:{next(_ids)}"
    _reminders[ticket] = r
    part = {"person": _NAMES[r["customer"]], "text": r["text"], "ticket": ticket, "hold": r["hold"]}
    if "stage" in r and STATEMENT_DIR:
        copies = [ref for ref in r["refs"] if invoice_copy(ref)]
        part["file"] = statement(store, r["customer"], r["refs"], copies, ticket.split(":")[1])
        part["after"] = [{"path": str(invoice_copy(ref)), "name": f"Invoice {ref}.pdf", "type": "document"} for ref in copies]
    return [part]


def invoice_copy(ref):
    """The uploaded PDF of an invoice, or None."""
    path = INVOICE_DIR and INVOICE_DIR / f"{B.safe_ref(ref)}.pdf"
    return path if path and path.is_file() else None


def statement(store, cid, refs, copies=(), number=""):
    """Writes the statement PDF for these invoices. Returns it as a file for a message."""
    c, today = store.customer(cid), store.today
    invoices = [i for i in store.open_invoices(cid) if i["ref"] in refs]
    total = sum((i["amount"] for i in invoices), Decimal(0))
    link = R.pay_link(store, cid, [i["ref"] for i in invoices], total)
    rows = [{**i, "days": store.days_overdue(i, today)} for i in invoices]
    data = pdf.statement(store.business, c, rows, today, link and link["url"], copies,
                         "")
    STATEMENT_DIR.mkdir(parents=True, exist_ok=True)
    path = STATEMENT_DIR / f"statement-{B.safe_ref(cid)}-{today:%Y%m%d}-{number}.pdf"
    path.write_bytes(data)
    return {"path": str(path), "name": f"Statement {c['name']} {today:%d-%m-%Y}.pdf", "type": "document"}


def _notices(store, today, waiting):
    """MSMED interest notices: drafts that always wait for the owner (S-090)."""
    if not store.msmed["registered"]:
        return {"parts": [], "note": "MSMED interest is off: the business is not marked as a registered micro or small enterprise."}
    done = {r for n in store.notices for r in n["refs"]}
    parts = []
    for cid in store.customers:
        if cid in waiting:
            continue
        invoices = [i for i in store.open_invoices(cid) if i["ref"] not in done
                    and not store.reminders_paused(i["ref"], today) and R.invoice_stage(store, i, today) == "escalation"]
        draft = msmed.notice(store, cid, invoices, today)
        if draft:
            r = {"customer": cid, "kind": "notice", "text": draft["text"], "hold": True,
                 "changes": [{"kind": "notice", "refs": draft["refs"], "principal": str(draft["principal"]),
                              "interest": str(draft["interest"])}]}
            parts += _ticket(store, r)
    if not parts:
        return {"parts": [], "note": "No notice to draft: no invoice at the escalation stage is past the Act's 45 days."}
    return {"parts": parts, "note": f"{len(parts)} notice draft(s) wait for your approval. Check the rate and text with your CA."}


def act(action, item, who, text=None):
    """A button on the desk: a dispute case, a hold on firm reminders, a lead's next step, or a person's own
    reply to a conversation the agent handed over."""
    with _LOCK:
        if action in ("reply", "handoff_done"):
            agent, hid = item.split(":", 1) if ":" in item else ("", item)
            if agent not in _stores:
                raise ValueError("unknown conversation")
            text = (text or "").strip() if action == "reply" else None
            if action == "reply" and not text:
                raise ValueError("Write the reply first")
            store = _stores[agent]
            h = store.answer_handoff(hid, who, text)
            if not text:
                return {"parts": [], "note": "Marked done. Nothing was sent."}
            if agent == "enquiry":  # it counts as our answer: follow-ups and response time see it
                L.sent(store.lead(h["customer"]), text, clock())
                _save_leads()
            return {"agent": agent, "parts": [{"person": _NAMES[h["customer"]], "text": text}],
                    "note": f"Sent to {_NAMES[h['customer']]}."}
        if action in _LEAD_STEPS or action == "lead_answered":
            return _lead_act(action, item, who)
        store = _stores["collection"]
        if action == "resolve":
            case = store.resolve_case(item, who)
            text = (f"*{case['id']} resolved* by {who}: {store.customer(case['customer'])['name']}, "
                    f"{', '.join(case['refs'])}. Reminders for these invoices start again.")
            return {"parts": [{"to": "Owner", "text": text}], "note": f"{case['id']} resolved. Reminders start again."}
        if action == "hold":
            until = store.hold_firm_reminders(item, who)
            text = f"*Hold*: {who} stopped firm reminders to {store.customer(item)['name']} until {until}."
            return {"parts": [{"to": "Owner", "text": text}], "note": f"Firm reminders on hold until {until}."}
        raise KeyError(action)


def pay(link_id, today):
    """The buyer paid through a payment link (demo provider)."""
    with _LOCK:
        store = _stores["collection"]
        store.today = today
        link = payments.paid(store, link_id, today)
        R.check_promises(store, today)
        text = (f"*Paid by link*: {inr(link['paid_amount'])} from {store.customer(link['customer'])['name']} "
                f"for {', '.join(link['refs'])}. Matched in Tally (demo).")
        return {"link": link, "parts": [{"to": TEAMS["accounts"], "text": text}]}


def payment_link(link_id):
    with _LOCK:
        link = _stores["collection"].payment_links.get(link_id)
        if link is None:
            return None
        return {**link, "business": COMPANY, "buyer": _stores["collection"].customer(link["customer"])["name"]}


def forget(ticket):
    """A reminder that was blocked (agent paused): nothing is saved, it can be planned again."""
    with _LOCK:
        _reminders.pop(ticket, None)
        _lead_drafts.pop(ticket, None)


# --- the panel on the right ---------------------------------------------------------

def _money(part):
    return f"{inr(part['amount'])} on {part['date']}"


def _section(title, rows, empty="Nothing yet."):
    """rows: [(ref, title, meta)] or [(ref, title, meta, buttons)]; a button is {"label", "action", "id"}."""
    return {"title": title, "empty": empty,
            "items": [{"ref": r[0], "title": r[1], "meta": r[2], **({"actions": r[3]} if len(r) > 3 and r[3] else {})}
                      for r in rows]}


def desk(agent, today=None):
    """Lists for the panel on the right, for one agent, on the demo clock's day."""
    with _LOCK:
        s = _stores[agent]
        if today:
            s.today = today
        tasks = _section("Tasks for the teams", [(t.get("person") or TEAMS[t["team"]], t["text"], _NAMES[t["customer"]]) for t in s.tasks])
        def handed(h):
            if h.get("status", "open") == "open":
                meta, buttons = f"{_clean(h['reason'])} · waiting for you", [
                    {"label": "↩ Reply", "action": "reply", "id": f"{agent}:{h['id']}", "text": h.get("draft") or ""},
                    {"label": "✓ Done, no reply", "action": "handoff_done", "id": f"{agent}:{h['id']}"}]
            else:
                meta, buttons = (f"{_clean(h['reason'])} · {h['status']} by {h['by']}"
                                 + (f": “{h['answer']}”" if h.get("answer") else "")), None
            return (_NAMES[h["customer"]], h["message"], meta, buttons)
        people = _section("Handed to a person", [handed(h) for h in reversed(s.handoffs)])
        if agent == "collection":
            def state(i):
                if s.reminders_paused(i["ref"], s.today):
                    return f"reminders paused until {s.paused[i['ref']] or 'solved'}"
                sent = s.reminders_sent.get(i["ref"])
                return f"last reminder: {R.STAGE_NAMES[sent['stage']].lower()}, {sent['on']}" if sent else "no reminder yet"

            def overdue(i):
                d = s.days_overdue(i)
                return f"{d} days overdue" if d > 0 else "due today" if d == 0 else f"due in {-d} days"

            def buyer(cid):
                c = s.customer(cid)
                return (f"{_NAMES[cid]} · {c.get('buyer_type', 'dealer')}, {s.credit_days(cid)} days credit"
                        + (" · key account" if c.get("key_account") else ""))
            ok = s.ladder_approval
            ladder = [(t, " · ".join(f"{R.STAGE_NAMES[k]} {v:+d}" for k, v in days.items()),
                       "days from the due date") for t, days in s.ladders.items()]
            return [
                _section(f"Collections numbers ({nice_date(s.today)})", M.rows(s, s.today)),
                _section("Promises", [(" ".join(p["refs"]), ", ".join(map(_money, p["parts"])),
                                       f"{_NAMES[p['customer']]} · {p.get('status', 'open')}") for p in s.promises]),
                _section("Says it is paid", [(" ".join(p["refs"]), f"Reference: {p['reference'] or 'not given yet'}", _NAMES[p["customer"]]) for p in s.payment_claims]),
                _section("Dispute cases", [(f"{d['id']} {' '.join(d['refs'])}", d["message"],
                                            f"{_NAMES[d['customer']]} · assigned to {d['assigned_to']} · "
                                            + (f"resolved by {d['resolved_by']} on {d['resolved_on']}" if d["status"] == "resolved"
                                               else "open: reminders stopped"),
                                            [{"label": "✓ Mark resolved", "action": "resolve", "id": d["id"]}] if d["status"] == "open" else None)
                                           for d in s.disputes]),
                _section("Sales heads-ups", [(" ".join(n["stages"]), ", ".join(f"{r}: {R.STAGE_NAMES[st].lower()}" for r, st in n["stages"].items()),
                                              f"{_NAMES[n['customer']]} · told {n['to']} on {n['on']}"
                                              + (f" · ON HOLD until {s.sales_holds[n['customer']]['until']}" if s.on_hold(n["customer"], s.today) else ""),
                                              None if s.on_hold(n["customer"], s.today) else
                                              [{"label": f"⏸ Hold {s.sales_hold_days} days", "action": "hold", "id": n["customer"]}])
                                             for n in s.sales_notices]),
                _section("Payment links", [(l["id"], f"{inr(l['amount'])} for {', '.join(l['refs'])}",
                                            f"{_NAMES[l['customer']]} · {l['status']}" + (f" on {l['paid_on']}" if l.get("paid_on") else ""))
                                           for l in reversed(list(s.payment_links.values()))]),
                _section("MSMED notices sent", [(" ".join(n["refs"]), f"Interest {inr(n['interest'])} on {inr(n['principal'])}",
                                                 f"{_NAMES[n['customer']]} · {n['on']}") for n in s.notices]),
                tasks, people,
                _section(f"Open invoices ({s.source})", [(i["ref"], f"{inr(i['amount'])}, due {nice_date(i['due'])} ({overdue(i)}), "
                                            f"{state(i)}" + (" · invoice PDF ✓" if invoice_copy(i["ref"]) else ""), buyer(i["customer"]))
                                           for i in s.open_invoices()],
                         "All paid."),
                _section("Reminder ladder" + (f" (approved by {ok['by']} on {nice_date(ok['on'])})" if ok
                                              else " (NOT approved: no reminders go out)"), ladder),
            ]
        if agent == "order":
            return [
                _section("Complaints", [(" ".join(c["refs"]) or "order not named", ("URGENT: " if c["urgent"] else "") + c["message"], _NAMES[c["customer"]]) for c in s.complaints]),
                _section("Change requests", [(" ".join(c["refs"]), c["details"], _NAMES[c["customer"]]) for c in s.order_changes]),
                tasks, people,
                _section("Orders", [(o["ref"], f"{o['items']}: {o['status']}", f"{_NAMES[o['customer']]} · promised {nice_date(o['promised'])}") for o in s.orders]),
            ]
        return _enquiry_desk(s) + [tasks, people]


def _enquiry_desk(s):
    def row(ref, lead):
        points = sales.score(lead["details"], lead["signals"], s.today)
        meta = [L.STATUSES[lead["status"]], f"score {points} ({sales.label(points)})", lead["owner"] or "no sales person yet",
                " + ".join(lead["sources"])]
        if lead["opted_out"]:
            meta.append("OPTED OUT")
        elif lead["asked_at"]:
            meta.append("waiting for our answer")
        elif lead["followups_sent"]:
            meta.append(f"{lead['followups_sent']} of {len(fd.FOLLOW_UP_DAYS)} follow-ups")
        if lead.get("followup_history"):
            meta.append("followed up " + ", ".join(nice_date(date.fromisoformat(f["at"][:10])).rsplit(" ", 1)[0]
                                                   for f in lead["followup_history"]))
        if lead["documents"]:
            meta.append("sent: " + ", ".join(lead["documents"]))
        buttons = []
        if lead["asked_at"]:
            buttons.append(("☎ We answered", "lead_answered"))
        if lead["status"] not in ("quoted", "ordered", "declined"):
            buttons.append(("📄 Quotation sent", "lead_quoted"))
        if lead["status"] in ("qualified", "quoted"):
            buttons.append(("✓ Ordered", "lead_ordered"))
        if lead["status"] not in ("ordered", "declined"):
            buttons.append(("✕ Declined", "lead_declined"))
        return (_NAMES.get(ref, ref), details_text(lead["details"]) or "Nothing known yet", " · ".join(meta),
                [{"label": label, "action": action, "id": ref} for label, action in buttons])

    rules = fd.LEAD_SCORING
    calls = sorted(s.bookings, key=lambda b: b["at"])
    return [
        _section("From enquiry to order", funnel.rows(s)),
        {**_section("Leads", [row(ref, lead) for ref, lead in s.leads.items()]),
         "links": [{"label": "⬇ Leads (CSV)", "href": "/chat/api/export/leads.csv"},
                   {"label": "⬇ Conversations (CSV)", "href": "/chat/api/export/conversations.csv"}]},
        _section("Calls booked", [(b["with"], sales.nice_time(datetime.fromisoformat(b["at"])), _NAMES.get(b["customer"], b["customer"])) for b in calls]),
        _section("Calls to confirm", [(_NAMES[c["customer"]], c["when"], "") for c in s.callbacks]),
        _section("Rules (backend/fake_data.py)", [
            ("Follow-up", f"after {', '.join(map(str, fd.FOLLOW_UP_DAYS))} days without a reply, cold after {fd.COLD_AFTER_DAYS}", "stops on a reply or STOP"),
            ("Score", f"hot from {rules['hot']}, warm from {rules['warm']}", "details known, buyer type, asked for a price or call, needed soon"),
            ("Documents", ", ".join(d["title"] for d in documents.LIBRARY.values()), "never a price")]),
    ]


# --- billing data from Excel, and invoice PDFs ---------------------------------------------------

def import_billing(files):
    """files: [(name, bytes)]. Checks them; if all is well saves data/billing.json. The caller then resets.
    Returns {"ok", "errors", "warnings", "summary"}. The go-live baseline of an earlier import is kept."""
    result = B.read_files(files, sales.SALES_PEOPLE)
    if result["data"] is None:
        return {"ok": False, **{k: result[k] for k in ("errors", "warnings", "summary")}}
    if BILLING_FILE is None:
        raise ValueError("no place to save the data (BILLING_FILE)")
    old = B.load(BILLING_FILE)
    data = result["data"]
    data["baseline"] = old and old.get("baseline")  # the go-live numbers are saved once (S-088)
    data["warnings"] = result["warnings"]
    B.save(BILLING_FILE, data)
    return {"ok": True, "errors": [], "warnings": result["warnings"], "summary": result["summary"]}


def use_demo_data():
    """Back to the invented data. The imported file is kept as a copy, not deleted."""
    if BILLING_FILE and BILLING_FILE.exists():
        BILLING_FILE.replace(BILLING_FILE.with_name(f"billing.before-demo-{datetime.now():%Y%m%d-%H%M%S}.json"))


def save_invoice_pdf(name, content):
    """An uploaded invoice PDF. Returns (invoice number, how it was matched). ValueError if it fits no invoice."""
    if not content.startswith(b"%PDF-"):
        raise ValueError(f"{name} is not a PDF file")
    with _LOCK:
        refs = [i["ref"] for i in _stores["collection"].invoices]
    ref, how = pdf.invoice_of(name, content, refs)
    if ref is None:
        raise ValueError(f"{name}: {how}")
    INVOICE_DIR.mkdir(parents=True, exist_ok=True)
    (INVOICE_DIR / f"{B.safe_ref(ref)}.pdf").write_bytes(content)
    return ref, how


def billing_status(today):
    """For the Billing data page."""
    with _LOCK:
        s = _stores["collection"]
        s.today = today
        rows = []
        for i in s.invoices:
            left = i["amount"] - i.get("paid", Decimal(0))
            rows.append({"ref": i["ref"], "customer": s.customer(i["customer"])["name"], "date": i["date"].isoformat(),
                         "due": i["due"].isoformat(), "amount": str(i["amount"]), "left": str(left),
                         "days": s.days_overdue(i), "copy": bool(invoice_copy(i["ref"]))})
        return {
            "source": "excel" if _billing else "demo", "file": _billing and _billing["file"],
            "imported_at": _billing and _billing["imported_at"], "warnings": (_billing or {}).get("warnings", []),
            "today": today.isoformat(), "customers": len(s.customers),
            "no_phone": [c["name"] for c in s.customers.values() if not c.get("phone")],
            "invoices": rows, "owed": str(sum((Decimal(r["left"]) for r in rows), Decimal(0))),
            "payments": len(s.receipts),
        }

