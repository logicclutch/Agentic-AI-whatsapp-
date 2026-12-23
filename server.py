"""Runs the chat page on this computer: ./venv/bin/python server.py, then open http://localhost:8081/chat

Needs the packages in requirements.txt. agents.py connects it to backend/. Chats are kept in memory, so a restart clears them,
except leads and their conversations: those are saved in data/leads.json.
There is no login: it answers only on this computer. Do not put it on the internet as it is.
"""
import html
import json
import mimetypes
import os
import queue
import re
import socket
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import agents as A
except ModuleNotFoundError as e:
    sys.exit(f"Package {e.name!r} is missing. Start with: ./venv/bin/python server.py")

from backend.core import billing as B
from backend.core import sharing
from backend.core.connections import BadKey, Connections, Trouble

HERE = Path(__file__).resolve().parent
UPLOADS = HERE / "uploads"
PAGE = [HERE / name for name in ("index.html", "studio.css", "studio.js")]  # the only files the page may load
_ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
PORT = int(_ARGS[0]) if _ARGS else 8081
SHARE = "--share" in sys.argv  # also open on the office Wi-Fi, behind a password (backend/core/sharing.py)
GATE = sharing.Gate(None, set())  # who may open the page: only this computer, unless --share
MAX_FILE = 10 * 1024 * 1024
OUTSIDE = [r for r, v in A.ROLES.items() if v["outside"]]
LOCK = threading.RLock()

PEOPLE = {i: {"id": i, **p} for i, p in enumerate(A.PEOPLE, 1)}
SETTINGS = {a: {"id": a, "enabled": True, "paused": False, "shadow_mode": c.get("shadow", False)} for a, c in A.AGENTS.items()}
MESSAGES, APPROVALS = [], {}  # approval id -> message id
TICKETS = {}  # message id -> the agent's ticket, while its draft waits for approval
def start_shift():
    """The demo clock starts on the demo day (demo data), or today (data imported from Excel)."""
    return timedelta(days=(A.start_date() - datetime.now().date()).days)


STATE = {"run": str(int(time.time())), "shift": start_shift(), "approval": 0, "person": len(PEOPLE)}


OUTBOX = queue.Queue()  # messages to real Telegram chats, delivered one by one
CHATS = {}              # lead -> lock: one message of a chat is answered after the other
POOL = ThreadPoolExecutor(4)
LINKS = None            # the lead sources (IndiaMART, Telegram), set at the start


class Problem(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def check():
    """Clear words for a mistake in agents.py, instead of a page that stays empty."""
    bad = [f"agent id {a!r}: use only a-z, 0-9 and _" for a in A.AGENTS if not re.fullmatch(r"[a-z0-9_]+", a) or a == "all"]
    bad += [f"{p['name']}: the role {p['role']!r} is not in ROLES" for p in A.PEOPLE if p["role"] not in A.ROLES]
    bad += [f"agent {a!r}: the role {r!r} is not in ROLES" for a, c in A.AGENTS.items() for r in c["users"] if r not in A.ROLES]
    bad += [f"SUGGESTIONS: there is no agent {a!r}" for rows in A.SUGGESTIONS.values() for _, a in rows if a not in A.AGENTS]
    if not A.AGENTS or not A.PEOPLE:
        bad.append("add at least one agent and one person")
    if bad:
        sys.exit("Please fix agents.py:\n- " + "\n- ".join(bad))


def now():
    return datetime.now() + STATE["shift"]


A.clock = now  # leads need the time of day, not only the date


def sync_people():
    """Adds the people who came in as new leads to the page (and removes them after a reset)."""
    global PEOPLE
    with LOCK:
        wanted = {p["ref"]: p for p in A.dynamic_people()}
        fixed = len(A.PEOPLE)
        people = {i: p for i, p in PEOPLE.items() if i <= fixed or p["ref"] in wanted}
        have = {p.get("ref") for p in people.values()}
        for ref, p in wanted.items():
            if ref not in have:
                STATE["person"] += 1
                people[STATE["person"]] = {"id": STATE["person"], **p}
        PEOPLE = people  # a new dict: other requests may be reading the old one


def withdraw(tickets):
    """Drafts that are out of date, e.g. a follow-up to a lead who has just answered."""
    with LOCK:
        for mid in [m for m, t in TICKETS.items() if t in tickets]:
            del TICKETS[mid]
            for a in [a for a, m in APPROVALS.items() if m == mid]:
                del APPROVALS[a]
            MESSAGES[mid - 1]["status"] = "rejected"


def version():
    return str(int(max(p.stat().st_mtime for p in PAGE)))


def business():
    ids, roles = list(A.AGENTS), list(A.ROLES)
    return {
        "cards": A.AGENTS, "order": ids, "roles": {r: v["title"] for r, v in A.ROLES.items()},
        "role_colors": {r: v["color"] for r, v in A.ROLES.items()}, "chips": A.SUGGESTIONS,
        "role_agent": {r: next((a for a in ids if r in A.AGENTS[a]["users"]), ids[0]) for r in roles},
        "channel_roles": {"all": sorted(roles, key=lambda r: r not in OUTSIDE), **{a: c["users"] for a, c in A.AGENTS.items()}},
        "people_order": roles, "outside": OUTSIDE, "approvers": [r for r, v in A.ROLES.items() if v["approves"]],
        "presets": [{"name": "All", "agents": ids}],
    }


def setup():
    return {"client": {"id": STATE["run"], "name": A.COMPANY}, "business": business(), "agents": list(SETTINGS.values()),
            "engines": {"model": A.MODEL + (f" (backup: {A.BACKUP.split('/')[-1]})" if A.BACKUP else ""), "speech": A.speech.engine(), "ocr": "off", "whatsapp": "simulated"}}


def view(m):
    p = PEOPLE[m["contact_id"]]
    held = next((a for a, mid in APPROVALS.items() if mid == m["id"]), None)
    return {**{k: v for k, v in m.items() if k not in ("path", "after")}, "media": bool(m["path"]), "approval_id": held,
            "who": {"id": p["id"], "name": p["name"], "role": p["role"]}}


def add(person, direction, agent, body, status="sent", file=None, at=None):
    with LOCK:
        m = {"id": len(MESSAGES) + 1, "contact_id": person["id"], "dir": direction, "agent": agent, "body": body, "status": status,
             "intent": None, "email": False, "at": at or now().isoformat(timespec="seconds"), "media_type": file and file["type"],
             "file": file and file["name"], "path": file and file["path"]}
        MESSAGES.append(m)
        return m


def deliver(agent, person, text, hold=False, file=None, after=None):
    """hold=True: waits for approval even when Shadow mode is off (e.g. a firm reminder to a key account).
    file: a document sent with the text (a statement PDF). after: more documents sent once it goes out (invoice PDFs)."""
    with LOCK:
        s = SETTINGS[agent]
        if s["paused"] or not s["enabled"]:
            return add(person, "out", agent, text, "blocked", file)
        if (s["shadow_mode"] or hold) and person["role"] in OUTSIDE:
            m = add(person, "out", agent, text, "held", file)
            m["after"] = after or []
            STATE["approval"] += 1
            APPROVALS[STATE["approval"]] = m["id"]
            return m
        m = add(person, "out", agent, text, file=file)
        m["after"] = after or []
        return went_out(m)


def went_out(m):
    """The message was sent: the documents that follow it go too (to Telegram as well, after the text)."""
    on_its_way(m)
    for f in m.pop("after", None) or []:
        if Path(f["path"]).is_file():
            on_its_way(add(PEOPLE[m["contact_id"]], "out", m["agent"], f["name"].removesuffix(".pdf"), file=f))
    return m


def on_its_way(m):
    """A sent message to a real Telegram chat also goes there. WhatsApp is only simulated."""
    if A.telegram_chat(PEOPLE[m["contact_id"]].get("ref")):
        OUTBOX.put(m)
    return m


def post_next():
    """Delivers one message to Telegram. If that fails, the page shows it and the owner is told."""
    m = OUTBOX.get()
    person = PEOPLE.get(m["contact_id"])
    chat = person and A.telegram_chat(person.get("ref"))
    if not chat or m not in MESSAGES:  # the demo was reset meanwhile
        return
    try:
        if m.get("path"):
            LINKS.telegram_send_file(chat, m["path"], m["file"], m["body"])
        else:
            LINKS.telegram_send(chat, m["body"])
    except (BadKey, Trouble) as e:
        with LOCK:
            m["status"] = "failed"
            tell("enquiry", [{"to": "Owner", "text": f"*Not delivered* to {person['name']}: Telegram {e}.\nMessage: {m['body']}"}])


def post_all():
    while True:
        try:
            post_next()
        except Exception:
            traceback.print_exc()


def deliver_part(agent, person, part):
    """A draft (it has a ticket) is saved by the agent only when it really goes out."""
    with LOCK:
        m = deliver(agent, person, str(part["text"]), bool(part.get("hold")), part.get("file"), part.get("after"))
        if part.get("ticket"):
            if m["status"] == "sent":
                tell(agent, A.finish(part["ticket"], True))
            elif m["status"] == "held":
                TICKETS[m["id"]] = part["ticket"]
            elif hasattr(A, "forget"):
                A.forget(part["ticket"])
        return m


def tell(agent, parts):
    """Messages to other people: a role (everyone with it) or a person's exact name."""
    for part in parts:
        to = [p for p in PEOPLE.values() if part["to"] in (p["role"], p["name"])]
        if not to:
            raise Problem(500, f"agents.py wrote to {part['to']!r}, but nobody in PEOPLE has that role or name")
        for p in to:
            deliver(agent, p, str(part["text"]))


def seed(chosen):
    sync_people()
    for agent, name, text, *saved in A.opening():
        if agent in chosen:
            direction, at = saved or ("out", None)
            add(next(p for p in PEOPLE.values() if p["name"] == name), direction, agent, text, at=at)


def send(body):
    person = PEOPLE.get(body.get("contact_id"))
    text, file = str(body.get("text") or "").strip(), None
    if person is None:
        raise Problem(404, "person not found")
    if body.get("media_url"):
        path = UPLOADS / Path(str(body["media_url"])).name
        if not path.is_file() or body.get("media_type") not in ("image", "audio", "document"):
            raise Problem(400, "upload the file first")
        file = {"path": str(path), "name": path.name.split("-", 1)[-1], "type": body["media_type"]}
    if not text and not file:
        raise Problem(400, "empty message")
    heard = trouble = None
    if file and file["type"] == "audio":  # before choosing the agent: the words decide who answers
        try:
            heard = A.speech.transcribe(file["path"])
            text = f"{text}\n{heard}".strip()
        except A.speech.SpeechError as e:
            trouble = str(e)
    agent = body.get("agent") if body.get("agent") in A.AGENTS else A.choose(dict(person), text)
    if agent not in A.AGENTS:
        raise Problem(500, f"choose() in agents.py returned {agent!r}, which is not one of your agents")
    with LOCK:
        history = [{"from": "person" if m["dir"] == "in" else "agent", "text": m["body"]} for m in MESSAGES
                   if m["contact_id"] == person["id"] and m["agent"] == agent and m["status"] == "sent"]
        incoming, run = add(person, "in", agent, text, file=file), STATE["run"]
        withdraw(A.incoming(agent, dict(person), text, file))
    if not SETTINGS[agent]["enabled"]:
        return {"agent": agent, "off_agent": agent}
    if SETTINGS[agent]["paused"]:
        return {"agent": agent, "off_agent": None, "note": f"{A.AGENTS[agent]['name']} is paused: nothing was sent."}
    try:
        answer = A.reply(agent, dict(person), text, None if heard else file, history, now().date())
    except Exception as e:
        traceback.print_exc()
        raise Problem(500, f"reply() in agents.py failed: {type(e).__name__}: {e}")
    with LOCK:
        if run != STATE["run"]:  # the demo was reset while the AI was thinking
            return {"agent": agent, "off_agent": None, "note": "The demo was reset, so this answer was dropped."}
        incoming["intent"] = answer.get("intent")
        for part in answer["parts"]:
            if part.get("to"):
                tell(agent, [part])
            else:
                deliver_part(agent, person, part)
    return {"agent": agent, "off_agent": None, "heard": heard,
            "note": f"{trouble} It was passed to the owner." if trouble else answer.get("note")}


def decide(approval_id, body):
    with LOCK:
        who = PEOPLE.get(body.get("as_contact_id"))
        if not who or not A.ROLES[who["role"]]["approves"]:
            raise Problem(403, "this person may not approve")
        if approval_id not in APPROVALS:
            raise Problem(404, "already decided")
        m = MESSAGES[APPROVALS[approval_id] - 1]
        approve, text = bool(body.get("approve")), str(body.get("text") or "").strip()
        edited = approve and text and text != m["body"]
        if m["id"] in TICKETS:
            more = A.finish(TICKETS[m["id"]], approve, text if edited else None)
            del TICKETS[m["id"]]
        else:
            more = []
        del APPROVALS[approval_id]
        m["status"] = "sent" if approve else "rejected"
        if edited:
            m["body"] = text
        if approve:
            went_out(m)
        else:
            m.pop("after", None)
        tell(m["agent"], more)
        return {"status": m["status"], "message": "Rejected, not sent" if not approve else "Edited and sent" if edited else "Approved and sent"}


def job(name):
    """A scheduled job, run now from the button on the desk."""
    found = next((j for j in getattr(A, "JOBS", []) if j["name"] == name), None)
    if found is None:
        raise Problem(404, "unknown job")
    agent = found["agent"]
    if not SETTINGS[agent]["enabled"]:
        raise Problem(400, f"{A.AGENTS[agent]['name']} is off")
    if SETTINGS[agent]["paused"]:
        return {"sent": [], "note": f"{A.AGENTS[agent]['name']} is paused: nothing was sent."}
    answer = A.run_job(name, now().date())
    done = hand_out(agent, answer)
    label = {"sent": "sent", "held": "waiting for approval", "blocked": "not sent"}
    words = [f"{n} {label.get(k, k)}" for k, n in done.items() if n]
    note = answer.get("note") or (f"{found['label']}: " + ", ".join(words) if words else f"{found['label']}: done.")
    return {"sent": [1] * done["sent"], "held": done["held"], "note": note}


AUTO_DONE = set()  # (job, day, run): the daily jobs that already ran on the demo clock


def auto_run():
    """The daily jobs (AUTO_JOBS) run once a day, at AUTO_RUN_AT on the demo clock. Moving the clock a day forward
    makes the next day's run happen within a minute. Returns what it did, for the owner."""
    t = now()
    if not A.fd.AUTO_JOBS or (t.hour, t.minute) < tuple(A.fd.AUTO_RUN_AT):
        return []
    done = []
    for name in A.fd.AUTO_JOBS:
        key = (name, t.date(), STATE["run"])
        found = next((j for j in A.JOBS if j["name"] == name), None)
        if key in AUTO_DONE or not found:
            continue
        AUTO_DONE.add(key)
        if not SETTINGS[found["agent"]]["enabled"] or SETTINGS[found["agent"]]["paused"]:
            continue
        try:
            r = job(name)
        except Exception:
            traceback.print_exc()
            continue
        if r["sent"] or r["held"]:
            done.append((found, r))
    if done:
        lines = [f"• {f['label']}: " + ", ".join(x for x in (f"{len(r['sent'])} sent" if r["sent"] else "",
                                                               f"{r['held']} waiting for your approval" if r["held"] else "") if x)
                 for f, r in done]
        with LOCK:
            tell(done[0][0]["agent"], [{"to": "Owner", "text": f"*Morning run* ({t:%a %d %b}, {t:%H:%M}):\n" + "\n".join(lines)}])
    return done


def auto_loop():
    while True:
        time.sleep(20)
        try:
            auto_run()
        except Exception:
            traceback.print_exc()


def hand_out(agent, answer):
    """Delivers the messages of a job or a new lead. Returns how many to buyers were sent, held or blocked."""
    done = {"sent": 0, "held": 0}
    with LOCK:
        withdraw(answer.get("withdraw") or [])
        sync_people()
        for part in answer["parts"]:
            if "person" in part:
                person = next((p for p in PEOPLE.values() if p["name"] == part["person"]), None)
                if person is None:
                    raise Problem(500, f"agents.py wrote to {part['person']!r}, who is not in PEOPLE")
                m = deliver_part(agent, person, part)
                done[m["status"]] = done.get(m["status"], 0) + 1
            else:
                tell(agent, [part])
    return done


def new_lead(source, body):
    """An enquiry from outside (IndiaMART, website form, email, missed call), as JSON."""
    if not SETTINGS["enquiry"]["enabled"]:
        raise Problem(400, "Enquiry is off")
    several = isinstance(body, dict) and isinstance(body.get("RESPONSE"), list)  # IndiaMART's list of enquiries
    done = []
    for one in body["RESPONSE"] if several else [body]:
        try:
            answer = A.capture(source, one)
        except ValueError as e:
            if not several:
                raise Problem(400, str(e))
            done.append({"lead": None, "note": str(e)})  # one bad enquiry must not stop the others
            continue
        hand_out("enquiry", answer)
        done.append({"lead": answer["lead"], "note": answer["note"]})
    return {"leads": done} if several else done[0]


def take_indiamart(rows):
    """Enquiries from the real IndiaMART account. Returns how many were not in the list yet."""
    return sum(bool(x["lead"]) for x in new_lead("indiamart", {"RESPONSE": rows})["leads"])


def take_telegram(msg):
    """A message to the Telegram bot: a new chat becomes a lead, then the Enquiry agent answers."""
    chat, sender = msg.get("chat") or {}, msg.get("from") or {}
    if chat.get("type") != "private" or sender.get("is_bot"):
        return
    text = str(msg.get("text") or msg.get("caption") or "").strip()[:2000]
    start, ref = re.match(r"/start\b", text), A.telegram_lead(chat["id"])
    if ref is None:
        name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x)
        answer = A.capture("telegram", {"chat": chat["id"], "name": name, "message": text or "[sent a photo or file]",
                                        "answer_next": bool(text) and not start})
        hand_out("enquiry", answer)
        ref = answer["lead"]
        if start or not text:  # they got the standard first message
            return
    elif start:
        return
    person = next(p for p in PEOPLE.values() if p.get("ref") == ref)
    if not text:
        with LOCK:
            add(person, "in", "enquiry", "[sent a photo or file on Telegram]")
            withdraw(A.incoming("enquiry", dict(person), "[sent a photo or file on Telegram]", None))
            tell("enquiry", [{"to": "Owner", "text": f"*{person['name']}* sent a photo or file on Telegram. The agent reads text only: "
                                                     "please contact them."}])
        return
    POOL.submit(answer_telegram, person, text)


def answer_telegram(person, text):
    with CHATS.setdefault(person["ref"], threading.Lock()):
        try:
            send({"contact_id": person["id"], "text": text, "agent": "enquiry"})
        except Exception as e:
            traceback.print_exc()
            with LOCK:
                tell("enquiry", [{"to": "Owner", "text": f"*{person['name']}* wrote on Telegram, but the agent could not answer "
                                                         f"({type(e).__name__}).\nThey wrote: {text}"}])


def sources():
    """The Lead sources page: connections (without their keys) and every lead with the app it came from."""
    ids = {p["ref"]: i for i, p in PEOPLE.items() if p.get("ref")}
    return {"on": SETTINGS["enquiry"]["enabled"], "paused": SETTINGS["enquiry"]["paused"], "names": A.C.SOURCES,
            "sales": A.sales.SALES_PEOPLE, "cards": {s: LINKS.view(s) for s in LINKS.data},
            "leads": [{**x, "person": ids.get(x["ref"])} for x in A.lead_list()]}


def change_source(source, action, body):
    try:
        if action == "check" and source == "indiamart":
            if not SETTINGS["enquiry"]["enabled"]:
                raise ValueError("Enquiry is off: turn it on with Change agents")
            note = LINKS.check_indiamart()
        elif action == "disconnect" and source in ("indiamart", "telegram"):
            LINKS.disconnect(source)
            note = f"{A.C.SOURCES[source]} is disconnected and the key is deleted. The leads stay."
        elif action == "save":
            if body.get("owner") and body["owner"] not in A.sales.SALES_PEOPLE:
                raise ValueError("this person is not in sales")
            note = "Saved."
            if body.get("key") and source in ("indiamart", "telegram"):
                if not SETTINGS["enquiry"]["enabled"]:
                    raise ValueError("Enquiry is off: turn it on with Change agents")
                before = LINKS.owner(source)
                LINKS.set_owner(source, body.get("owner") or None)  # first: connecting already brings leads
                try:
                    note = LINKS.connect(source, body["key"])
                except ValueError:
                    LINKS.set_owner(source, before)
                    raise
            else:
                LINKS.set_owner(source, body.get("owner") or None)
        else:
            raise Problem(404, "not found")
    except ValueError as e:
        raise Problem(400, str(e))
    return {"note": note}


FORM_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Enquiry: {business}</title><style>body{{font:16px system-ui;max-width:460px;margin:32px auto;padding:0 16px;color:#111}}
label{{display:block;margin:12px 0 0;font-size:14px;color:#444}}input,textarea{{font:inherit;width:100%;box-sizing:border-box;padding:9px 10px;
border:1px solid #ccc;border-radius:8px;margin-top:4px}}button{{font:inherit;font-weight:600;background:#4f46e5;color:#fff;border:0;border-radius:8px;
padding:12px 18px;width:100%;margin-top:18px;cursor:pointer}}.bad{{color:#b91c1c}}.ok{{color:#15803d;font-weight:700}}</style></head><body>
<h1>{business}</h1>{body}</body></html>"""
FORM_FIELDS = [("name", "Your name", "text", True), ("phone", "Mobile number", "tel", True), ("email", "Email", "email", False),
               ("company", "Company", "text", False), ("city", "Delivery city", "text", False),
               ("product", "What do you need?", "text", True), ("quantity", "Quantity", "text", False)]


def form_page(filled=None, problem=None, done=False):
    if done:
        body = '<p class="ok">✓ Thank you! Our team will contact you shortly.</p><p><a href="/form">Send another enquiry</a></p>'
    else:
        old = {k: html.escape((filled or {}).get(k, "")) for k in [f[0] for f in FORM_FIELDS] + ["message"]}
        body = (f'<p class="bad">{html.escape(problem)}</p>' if problem else "") + '<form method="post">' + "".join(
            f'<label>{label}{" *" if need else ""}<input name="{k}" type="{kind}" value="{old[k]}" maxlength="120"{" required" if need else ""}></label>'
            for k, label, kind, need in FORM_FIELDS) + (
            f'<label>Message<textarea name="message" rows="3" maxlength="1000">{old["message"]}</textarea></label><button>Send enquiry</button></form>')
    return FORM_PAGE.format(business=html.escape(A.COMPANY), body=body).encode()


def take_form(data):
    filled = {k: v[0] for k, v in parse_qs(data.decode("utf-8", "replace")).items()}
    try:
        if not A.C.clean_phone(filled.get("phone")):
            raise Problem(400, "Please check the mobile number: it needs 10 digits.")
        new_lead("website", filled)
    except Problem as e:
        return form_page(filled, str(e))
    return form_page(done=True)


def press(body):
    """A button on a desk item (resolve a case, hold reminders). Customers and leads may not press them."""
    who = PEOPLE.get(body.get("as_contact_id"))
    if not who or who["role"] in OUTSIDE:
        who = next(p for p in PEOPLE.values() if A.ROLES[p["role"]]["approves"])
    try:
        answer = A.act(str(body.get("action")), str(body.get("id")), who["name"], body.get("text"))
    except (KeyError, ValueError) as e:
        raise Problem(400, str(e).strip("'"))
    with LOCK:
        withdraw(answer.get("withdraw") or [])
        agent = answer.get("agent", "collection")
        for part in answer["parts"]:
            if "person" in part:  # a person's own reply to a customer or lead: their words, sent as they are
                person = next(p for p in PEOPLE.values() if p["name"] == part["person"])
                m = add(person, "out", agent, str(part["text"]))
                m["by"] = who["name"]
                on_its_way(m)
            else:
                tell(agent, [part])
    return {"note": answer["note"]}


PAY_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pay {business}</title><style>body{{font:16px system-ui;max-width:420px;margin:40px auto;padding:0 16px;color:#111}}
.card{{border:1px solid #ddd;border-radius:12px;padding:20px}}.amt{{font-size:32px;font-weight:700;margin:8px 0}}
button{{font:inherit;background:#0d9488;color:#fff;border:0;border-radius:8px;padding:12px 18px;width:100%;cursor:pointer}}
.muted{{color:#666;font-size:13px}}.ok{{color:#0d9488;font-weight:700}}</style></head><body><div class="card">
<div class="muted">Payment to</div><b>{business}</b><div class="amt">{amount}</div>
<div class="muted">{buyer} · {refs}</div><p>{body}</p></div>
<p class="muted">Demo payment page: no real money moves, and no card or bank details are asked for.</p></body></html>"""


def pay_page(link_id, paid=False, problem=None):
    link = A.payment_link(link_id)
    if link is None:
        raise Problem(404, "no such payment link")
    if problem:
        body = f"<b>{html.escape(problem)}</b>"
    elif link["status"] == "paid":
        body = f'<span class="ok">✓ Paid on {html.escape(link["paid_on"])}. Thank you!</span>'
    else:
        body = '<form method="post"><button>Pay now (demo)</button></form>'
    from backend.core.formatting import inr
    return PAY_PAGE.format(business=html.escape(link["business"]), amount=inr(link["amount"]), buyer=html.escape(link["buyer"]),
                           refs=html.escape(", ".join(link["refs"])), body=body).encode()


def pay(link_id):
    try:
        answer = A.pay(link_id, now().date())
    except KeyError:
        raise Problem(404, "no such payment link")
    except ValueError as e:
        return pay_page(link_id, problem=str(e))
    with LOCK:
        tell("collection", answer["parts"])
    return pay_page(link_id)


def doc_page(doc_id):
    """A catalogue or spec sheet as a PDF (the demo one, or a link to the business's own file)."""
    if doc_id not in A.documents.LIBRARY:
        raise Problem(404, "no such document")
    return A.documents.pdf_of(doc_id)


def waiting(agent=None, person_id=None):
    rows = [(a, MESSAGES[mid - 1]) for a, mid in APPROVALS.items()]
    return {"title": "Waiting for approval", "empty": "Nothing waiting.", "items": [
        {"ref": f"MSG-{m['id']}", "title": m["body"][:220], "approval_id": a, "tone": None,
         "meta": f"{A.AGENTS[m['agent']]['name']} → {PEOPLE[m['contact_id']]['name']}"}
        for a, m in rows if agent in (None, m["agent"]) and person_id in (None, m["contact_id"])]}


def desk(name, person_id=None):
    jobs = [j for j in getattr(A, "JOBS", []) if SETTINGS[j["agent"]]["enabled"] and name in ("all", j["agent"])]
    d = {"clock": now().isoformat(), "jobs": jobs, "business": business(), "settings": None, "sections": [waiting()]}
    if person_id is not None:
        d["sections"] = [waiting(person_id=person_id)]
    elif name == "all":
        d["counts"] = {a: f"{sum(m['agent'] == a for m in MESSAGES)} messages" for a in A.AGENTS}
    elif name in A.AGENTS:
        d["settings"] = SETTINGS[name]
        d["sections"] = [waiting(agent=name), *({"empty": "Nothing here.", "items": [], **s} for s in A.desk(name, now().date()) or [])]
    else:
        raise Problem(404, "unknown agent")
    return d


def save_setup(body):
    chosen = body.get("agents") or []
    if not chosen or set(chosen) - set(A.AGENTS):
        raise Problem(400, "choose at least one agent")
    with LOCK:
        if body.get("reset"):
            MESSAGES.clear()
            APPROVALS.clear()
            TICKETS.clear()
            STATE.update(run=uuid.uuid4().hex[:10], shift=start_shift())
            A.reset()
            seed(chosen)
        for a, s in SETTINGS.items():
            s["enabled"] = a in chosen
            s["paused"] = s["paused"] and not s["enabled"]
            s["shadow_mode"] = bool((body.get("shadow") or {}).get(a, s["shadow_mode"]))
        return setup()


def change(key, body, value):
    if body.get("agent") not in SETTINGS:
        raise Problem(404, "unknown agent")
    SETTINGS[body["agent"]][key] = bool(value)
    return {"ok": True}


def move_clock(body):
    STATE["shift"] = STATE["shift"] + timedelta(minutes=float(body["minutes"])) if body.get("minutes") else start_shift()
    return {"clock": now().isoformat()}


def files_of(content_type, data):
    """The files of a form upload: [(safe name, bytes)]."""
    form = BytesParser(policy=email_policy).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + data)
    parts = [p for p in form.iter_parts() if p.get_filename()] if form.is_multipart() else []
    if not parts:
        raise Problem(400, "no file")
    out = []
    for part in parts:
        content = part.get_payload(decode=True) or b""
        if len(content) > MAX_FILE:
            raise Problem(413, "file is larger than 10 MB")
        out.append((re.sub(r"[^A-Za-z0-9._]+", "_", part.get_filename())[-80:], content))
    return out


def restart(chosen=None):
    """Fresh chats on new data (an Excel import). Leads and their conversations stay."""
    with LOCK:
        chosen = chosen or [a for a, s in SETTINGS.items() if s["enabled"]]
        MESSAGES.clear()
        APPROVALS.clear()
        TICKETS.clear()
        A.reset(keep_leads=True)
        STATE.update(run=uuid.uuid4().hex[:10], shift=start_shift())
        seed(chosen)


def import_billing(content_type, data):
    return import_files(files_of(content_type, data))


def invoice_pdfs(content_type, data):
    saved, problems = [], []
    for name, content in files_of(content_type, data):
        try:
            ref, how = A.save_invoice_pdf(name, content)
            saved.append(f"{name} → {ref} (by its {how})")
        except ValueError as e:
            problems.append(str(e))
    return {"saved": saved, "problems": problems}


def use_demo():
    with LOCK:
        A.use_demo_data()
        restart()
    return {"note": "Back to the demo data. Your imported file is kept as a copy in the data folder."}


def upload(content_type, data):
    name, content = files_of(content_type, data)[0]
    UPLOADS.mkdir(exist_ok=True)
    path = UPLOADS / f"{uuid.uuid4().hex[:8]}-{name}"
    path.write_bytes(content)
    return {"media_url": path.name, "name": name}


def import_files(files):
    with LOCK:
        result = A.import_billing(files)
        if result["ok"]:
            restart()
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, data, code=200, kind="application/json", extra=()):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in (("content-type", kind), ("content-length", str(len(raw))), ("cache-control", "no-cache"),
                     ("x-content-type-options", "nosniff"), *extra):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def handle_safely(self, work):
        try:
            if not GATE.host_ok(self.headers.get("host")):
                raise Problem(403, "open this page as localhost")
            url = urlparse(self.path)
            if url.path == "/login":
                return self.login()
            if not GATE.allowed(self.client_address[0], self.headers.get("cookie")):
                if self.command == "GET" and not url.path.startswith("/chat/api/"):
                    return self.answer(b"", 302, extra=[("location", "/login")])
                raise Problem(401, "Please sign in again: reload the page")
            work(url)
        except Problem as e:
            self.answer({"detail": str(e)}, e.code)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.answer({"detail": f"{type(e).__name__}: {e}"}, 500)

    def do_GET(self):
        self.handle_safely(self.get)

    def login(self):
        """The password page for colleagues (only with --share)."""
        if GATE.secret is None:
            return self.answer(b"", 302, extra=[("location", "/chat")])
        if self.command == "GET":
            return self.answer(sharing.login_page(A.COMPANY), kind="text/html; charset=utf-8")
        size = min(int(self.headers.get("content-length") or 0), 4096)
        typed = parse_qs(self.rfile.read(size).decode("utf-8", "replace")).get("password", [""])[0]
        try:
            token = GATE.login(self.client_address[0], typed)
        except ValueError as e:
            return self.answer(sharing.login_page(A.COMPANY, str(e)), 429, kind="text/html; charset=utf-8")
        if token is None:
            return self.answer(sharing.login_page(A.COMPANY, "Wrong password."), 401, kind="text/html; charset=utf-8")
        self.answer(b"", 303, extra=[("location", "/chat"), ("set-cookie", GATE.cookie(token))])

    def do_POST(self):
        self.handle_safely(self.post)

    def get(self, url):
        path, q = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        if path == "/":
            return self.answer(b"", 302, extra=[("location", "/chat")])
        if path == "/chat":
            return self.answer((HERE / "index.html").read_text("utf-8").replace("{{version}}", version()).encode(), kind="text/html; charset=utf-8")
        if path in ("/chat/static/studio.js", "/chat/static/studio.css"):
            kind = "text/javascript" if path.endswith("js") else "text/css"
            return self.answer((HERE / path.rsplit("/", 1)[1]).read_bytes(), kind=kind + "; charset=utf-8")
        if path.startswith("/chat/api/media/"):
            return self.media(path.rsplit("/", 1)[1])
        if re.fullmatch(r"/pay/plink_[0-9a-f]+", path):
            return self.answer(pay_page(path.rsplit("/", 1)[1]), kind="text/html; charset=utf-8")
        if re.fullmatch(r"/docs/[a-z0-9-]+(\.pdf)?", path):
            doc_id = path.rsplit("/", 1)[1].removesuffix(".pdf")
            own = A.fd.DOCUMENT_URLS.get(doc_id)
            if own:
                return self.answer(b"", 302, extra=[("location", own)])
            return self.answer(doc_page(doc_id), kind="application/pdf",
                               extra=[("content-disposition", f'inline; filename="{doc_id}.pdf"')])
        if path == "/form":
            return self.answer(form_page(), kind="text/html; charset=utf-8")
        if path == "/chat/api/billing/sample.xlsx":
            return self.answer(B.sample(), kind="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               extra=[("content-disposition", 'attachment; filename="billing-sample.xlsx"')])
        if path.startswith("/chat/api/billing/invoice/"):
            found = A.invoice_copy(path.rsplit("/", 1)[1])
            if not found:
                raise Problem(404, "no PDF for this invoice")
            return self.answer(found.read_bytes(), kind="application/pdf")
        if path in ("/chat/api/export/leads.csv", "/chat/api/export/conversations.csv"):
            name = path.rsplit("/", 1)[1]
            return self.answer(A.export(name[:-4]), kind="text/csv; charset=utf-8",
                               extra=[("content-disposition", f'attachment; filename="{name}"')])
        with LOCK:
            return self.answer(self.read(path, q))

    def read(self, path, q):
        if path == "/chat/api/setup":
            return setup()
        if path == "/chat/api/state":
            return {"client": setup()["client"], "business": business(), "clock": now().isoformat(),
                    "people": [{**p, "opted_out": False} for p in PEOPLE.values()]}
        if path == "/chat/api/sources":
            return sources()
        if path == "/chat/api/billing":
            return A.billing_status(now().date())
        if path == "/chat/api/feed":
            after = int(q.get("after", 0))
            return {"messages": [view(m) for m in MESSAGES if m["id"] > after][-int(q.get("limit", 300)):],
                    "held": sorted(APPROVALS.values()), "company": STATE["run"], "page": version(), "last_id": len(MESSAGES),
                    "failed": [m["id"] for m in MESSAGES if m["status"] == "failed"], "people": max(PEOPLE)}
        if path == "/chat/api/messages":
            want = {int(x) for x in q.get("ids", "").split(",") if x.isdigit()}
            return [view(m) for m in MESSAGES if m["id"] in want]
        if path == "/chat/api/samples":
            return []
        if path.startswith("/chat/api/desk/person/"):
            return desk(None, int(path.rsplit("/", 1)[1]))
        if path.startswith("/chat/api/desk/"):
            return desk(path.rsplit("/", 1)[1])
        raise Problem(404, "not found")

    def media(self, message_id):
        m = MESSAGES[int(message_id) - 1] if message_id.isdigit() and 0 < int(message_id) <= len(MESSAGES) else None
        if not m or not m["path"] or not Path(m["path"]).is_file():
            raise Problem(404, "no file")
        kind = mimetypes.guess_type(m["path"])[0] or "application/octet-stream"
        safe = kind == "application/pdf" or kind.startswith(("audio/", "video/")) or kind in ("image/png", "image/jpeg", "image/gif", "image/webp")
        self.answer(Path(m["path"]).read_bytes(), kind=kind if safe else "application/octet-stream",
                    extra=[] if safe else [("content-disposition", f'attachment; filename="{m["file"]}"')])

    def post(self, url):
        size, path = int(self.headers.get("content-length") or 0), url.path
        origin = self.headers.get("origin")
        if origin and urlparse(origin).netloc != self.headers.get("host"):
            raise Problem(403, "not from this page")
        if size > MAX_FILE + 100_000:
            self.close_connection = True
            raise Problem(413, "file is larger than 10 MB")
        data = self.rfile.read(size)
        if re.fullmatch(r"/pay/plink_[0-9a-f]+", path):
            return self.answer(pay(path.rsplit("/", 1)[1]), kind="text/html; charset=utf-8")
        if path == "/form":
            return self.answer(take_form(data), kind="text/html; charset=utf-8")
        if path == "/chat/api/upload":
            return self.answer(upload(self.headers.get("content-type") or "", data))
        if path == "/chat/api/billing/import":
            return self.answer(import_billing(self.headers.get("content-type") or "", data))
        if path == "/chat/api/billing/invoices":
            return self.answer(invoice_pdfs(self.headers.get("content-type") or "", data))
        body = json.loads(data or b"{}")
        if path == "/chat/api/setup":
            return self.answer(save_setup(body))
        if path == "/chat/api/send":
            person = PEOPLE.get(body.get("contact_id")) or {}
            if A.telegram_chat(person.get("ref")):
                raise Problem(400, "This is a real person on Telegram: they write from Telegram, not from this page.")
            return self.answer(send(body))
        if path == "/chat/api/pause":
            return self.answer(change("paused", body, body.get("paused")))
        if path == "/chat/api/shadow":
            return self.answer(change("shadow_mode", body, body.get("on")))
        if path == "/chat/api/action":
            return self.answer(press(body))
        if path == "/chat/api/clock":
            return self.answer(move_clock(body))
        if path == "/chat/api/billing/demo":
            return self.answer(use_demo())
        if re.fullmatch(r"/chat/api/sources/[a-z]+/[a-z]+", path):
            source, action = path.split("/")[-2:]
            if source not in LINKS.data:
                raise Problem(404, "not found")
            return self.answer(change_source(source, action, body))
        if re.fullmatch(r"/chat/api/leads/[a-z_]+", path):
            return self.answer(new_lead(path.rsplit("/", 1)[1], body))
        if re.fullmatch(r"/chat/api/jobs/[a-z0-9_]+", path):
            return self.answer(job(path.rsplit("/", 1)[1]))
        if re.fullmatch(r"/chat/api/approvals/\d+", path):
            return self.answer(decide(int(path.rsplit("/", 1)[1]), body))
        raise Problem(404, "not found")


if __name__ == "__main__":
    check()
    if A.problem():
        sys.exit(A.problem())
    address = "localhost"
    if SHARE:
        ips = sharing.lan_ips()
        if not ips:
            sys.exit("--share: this computer is not on a network (Wi-Fi). Connect it and try again.")
        name = socket.gethostname().lower()
        GATE = sharing.Gate(sharing.password(Path(os.environ.get("LEADS_FILE") or HERE / "data" / "leads.json").with_name("share.json")), {*ips, name, name.removesuffix(".local") + ".local"}, set(ips))
        address = ips[0]  # payment and catalogue links must open on the colleague's computer too
    if hasattr(A, "payments"):
        A.payments.BASE_URL = f"http://{address}:{PORT}"
    A.documents.BASE_URL = f"http://{address}:{PORT}"
    A.documents.FILE_DIR = Path(os.environ.get("LEADS_FILE") or HERE / "data" / "leads.json").with_name("catalogue")
    A.LEADS_FILE = Path(os.environ.get("LEADS_FILE") or HERE / "data" / "leads.json")
    A.BILLING_FILE = A.LEADS_FILE.with_name("billing.json")
    A.INVOICE_DIR = A.LEADS_FILE.with_name("invoices")
    A.STATEMENT_DIR = A.LEADS_FILE.with_name("statements")
    LINKS = Connections(A.LEADS_FILE.with_name("connections.json"), take_indiamart, take_telegram, lambda: SETTINGS["enquiry"]["enabled"])
    A.SOURCE_OWNER = LINKS.owner
    A.reset(keep_leads=True)
    seed(A.AGENTS)
    try:
        server = ThreadingHTTPServer(("0.0.0.0" if SHARE else "127.0.0.1", PORT), Handler)
    except OSError:
        sys.exit(f"Port {PORT} is already in use. Try: ./venv/bin/python server.py {PORT + 1}")
    LINKS.start()  # only now: a second server on a busy port must not read the same bot
    threading.Thread(target=post_all, daemon=True).start()
    threading.Thread(target=auto_loop, daemon=True).start()
    STATE["shift"] = start_shift()  # imported data: the clock starts today
    print(f"Open http://localhost:{PORT}/chat   (Ctrl+C stops it)", flush=True)
    if SHARE:
        print(f"\nShared on the office Wi-Fi. Send your colleague:\n  Link:     http://{address}:{PORT}/chat\n"
              f"  Password: {GATE.secret}\n(New password: delete data/share.json and start again.)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
