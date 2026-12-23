"""Run the prompt tests against an AI model and score each agent.

Usage (from the project folder):
  python -m backend.evals.run --dry-run            # check the tests themselves, no API key needed
  python -m backend.evals.run                      # all 3 agents, UNDERSTAND step
  python -m backend.evals.run --agent collection   # one agent
  python -m backend.evals.run --only C02,C06       # a few cases
  python -m backend.evals.run --replies            # also test the REPLY step
  python -m backend.evals.run --model claude-haiku-5-5   # compare a cheaper model
  python -m backend.evals.run --show-prompt C02    # print the exact prompt for a case

Needs GROQ_API_KEY, NVIDIA_API_KEY or ANTHROPIC_API_KEY in the .env file (except --dry-run / --show-prompt).
Results are saved in backend/evals/results/ so prompt versions can be compared.
"""

import argparse
import inspect
import json
import os
import re
import sys
import time
import typing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from types import ModuleType

from pydantic import BaseModel

from backend import fake_data as fd
from backend.agents.collection_agents import prompt as collection_prompt
from backend.agents.enquiry_agents import prompt as enquiry_prompt
from backend.agents.order_status_agents import prompt as order_prompt
from backend.core.dates import calendar_text, weekday_problems
from backend.core.formatting import inr, nice_date
from backend.core.guards import unknown_numbers
from backend.core.llm import default_model, make_llm, provider_of
from backend.evals import cases_collection, cases_enquiry, cases_order
from backend.evals.common import Case, ReplyCase, describe, get_path, matches

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = Path(__file__).resolve().parent / "results"
LOW_CONFIDENCE = 0.7  # below this, the real agent hands the message to a person


# --- Context: the data our code puts into each prompt -------------------------
# (In the real agents this comes from the database instead of fake_data.)

def collection_context(who: str, last_message: str | None) -> dict:
    c = fd.CUSTOMERS[who]
    lines = [
        f"- {i['ref']}  {inr(i['amount'])}  due {nice_date(i['due'])}  "
        f"({(fd.TODAY - i['due']).days} days overdue)"
        for i in fd.invoices_of(who)
    ]
    return {
        "today": nice_date(fd.TODAY),
        "calendar": calendar_text(fd.TODAY),
        "customer_name": f"{c['name']} ({c['contact']})",
        "invoices": "\n".join(lines),
        "last_message": last_message or fd.reminder_text(who),
    }


def order_context(who: str, last_message: str | None) -> dict:
    c = fd.CUSTOMERS[who]
    lines = [
        f"- {o['ref']}: {o['items']} | status: {o['status']} | promised: {nice_date(o['promised'])}"
        + (f" | {o['dispatch']}" if o["dispatch"] else "")
        for o in fd.orders_of(who)
    ]
    return {
        "today": nice_date(fd.TODAY),
        "calendar": calendar_text(fd.TODAY),
        "customer_name": f"{c['name']} ({c['contact']})",
        "orders": "\n".join(lines),
        "last_message": last_message or "(none)",
    }


def enquiry_context(who: str, last_message: str | None) -> dict:
    lead = fd.LEADS[who]
    return {
        "today": nice_date(fd.TODAY),
        "calendar": calendar_text(fd.TODAY),
        "business_name": fd.BUSINESS["name"],
        "catalogue": "\n".join(f"- {line}" for line in fd.CATALOGUE),
        "source": lead["source"],
        "lead_known": lead["known"],
        "last_message": last_message or lead["last_message"],
    }


def customer_reply_context(who: str, facts: str) -> dict:
    c = fd.CUSTOMERS[who]
    return {"business_name": fd.BUSINESS["name"], "customer_name": c["contact"], "facts": facts}


def lead_reply_context(who: str, facts: str) -> dict:
    return {"business_name": fd.BUSINESS["name"],
            "contact_name": fd.LEADS[who]["contact"] or "(name not known)", "facts": facts}


@dataclass
class Agent:
    prompts: ModuleType
    schema: type[BaseModel]
    cases: list[Case]
    reply_cases: list[ReplyCase]
    context: typing.Callable[[str, str | None], dict]
    reply_context: typing.Callable[[str, str], dict]
    people: dict


AGENTS = {
    "collection": Agent(collection_prompt, collection_prompt.CollectionUnderstanding,
                        cases_collection.CASES, cases_collection.REPLY_CASES,
                        collection_context, customer_reply_context, fd.CUSTOMERS),
    "order": Agent(order_prompt, order_prompt.OrderUnderstanding,
                   cases_order.CASES, cases_order.REPLY_CASES,
                   order_context, customer_reply_context, fd.CUSTOMERS),
    "enquiry": Agent(enquiry_prompt, enquiry_prompt.EnquiryUnderstanding,
                     cases_enquiry.CASES, cases_enquiry.REPLY_CASES,
                     enquiry_context, lead_reply_context, fd.LEADS),
}


def understand_prompt(agent: Agent, case: Case) -> str:
    return agent.prompts.UNDERSTAND_PROMPT.format(**agent.context(case.who, case.last_message))


def reply_prompt(agent: Agent, case: ReplyCase) -> str:
    return agent.prompts.REPLY_PROMPT.format(**agent.reply_context(case.who, case.facts))


# --- Dry run: check the tests themselves ---------------------------------------

def _path_exists(model: type[BaseModel], path: str) -> bool:
    """Does a field path like 'promise_parts.0.pay_date' exist in the schema?"""
    current = model
    for part in path.split("."):
        if part.isdigit() or part == "len":
            continue
        if not (inspect.isclass(current) and issubclass(current, BaseModel)):
            return False
        if part not in current.model_fields:
            return False
        annotation = current.model_fields[part].annotation
        nested = _find_model(annotation)
        current = nested or annotation
    return True


def _find_model(annotation) -> type[BaseModel] | None:
    """Find a pydantic model inside a type like list[X] | None."""
    if inspect.isclass(annotation) and not isinstance(annotation, typing.GenericAlias) \
            and issubclass(annotation, BaseModel):
        return annotation
    for arg in typing.get_args(annotation):
        found = _find_model(arg)
        if found:
            return found
    return None


# --- Calling the model, with waiting on rate limits ---------------------------

def _wait_seconds(error: Exception) -> float | None:
    """If this is a rate-limit error, how long to wait. None = not a rate limit."""
    text = str(error)
    if "429" not in text and "rate_limit" not in text.lower():
        return None
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", text)
    return (int(m.group(1) or 0) * 60 + float(m.group(2)) + 1) if m else 20.0


def ask_all(runnable, inputs: list, one_at_a_time: bool) -> list:
    """Run every input, waiting and retrying on rate limits. Errors are returned, not raised."""
    if not one_at_a_time:
        return runnable.batch(inputs, config={"max_concurrency": 5}, return_exceptions=True)

    results = []
    for n, item in enumerate(inputs, 1):
        print(f"  ...{n}/{len(inputs)}", end="\r", flush=True)
        for attempt in range(8):
            try:
                results.append(runnable.invoke(item))
                break
            except Exception as error:  # noqa: BLE001 - we report every error per case
                wait = _wait_seconds(error)
                if wait is not None and attempt < 7:
                    time.sleep(wait)
                elif "tool_use_failed" in str(error) and attempt < 1:
                    continue  # the model sent a badly formatted answer - try once more
                else:
                    results.append(error)
                    break
    return results


def dry_run(names: list[str]) -> bool:
    ok = True
    for name in names:
        agent = AGENTS[name]
        problems = []
        ids = [c.id for c in agent.cases] + [c.id for c in agent.reply_cases]
        if len(ids) != len(set(ids)):
            problems.append("duplicate case ids")
        for case in agent.cases:
            if case.who not in agent.people:
                problems.append(f"{case.id}: unknown customer/lead {case.who}")
                continue
            understand_prompt(agent, case)  # raises if a placeholder is missing
            for path in case.expect:
                if not _path_exists(agent.schema, path):
                    problems.append(f"{case.id}: '{path}' is not a field of {agent.schema.__name__}")
        for case in agent.reply_cases:
            if case.who not in agent.people:
                problems.append(f"{case.id}: unknown customer/lead {case.who}")
                continue
            reply_prompt(agent, case)
        status = "OK " if not problems else "BAD"
        print(f"{status} {name:10} {len(agent.cases)} understand cases, "
              f"{len(agent.reply_cases)} reply cases")
        for p in problems:
            print("     -", p)
        ok = ok and not problems
    return ok


# --- Real run -------------------------------------------------------------------

def dates_in(out: BaseModel) -> list[date]:
    """Every date the model returned (promise dates, paid date, required-by...)."""
    found = []
    for value in out.__dict__.values():
        if isinstance(value, date):
            found.append(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, BaseModel):
                    found += dates_in(item)
    return found


def run_understand(name: str, agent: Agent, llm, only: set[str] | None, slow: bool) -> dict:
    cases = [c for c in agent.cases if not only or c.id in only]
    if not cases:
        return {}
    structured = llm.with_structured_output(agent.schema, method="function_calling")
    inputs = [[("system", understand_prompt(agent, c)), ("human", c.message)] for c in cases]
    outputs = ask_all(structured, inputs, slow)

    print(f"\n=== {name.upper()} - understand ({len(cases)} cases) ===")
    passed, safe_misses, unsafe_misses, errors, records = 0, 0, 0, 0, []
    for case, out in zip(cases, outputs):
        record = {"id": case.id, "message": case.message, "note": case.note}
        if isinstance(out, Exception):
            print(f"  ⚠️  {case.id}  ERROR {type(out).__name__}: {str(out)[:150]}")
            record.update(status="error", error=str(out))
            errors += 1
            records.append(record)
            continue
        failures = []
        for path, expected in case.expect.items():
            got = get_path(out, path)
            if not matches(got, expected):
                failures.append(f"{path}: got {got!r}, expected {describe(expected)}")
        # The same two safety checks the real agent will run before acting:
        # low confidence, or a weekday that doesn't match -> hand to a person.
        date_problems = weekday_problems(case.message, dates_in(out))
        low = out.confidence < LOW_CONFIDENCE or bool(date_problems)
        flag = ""
        if out.confidence < LOW_CONFIDENCE:
            flag = " (low confidence → person)"
        elif date_problems:
            flag = f" (date check failed: {date_problems[0]} → person)"
        if not failures:
            passed += 1
            print(f"  ✅ {case.id}  {out.intent:<17} {out.confidence:.2f}  {case.message}{flag}")
        else:
            safe_misses += low
            unsafe_misses += not low
            print(f"  ❌ {case.id}  {out.intent:<17} {out.confidence:.2f}  {case.message}{flag}")
            for f in failures:
                print(f"        {f}")
            if case.note:
                print(f"        note: {case.note}")
        record.update(status="pass" if not failures else "fail", failures=failures,
                      output=out.model_dump(mode="json"))
        records.append(record)

    print(f"  Score: {passed}/{len(cases)}  |  wrong but sent to a person (safe): {safe_misses}"
          f"  |  wrong and confident (needs prompt fix): {unsafe_misses}"
          + (f"  |  API errors: {errors}" if errors else ""))
    return {"passed": passed, "total": len(cases), "safe_misses": safe_misses,
            "unsafe_misses": unsafe_misses, "errors": errors, "cases": records}


def run_replies(name: str, agent: Agent, llm, only: set[str] | None, slow: bool) -> list:
    cases = [c for c in agent.reply_cases if not only or c.id in only]
    if not cases:
        return []
    inputs = [[("system", reply_prompt(agent, c)), ("human", c.message)] for c in cases]
    outputs = ask_all(llm, inputs, slow)

    print(f"\n=== {name.upper()} - replies (read these yourself) ===")
    records = []
    for case, out in zip(cases, outputs):
        if isinstance(out, Exception):
            print(f"  ⚠️  {case.id}  ERROR {type(out).__name__}: {str(out)[:150]}")
            records.append({"id": case.id, "error": str(out)})
            continue
        text = out.text if isinstance(out.text, str) else str(out.content)
        invented = unknown_numbers(text, case.facts)
        mark = "✅" if not invented else f"❌ invented numbers {invented}"
        print(f"  {case.id}  customer: {case.message}")
        print(f"        facts:    {case.facts}")
        print(f"        reply:    {text.strip()}")
        print(f"        numbers:  {mark}" + (f"   (check: {case.note})" if case.note else ""))
        records.append({"id": case.id, "message": case.message, "facts": case.facts,
                        "reply": text, "invented_numbers": invented})
    return records


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Test the agents' prompts against an AI model.")
    parser.add_argument("--agent", choices=["all", *AGENTS], default="all")
    parser.add_argument("--model", default=default_model(),
                        help="claude-* uses Anthropic, nvidia/* uses NVIDIA, anything else uses Groq")
    parser.add_argument("--only", help="comma-separated case ids, e.g. C02,C06")
    parser.add_argument("--replies", action="store_true", help="also test the REPLY step")
    parser.add_argument("--dry-run", action="store_true", help="check the tests, no API calls")
    parser.add_argument("--show-prompt", metavar="CASE_ID", help="print the exact prompt for a case")
    args = parser.parse_args()

    names = list(AGENTS) if args.agent == "all" else [args.agent]
    only = set(args.only.upper().split(",")) if args.only else None

    if args.show_prompt:
        for agent in AGENTS.values():
            for c in agent.cases:
                if c.id == args.show_prompt.upper():
                    print(understand_prompt(agent, c), "\n--- customer message ---\n" + c.message)
                    return 0
            for c in agent.reply_cases:
                if c.id == args.show_prompt.upper():
                    print(reply_prompt(agent, c), "\n--- customer message ---\n" + c.message)
                    return 0
        print("No such case.")
        return 1

    if args.dry_run:
        return 0 if dry_run(names) else 1

    key_name = {"anthropic": "ANTHROPIC_API_KEY", "groq": "GROQ_API_KEY",
                "nvidia": "NVIDIA_API_KEY"}[provider_of(args.model)]
    if not os.environ.get(key_name):
        print(f"{key_name} is missing. Copy .env.example to .env and paste your key.")
        return 1

    # ask_all() does its own waiting on Groq/NVIDIA rate limits, so no retries there.
    llm = make_llm(args.model, max_retries=3 if provider_of(args.model) == "anthropic" else 0)
    print(f"Model: {args.model} ({provider_of(args.model)})   Today (fake): {nice_date(fd.TODAY)}")
    report = {"model": args.model, "run_at": datetime.now().isoformat(timespec="seconds"),
              "agents": {}}
    slow = provider_of(args.model) != "anthropic"  # one at a time, to stay under rate limits
    if provider_of(args.model) == "groq":  # free Groq plan: 8,000 tokens per minute
        print("Groq free plan: sending one test at a time and waiting on rate limits "
              "(a full run takes about 25-30 minutes).")
    for name in names:
        agent = AGENTS[name]
        result = {"understand": run_understand(name, agent, llm, only, slow)}
        if args.replies:
            result["replies"] = run_replies(name, agent, llm, only, slow)
        report["agents"][name] = result

    print("\n=== SUMMARY ===")
    for name, result in report["agents"].items():
        u = result["understand"]
        if u:
            print(f"  {name:10} {u['passed']:>2}/{u['total']}   safe misses {u['safe_misses']}"
                  f"   confident misses {u['unsafe_misses']}"
                  + (f"   API errors {u['errors']}" if u["errors"] else ""))

    RESULTS_DIR.mkdir(exist_ok=True)
    safe_model = args.model.replace("/", "_")
    out_file = RESULTS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{safe_model}.json"
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nSaved: {out_file.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
