"""The flowchart shared by the Order-status and Enquiry agents.

Same steps and same safety rules as the Collection agent:

    understand (AI) -> safety (code) -> decide (code) -> write_reply (AI)
        -> check_reply (code) -> approval (owner, shadow mode) -> send

An agent only supplies what is different: its prompts, its schema, the data it
puts in the prompt, its own safety checks and its `decide` function.
Nothing is saved until the reply is approved and sent.
"""

import re
from datetime import date
from typing import Callable, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel

from backend.core.dates import weekday_problems
from backend.core.guards import script_of, undouble, unknown_numbers, wrong_script
from backend.core.store import Store

LOW_CONFIDENCE = 0.7  # below this, a person reads the message

SCRIPT_RULE = {
    "latin": "\nThe customer wrote in English letters. Write the reply ONLY in English letters "
             "(Roman script), even if it is Hindi or Hinglish. No Devanagari.",
    "devanagari": "\nThe customer wrote in Devanagari. Write the reply in Devanagari.",
}


class State(TypedDict, total=False):
    customer_id: str        # a customer or lead id
    message: str
    understanding: dict
    action: str             # "reply" | "no_reply" | "handoff" | "retry"
    facts: str
    changes: list[dict]
    draft: str
    attempts: int
    reply: str
    handoff_reason: str
    status: str             # "sent" | "no_reply" | "handed_over"


def handoff(reason: str) -> dict:
    return {"action": "handoff", "handoff_reason": reason}


def reply_with(facts: str, changes: list[dict] | None = None) -> dict:
    return {"action": "reply", "facts": facts, "changes": changes or []}


def no_reply() -> dict:
    return {"action": "no_reply", "status": "no_reply", "changes": []}


def task(team: str, text: str) -> dict:
    return {"kind": "task", "team": team, "text": text}


def _text(content) -> str:
    """AI message content can be a string or a list of parts."""
    if isinstance(content, str):
        return content.strip()
    return "".join(p.get("text", "") for p in content if isinstance(p, dict)).strip()


def build_flow(
    llm,
    store: Store,
    *,
    schema: type[BaseModel],
    understand_prompt: Callable[[Store, str], str],
    reply_prompt: Callable[[Store, str, str], str],
    decide: Callable[[Store, str, BaseModel, str], dict],
    person_name: Callable[[Store, str], str],
    dates: Callable[[BaseModel], list[date]] = lambda u: [],
    problems: Callable[[Store, str, BaseModel], list[str]] = lambda store, who, u: [],
    shadow_mode: bool = True,
    checkpointer=None,
):
    understander = llm.with_structured_output(schema, method="function_calling")

    def understand(state: State) -> dict:
        who = state["customer_id"]
        store.log(who, "received", state["message"])
        try:
            out = understander.invoke([("system", understand_prompt(store, who)),
                                       ("human", state["message"])])
        except Exception as e:  # rate limit, bad answer from the model, network...
            return handoff(f"AI could not read the message ({type(e).__name__}: {str(e)[:120]})")
        if out is None:
            return handoff("AI returned nothing")
        data = out.model_dump(mode="json")
        store.log(who, "understood", data)
        return {"understanding": data}

    def safety(state: State) -> dict:
        u = schema.model_validate(state["understanding"])
        found = []
        if u.confidence < LOW_CONFIDENCE:
            found.append(f"AI not sure ({u.confidence:.2f})")
        if u.intent == "other":
            found.append("this agent does not handle this kind of message")
        found += weekday_problems(state["message"], dates(u))
        found += problems(store, state["customer_id"], u)
        return handoff("; ".join(found)) if found else {}

    def decide_step(state: State) -> dict:
        who = state["customer_id"]
        result = decide(store, who, schema.model_validate(state["understanding"]), state["message"])
        store.log(who, "decided", {k: result.get(k) for k in ("action", "facts", "handoff_reason")})
        return result

    def write_reply(state: State) -> dict:
        prompt = reply_prompt(store, state["customer_id"], state["facts"])
        prompt += SCRIPT_RULE[script_of(state["message"])]
        attempts = state.get("attempts", 0) + 1
        if attempts > 1:
            prompt += ("\nYour last draft used the wrong alphabet. Follow the alphabet rule above." if state.get("draft")
                       else "\nYour last draft was empty. Write the message now.")
        try:
            msg = llm.invoke([("system", prompt), ("human", state["message"])])
        except Exception as e:
            return handoff(f"AI could not write the reply ({type(e).__name__})")
        draft = undouble(_text(msg.content))
        for link in re.findall(r"https?://[^\s;,]+[^\s;,.]", state["facts"]):  # never forget a document we promised
            if draft and link not in draft:
                draft += f"\n{link}"
        return {"draft": draft, "attempts": attempts}

    def check_reply(state: State) -> dict:
        draft = state.get("draft", "")
        if not draft:
            if state.get("attempts", 1) < 2:
                return {"action": "retry"}
            return handoff("AI wrote an empty reply")
        invented = unknown_numbers(draft, state["facts"])
        if invented:
            return handoff(f"reply had numbers that are not in the facts: {', '.join(invented)}")
        if wrong_script(state["message"], draft):
            if state.get("attempts", 1) < 2:
                return {"action": "retry"}
            return handoff("reply is in a different alphabet than the customer used")
        return {"action": "reply"}

    def approval(state: State) -> dict:
        # Keep this node free of side effects: LangGraph re-runs it on resume.
        decision = interrupt({
            "customer": person_name(store, state["customer_id"]),
            "message": state["message"],
            "summary": state["understanding"].get("summary"),
            "facts": state["facts"],
            "draft": state["draft"],
        })
        choice = (decision or {}).get("action")
        if choice == "approve":
            return {"reply": state["draft"]}
        if choice == "edit" and (decision.get("text") or "").strip():
            return {"reply": decision["text"].strip()}
        return handoff("owner rejected the draft")

    def send(state: State) -> dict:
        who = state["customer_id"]
        text = state.get("reply") or state["draft"]
        for change in state.get("changes", []):
            store.apply(who, change)
        store.send(who, text)
        return {"reply": text, "status": "sent"}

    def hand_over(state: State) -> dict:
        store.handoff(state["customer_id"], state["message"],
                      state["handoff_reason"], state.get("draft"))
        return {"status": "handed_over"}

    def go(next_step: str):
        return lambda s: "handoff" if s.get("action") == "handoff" else next_step

    g = StateGraph(State)
    for name, fn in [("understand", understand), ("safety", safety), ("decide", decide_step),
                     ("write_reply", write_reply), ("check_reply", check_reply),
                     ("send", send), ("handoff", hand_over)]:
        g.add_node(name, fn)
    after_check = "approval" if shadow_mode else "send"
    if shadow_mode:
        g.add_node("approval", approval)
        g.add_conditional_edges("approval", go("send"), ["send", "handoff"])

    g.add_edge(START, "understand")
    g.add_conditional_edges("understand", go("safety"), ["safety", "handoff"])
    g.add_conditional_edges("safety", go("decide"), ["decide", "handoff"])
    g.add_conditional_edges(
        "decide",
        lambda s: {"handoff": "handoff", "no_reply": END}.get(s.get("action"), "write_reply"),
        ["write_reply", "handoff", END])
    g.add_conditional_edges("write_reply", go("check_reply"), ["check_reply", "handoff"])
    g.add_conditional_edges(
        "check_reply",
        lambda s: {"handoff": "handoff", "retry": "write_reply"}.get(s.get("action"), after_check),
        [after_check, "write_reply", "handoff"])
    g.add_edge("send", END)
    g.add_edge("handoff", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())
