"""Talk to the Collection agent in the terminal - a fake WhatsApp.

You play two people:
  - the CUSTOMER, who got a payment reminder and replies to it
  - the OWNER, who approves, edits or rejects each draft (shadow mode)

Run from the project folder:
    ./venv/bin/python -m backend.chat                  # starts with CUST-01 (Ramesh Traders)
    ./venv/bin/python -m backend.chat --customer CUST-02

Commands while chatting:
    /switch CUST-03   talk as another customer
    /data             show what has been saved (promises, pauses, tasks, hand-offs)
    /log              show the audit log
    /quit             exit
"""

import argparse
import itertools
import json

from langgraph.types import Command

from backend.agents.collection_agents.graph import build_graph
from backend.core.formatting import nice_date
from backend.core.llm import default_model, load_env, make_llm
from backend.core.store import Store

LINE = "-" * 70


def show_customer(store: Store, cid: str) -> None:
    c = store.customer(cid)
    print(f"\n{LINE}\nNow chatting as {c['contact']} of {c['name']} ({cid})")
    print(f"Last message they got:\n  {store.last_outgoing(cid)}\n{LINE}")


def owner_decides(payload: dict) -> dict:
    print(f"\n  [OWNER] The agent wants to send this. AI's summary: {payload['summary']}")
    print(f"  Facts (decided by code): {payload['facts']}")
    print(f"  Draft: {payload['draft']}")
    while True:
        choice = input("  (a)pprove / (e)dit / (r)eject? ").strip().lower()
        if choice in ("a", "approve", ""):
            return {"action": "approve"}
        if choice in ("e", "edit"):
            return {"action": "edit", "text": input("  Your text: ")}
        if choice in ("r", "reject"):
            return {"action": "reject"}


def show_data(store: Store) -> None:
    data = {"promises": store.promises, "payment_claims": store.payment_claims,
            "disputes": store.disputes, "paused_reminders": store.paused,
            "tasks_for_team": store.tasks, "handed_to_person": store.handoffs}
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the Collection agent")
    parser.add_argument("--customer", default="CUST-01")
    parser.add_argument("--model", default=None, help="default: from .env (Groq, NVIDIA or Claude)")
    parser.add_argument("--no-shadow", action="store_true", help="send replies without owner approval")
    args = parser.parse_args()

    load_env()
    model = args.model or default_model()
    store = Store()
    graph = build_graph(make_llm(model), store, shadow_mode=not args.no_shadow)
    ids = itertools.count(1)

    print(f"Collection agent | model: {model} | today: {nice_date(store.today)} | "
          f"shadow mode: {'off' if args.no_shadow else 'on'}")
    print("Customers: " + ", ".join(f"{k} {v['name']}" for k, v in store.customers.items()))
    cid = args.customer
    show_customer(store, cid)

    while True:
        try:
            text = input(f"\n{store.customer(cid)['contact']}: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/quit":
            break
        if text == "/data":
            show_data(store)
            continue
        if text == "/log":
            for a in store.audit:
                print(f"  {a['at']}  {a['customer']}  {a['event']}: {a['detail']}")
            continue
        if text.startswith("/switch"):
            new = text.split(maxsplit=1)[-1].strip().upper()
            if new in store.customers:
                cid = new
                show_customer(store, cid)
            else:
                print("  Unknown customer. Choose from: " + ", ".join(store.customers))
            continue

        # One message = one run of the graph, with its own thread id.
        config = {"configurable": {"thread_id": f"{cid}-{next(ids)}"}}
        print("  ...thinking")
        result = graph.invoke({"customer_id": cid, "message": text}, config)
        if "__interrupt__" in result:
            decision = owner_decides(result["__interrupt__"][0].value)
            result = graph.invoke(Command(resume=decision), config)

        u = result.get("understanding") or {}
        if u:
            print(f"  [agent] understood: {u.get('intent')} (confidence {u.get('confidence')})")
        status = result.get("status")
        if status == "sent":
            print(f"\n{store.business['name']}: {result['reply']}")
        elif status == "no_reply":
            print("  [agent] No reply needed.")
        else:
            print(f"  [agent] Handed to a person: {result.get('handoff_reason')}")
            if result.get("draft"):
                print(f"  (draft was: {result['draft']})")


if __name__ == "__main__":
    main()
