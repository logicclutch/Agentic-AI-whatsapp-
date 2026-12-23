"""Demo catalogue PDFs, scoring of large and urgent orders, follow-up history, the morning run. No AI."""

import sys
from datetime import date, datetime, timedelta

import pytest

from backend import fake_data as fd
from backend.agents.enquiry_agents import documents, sales
from backend.core import leads as L
from backend.core import pdf

D9 = date(2026, 12, 9)


def test_every_document_is_a_pdf_without_prices():
    for doc_id in documents.LIBRARY:
        data = documents.pdf_of(doc_id)
        text = pdf.text_of(data)
        assert data.startswith(b"%PDF") and "Rs." not in text and "price" not in text.lower().replace("prices and stock", "")
    assert "IS 15778" in pdf.text_of(documents.pdf_of("cpvc-pipes"))
    assert all(s["title"] in pdf.text_of(documents.pdf_of("catalogue")) for s in fd.PRODUCT_SHEETS.values())


def test_demo_pdfs_go_as_files_and_own_documents_as_links(tmp_path, monkeypatch):
    docs = [documents.LIBRARY["cpvc-pipes"], documents.LIBRARY["catalogue"]]
    monkeypatch.setattr(documents, "FILE_DIR", tmp_path)
    assert "attached to this message as files" in documents.links_text(docs)
    files = documents.files(docs)
    assert [f["name"] for f in files] == ["CPVC pipes spec sheet.pdf", "Full catalogue.pdf"] and all(
        open(f["path"], "rb").read(4) == b"%PDF" for f in files)
    monkeypatch.setitem(fd.DOCUMENT_URLS, "catalogue", "https://example.com/our-catalogue.pdf")
    assert "https://example.com/our-catalogue.pdf" in documents.links_text(docs) and len(documents.files(docs)) == 1


@pytest.mark.parametrize("quantity, large", [("500 pcs", True), ("10 kg", False), ("5,000 kg", True), ("2 ton", True),
                                             ("200 pcs of 4 inch", False), ("1.5k m", True), ("10 tanks", True), ("", False)])
def test_large_orders(quantity, large):
    assert sales.is_large(quantity) is large


def test_large_and_urgent_orders_score_more():
    base = {"products": "PVC pipes", "city": "Pune"}
    small = sales.score({**base, "quantity": "10 pcs"}, [], D9)
    big = sales.score({**base, "quantity": "5000 pcs"}, [], D9)
    assert big - small == fd.LEAD_SCORING["large_order"]
    soon = sales.score({**base, "required_by": "Fri 25 Dec 2026"}, [], D9)    # 16 days: soon
    urgent = sales.score({**base, "required_by": "Sat 12 Dec 2026"}, [], D9)  # 3 days: soon and urgent
    assert urgent - soon == fd.LEAD_SCORING["urgent"]


def test_follow_up_history_is_kept_after_they_reply():
    lead = L.new_lead("Amit", "IndiaMART", phone="+919800000011", at=datetime(2026, 12, 9, 10))
    L.sent(lead, "first follow-up", datetime(2026, 12, 10, 9, 30), "followup", 1)
    L.sent(lead, "second follow-up", datetime(2026, 12, 12, 9, 30), "followup", 2)
    L.received(lead, "haan bhai, bolo", datetime(2026, 12, 12, 11))
    assert lead["followups_sent"] == 0 and [f["number"] for f in lead["followup_history"]] == [1, 2]

    class S:
        leads, bookings = {"LEAD-01": lead}, []
    csv = L.leads_csv(S, lambda d: 0).decode("utf-8-sig")
    assert "#1 2026-12-10, #2 2026-12-12" in csv
    assert "Us (follow-up 2)" in L.conversations_csv(S).decode("utf-8-sig")


@pytest.fixture
def page(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["server.py"])
    import agents
    import server
    from backend.tests.test_collection_graph import FakeLLM, understood

    monkeypatch.setattr(agents, "make_llm", lambda model: FakeLLM(understood("other"), "ok"))
    monkeypatch.setattr(documents, "FILE_DIR", tmp_path / "catalogue")
    server.save_setup({"agents": list(agents.AGENTS), "reset": True, "shadow": {a: True for a in agents.AGENTS}})
    for st in server.SETTINGS.values():
        st["paused"] = False
    return server, agents


def at(server, day, hour, minute=0):
    """Puts the demo clock at this day and time."""
    server.STATE["shift"] = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute) - datetime.now()


def test_morning_run_once_a_day_after_the_set_time(page):
    server, agents = page
    at(server, D9 + timedelta(days=1), 8)
    assert server.auto_run() == []                                 # before 9:30: nothing
    at(server, D9 + timedelta(days=1), 10)
    done = server.auto_run()
    assert {f["name"] for f, _ in done} >= {"reminders"}            # Collection reminders and lead follow-ups
    owner = [m for m in server.MESSAGES if m["body"].startswith("*Morning run*")]
    assert owner and "waiting for your approval" in owner[-1]["body"]
    before = len(server.MESSAGES)
    assert server.auto_run() == [] and len(server.MESSAGES) == before   # only once a day
    at(server, D9 + timedelta(days=2), 10)
    server.auto_run()                                                # the next day runs again


def test_morning_run_skips_a_paused_agent(page):
    server, agents = page
    for st in server.SETTINGS.values():
        st["paused"] = True
    at(server, D9 + timedelta(days=1), 10)
    assert server.auto_run() == []


def test_catalogue_reply_carries_the_pdf(page, monkeypatch):
    server, agents = page
    from backend.tests.test_order_enquiry_graphs import E
    from backend.tests.test_collection_graph import FakeLLM

    agents._graphs["enquiry"] = agents.build_enquiry(FakeLLM(E("catalogue_request"), "Please find our catalogue attached."),
                                                     agents._stores["enquiry"], shadow_mode=True)
    lead = next(p for p in server.PEOPLE.values() if p.get("ref") == "LEAD-01")
    before = len(server.MESSAGES)
    server.send({"contact_id": lead["id"], "text": "catalogue bhejo", "agent": "enquiry"})
    draft = next(m for m in server.MESSAGES[before:] if m["status"] == "held")
    assert [f["name"] for f in draft["after"]][-1] == "Full catalogue.pdf"
    approval = next(a for a, mid in server.APPROVALS.items() if mid == draft["id"])
    server.decide(approval, {"as_contact_id": 1, "approve": True})
    files = [m for m in server.MESSAGES[before:] if m["file"] and m["contact_id"] == lead["id"]]
    assert files and files[-1]["file"] == "Full catalogue.pdf" and files[-1]["status"] == "sent"


def test_owner_answers_a_handed_over_customer(page):
    server, agents = page
    cust = next(p for p in server.PEOPLE.values() if p["role"] == "customer")
    before = len(server.MESSAGES)
    server.send({"contact_id": cust["id"], "text": "who is this", "agent": "collection"})
    owner_msg = [m for m in server.MESSAGES[before:] if "needs a person" in m["body"]]
    assert owner_msg and "↩ Reply" in owner_msg[-1]["body"]
    desk = {"sections": agents.desk("collection")}
    item = next(i for s in desk["sections"] if s["title"] == "Handed to a person" for i in s["items"])
    reply = next(b for b in item["actions"] if b["action"] == "reply")
    owner = next(p for p in server.PEOPLE.values() if p["name"] == "Owner")
    with pytest.raises(Exception):
        server.press({"action": "reply", "id": reply["id"], "text": "  ", "as_contact_id": owner["id"]})
    server.press({"action": "reply", "id": reply["id"], "text": "Namaste, main Sharma Pipes se Ramesh bol raha hoon.",
                  "as_contact_id": owner["id"]})
    sent = server.MESSAGES[-1]
    assert sent["contact_id"] == cust["id"] and sent["dir"] == "out" and sent["status"] == "sent" and sent["by"] == "Owner"
    item = next(i for s in agents.desk("collection") if s["title"] == "Handed to a person" for i in s["items"])
    assert not item.get("actions") and "answered by Owner" in item["meta"]
    with pytest.raises(Exception):  # only once
        server.press({"action": "reply", "id": reply["id"], "text": "again", "as_contact_id": owner["id"]})
