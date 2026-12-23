"""Tests for the Lead sources page: IndiaMART, Telegram and the website form. Nothing goes over the internet."""

import json
import stat
import time

import httpx
import pytest

from backend import fake_data as fd
from backend.agents.enquiry_agents import graph as enquiry
from backend.core import connections as K
from backend.tests.test_collection_graph import FakeLLM
from backend.tests.test_leads import pid
from backend.tests.test_order_enquiry_graphs import E
from backend.tests.test_reminders import page  # noqa: F401 - a fixture

KEY, TOKEN = "abc+def/GHI=1234", "123456789:AAEabcdefghijklmnopqrstuvwxyz12345"


class Net:
    """Plays IndiaMART and Telegram. answers: what to return next, by method name (or "indiamart")."""

    def __init__(self):
        self.calls, self.answers = [], {"getMe": {"ok": True, "result": {"username": "sharma_bot"}},
                                        "getWebhookInfo": {"ok": True, "result": {"url": ""}},
                                        "sendMessage": {"ok": True, "result": {}}}

    def request(self, method, url, **more):
        name = "indiamart" if url == K.INDIAMART_URL else url.rsplit("/", 1)[1]
        self.calls.append((name, more.get("params") or more.get("json")))
        answer = self.answers[name]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json=answer)


@pytest.fixture
def world(page, monkeypatch, tmp_path):  # noqa: F811
    server, agents = page
    net = Net()
    monkeypatch.setattr(K.httpx, "request", net.request)
    links = K.Connections(tmp_path / "connections.json", server.take_indiamart, server.take_telegram)
    monkeypatch.setattr(server, "LINKS", links)
    monkeypatch.setattr(agents, "SOURCE_OWNER", links.owner)

    class Now:  # the pool, without waiting for another thread
        def submit(self, f, *a):
            f(*a)
    monkeypatch.setattr(server, "POOL", Now())
    while not server.OUTBOX.empty():
        server.OUTBOX.get()
    return server, agents, links, net


def leads(agents):
    return agents._stores["enquiry"].leads


def found(*rows):
    return {"CODE": 200, "STATUS": "SUCCESS", "RESPONSE": list(rows)}


def message(text, chat=555, **more):
    return {"chat": {"id": chat, "type": "private"}, "from": {"first_name": "Ravi", "is_bot": False}, "text": text, **more}


def test_indiamart_key_is_checked_saved_and_never_shown(world):
    server, agents, links, net = world
    net.answers["indiamart"] = found(*fd.DEMO_LEADS["indiamart"])
    note = server.change_source("indiamart", "save", {"key": f" {KEY}\n", "owner": "Rohit Jain"})["note"]
    assert "connected" in note and "2" in note
    assert leads(agents)["LEAD-04"]["owner"] == leads(agents)["LEAD-05"]["owner"] == "Rohit Jain"
    assert net.calls[0][1]["glusr_crm_key"] == KEY
    assert stat.S_IMODE(links.path.stat().st_mode) == 0o600 and json.loads(links.path.read_text())["indiamart"]["key"] == KEY
    shown = json.dumps(server.sources())
    assert KEY not in shown and "1234" in shown
    # a restart knows the key; the 5 minute rule still holds
    again = K.Connections(links.path, server.take_indiamart, server.take_telegram)
    assert again.secret("indiamart") == KEY and "every 5 minutes" in again.check_indiamart() and len(net.calls) == 1


def test_indiamart_overlap_does_not_repeat_a_lead(world):
    server, agents, links, net = world
    net.answers["indiamart"] = found(fd.DEMO_LEADS["indiamart"][0])
    links.connect("indiamart", KEY)
    links.data["indiamart"]["next_try"] = 0
    n = len(leads(agents))
    assert links.check_indiamart().startswith("No new") and len(leads(agents)) == n
    first, second = net.calls[0][1], net.calls[1][1]
    assert second["start_time"] < first["end_time"] or second["start_time"][:11] != first["end_time"][:11]
    assert len(first["start_time"]) == len("01-Jan-202209:00:00")


def test_wrong_key_keeps_the_old_one(world):
    server, _, links, net = world
    net.answers["indiamart"] = {"CODE": 204, "RESPONSE": []}
    server.change_source("indiamart", "save", {"key": KEY, "owner": "Rohit Jain"})
    net.answers["indiamart"] = {"CODE": 401, "MESSAGE": "incorrect"}
    with pytest.raises(server.Problem, match="did not accept"):
        server.change_source("indiamart", "save", {"key": "another-wrong-key", "owner": None})
    assert links.secret("indiamart") == KEY and links.owner("indiamart") == "Rohit Jain"


@pytest.mark.parametrize("answer,state,wait", [
    ({"CODE": 401}, "error", 0), ({"CODE": 429}, "wait", K.BLOCKED), ({"CODE": 500}, "wait", K.EVERY),
    (httpx.ConnectError("x"), "wait", K.EVERY)])
def test_indiamart_trouble_is_shown_and_not_hammered(world, answer, state, wait):
    _, _, links, net = world
    net.answers["indiamart"] = {"CODE": 204}
    links.connect("indiamart", KEY)
    end = links.data["indiamart"]["last_end"]
    links.data["indiamart"]["next_try"] = 0
    net.answers["indiamart"] = answer
    links.check_indiamart()
    d = links.data["indiamart"]
    assert d["state"] == state and d["last_end"] == end and KEY not in d["note"]
    assert not wait or abs(d["next_try"] - time.time() - wait) < 5


def test_a_key_without_internet_is_kept_for_later(world):
    server, _, links, net = world
    net.answers["indiamart"] = httpx.ConnectError(f"https://x?glusr_crm_key={KEY}")
    note = server.change_source("indiamart", "save", {"key": KEY})["note"]
    assert "not checked yet" in note and links.secret("indiamart") == KEY and KEY not in note


def test_indiamart_calls_and_names(world):
    server, agents, *_ = world
    server.take_indiamart([{"UNIQUE_QUERY_ID": "7", "QUERY_TYPE": "P", "SENDER_NAME": "IndiaMART Buyer", "SENDER_MOBILE": "+91-9811111111"},
                           {"UNIQUE_QUERY_ID": "8", "SENDER_NAME": "A", "SENDER_MOBILE": "+91-9811111112", "QUERY_MESSAGE": "Hi<br/>need pipes"}])
    a, b = leads(agents)["LEAD-04"], leads(agents)["LEAD-05"]
    assert a["contact"] is None and "called through" in a["log"][0]["text"] and "Hi need pipes" in b["log"][0]["text"]


def test_disconnect_deletes_the_key(world):
    server, _, links, net = world
    net.answers["indiamart"] = {"CODE": 204}
    server.change_source("indiamart", "save", {"key": KEY, "owner": "Rohit Jain"})
    server.change_source("indiamart", "disconnect", {})
    assert KEY not in links.path.read_text() and links.owner("indiamart") == "Rohit Jain" and not links.view("indiamart")["connected"]


def test_telegram_message_becomes_a_lead_and_the_approved_answer_is_sent(world):
    server, agents, links, net = world
    server.change("shadow_mode", {"agent": "enquiry"}, True)
    assert "@sharma_bot" in server.change_source("telegram", "save", {"key": TOKEN, "owner": "Neha Kulkarni"})["note"]
    agents._graphs["enquiry"] = enquiry.build_graph(FakeLLM(E("greeting"), "Hello! Which product do you need?"), agents._stores["enquiry"])
    net.answers["getUpdates"] = {"ok": True, "result": [{"update_id": 9, "message": message("hello")}]}
    links.poll_telegram()
    lead = leads(agents)["LEAD-04"]
    assert lead["sources"] == ["Telegram"] and lead["owner"] == "Neha Kulkarni" and links.data["telegram"]["offset"] == 10
    assert [m["text"] for m in lead["log"]] == ["hello"]                 # once, not twice
    assert server.OUTBOX.empty() and len(server.APPROVALS) == 1          # nothing leaves before the approval
    server.decide(next(iter(server.APPROVALS)), {"as_contact_id": 1, "approve": True})
    server.post_next()
    assert net.calls[-1] == ("sendMessage", {"chat_id": 555, "text": "Hello! Which product do you need?"})
    # the same chat again: the same lead
    links.take_telegram(message("300 pcs"))
    assert len(leads(agents)) == 4 and len(lead["log"]) == 3
    row = next(x for x in server.sources()["leads"] if x["ref"] == "LEAD-04")
    assert row["person"] == pid(server, "LEAD-04") and row["sources"] == ["Telegram"]


def test_telegram_start_gets_the_first_message_and_a_block_is_reported(world):
    server, agents, links, net = world
    links.connect("telegram", TOKEN)
    links.take_telegram(message("/start"))
    m = server.OUTBOX.queue[0]
    assert "thank you for contacting" in m["body"] and m["status"] == "sent"
    net.answers["sendMessage"] = {"ok": False, "error_code": 403}
    server.post_next()
    assert m["status"] == "failed" and "Not delivered" in server.MESSAGES[-1]["body"]
    links.take_telegram(message("/start"))                              # pressing Start twice changes nothing
    assert server.OUTBOX.empty()


def test_telegram_ignores_groups_and_passes_photos_on(world):
    server, agents, links, _ = world
    links.take_telegram({**message("hi"), "chat": {"id": -5, "type": "group"}})
    assert len(leads(agents)) == 3
    links.take_telegram(message("/start"))
    links.take_telegram({k: v for k, v in message("").items() if k != "text"})
    assert "photo or file" in server.MESSAGES[-1]["body"] and server.PEOPLE[server.MESSAGES[-1]["contact_id"]]["name"] == "Owner"


def test_telegram_bot_of_another_system_is_refused(world):
    server, _, links, net = world
    net.answers["getWebhookInfo"] = {"ok": True, "result": {"url": "https://crm.example.com"}}
    with pytest.raises(server.Problem, match="another system"):
        server.change_source("telegram", "save", {"key": TOKEN})
    net.answers["getMe"] = {"ok": False, "error_code": 401}
    with pytest.raises(server.Problem, match="did not accept"):
        server.change_source("telegram", "save", {"key": TOKEN})
    assert not links.secret("telegram")


def test_demo_telegram_lead_is_never_really_sent(world):
    server, agents, *_ = world
    server.job("lead_telegram")
    assert leads(agents)["LEAD-04"]["telegram"] == "demo-1" and server.MESSAGES[-1]["status"] == "sent" and server.OUTBOX.empty()


def test_the_form(world):
    server, agents, *_ = world
    html = server.take_form(b"name=%3Cb%3EAsha&phone=98&product=PVC").decode()
    assert "10 digits" in html and "&lt;b&gt;Asha" in html and len(leads(agents)) == 3
    assert "Thank you" in server.take_form(b"name=Asha&phone=9811111119&product=PVC+pipes&quantity=50").decode()
    assert leads(agents)["LEAD-04"]["sources"] == ["Website form"]


def test_leads_saved_before_telegram_still_load(tmp_path):
    from backend.core import leads as L
    from backend.core.store import Store
    s = Store()
    L.save(tmp_path / "leads.json", s)
    data = json.loads((tmp_path / "leads.json").read_text())
    for lead in data["leads"].values():
        del lead["telegram"]
    (tmp_path / "leads.json").write_text(json.dumps(data))
    assert L.load(tmp_path / "leads.json", s) and s.leads["LEAD-01"]["telegram"] is None
