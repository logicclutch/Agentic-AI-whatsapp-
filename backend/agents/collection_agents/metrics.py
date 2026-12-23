"""Collections numbers for the owner (S-087) and the go-live baseline (S-088). Plain code.

- Overdue over 45 days: money in invoices more than 45 days past their due date.
- DSO (days sales outstanding): money owed / credit sales in the last DSO_DAYS days x DSO_DAYS.
  The usual formula; Tally's "Receivables ageing" gives the same inputs.
- Amount recovered: money received (Tally receipts and payment links) since go-live.
- Promises kept: kept / (kept + broken). Open promises are not counted yet.
"""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from backend import fake_data as fd
from backend.core.formatting import inr, nice_date
from backend.core.store import Store


def snapshot(store: Store, on: date) -> dict:
    """The numbers on one day."""
    open_inv = store.open_invoices()
    owed = sum((i["amount"] for i in open_inv), Decimal(0))
    overdue = [i for i in open_inv if store.days_overdue(i, on) > 0]
    over45 = [i for i in open_inv if store.days_overdue(i, on) > 45]
    since = on - timedelta(days=fd.DSO_DAYS)
    sales = sum((i["amount"] for i in store.invoices if since < i["date"] <= on), Decimal(0))
    dso = (owed / sales * fd.DSO_DAYS).quantize(Decimal(1), ROUND_HALF_UP) if sales else None
    go_live = date.fromisoformat(store.baseline["on"]) if store.baseline else on
    recovered = sum((r["amount"] for r in store.receipts if go_live <= r["on"] <= on), Decimal(0))
    kept = sum(p.get("status") == "kept" for p in store.promises)
    broken = sum(p.get("status") == "broken" for p in store.promises)
    return {
        "on": on.isoformat(),
        "owed": str(owed),
        "overdue": str(sum((i["amount"] for i in overdue), Decimal(0))),
        "over_45": str(sum((i["amount"] for i in over45), Decimal(0))),
        "over_45_invoices": [i["ref"] for i in over45],
        "dso": int(dso) if dso is not None else None,
        "recovered": str(recovered),
        "promises_kept": kept, "promises_broken": broken,
        "promises_open": sum(p.get("status") == "open" for p in store.promises),
        "open_cases": sum(d.get("status") == "open" for d in store.disputes),
    }


def save_baseline(store: Store, on: date) -> dict:
    """Saved once, on the go-live day: the numbers later months are compared with."""
    store.baseline = snapshot(store, on)
    store.log("-", "baseline saved", store.baseline)
    return store.baseline


def kept_rate(n: dict) -> str:
    done = n["promises_kept"] + n["promises_broken"]
    return f"{n['promises_kept']} of {done} ({round(100 * n['promises_kept'] / done)}%)" if done else "none due yet"


def rows(store: Store, on: date) -> list[tuple[str, str, str]]:
    """For the dashboard: (name, now, baseline)."""
    n, b = snapshot(store, on), store.baseline
    def was(key, money=True):
        if not b:
            return ""
        return f"at go-live: {inr(b[key]) if money else b[key]}"
    return [
        ("Overdue over 45 days", f"{inr(n['over_45'])} ({len(n['over_45_invoices'])} invoices)", was("over_45")),
        ("DSO", f"{n['dso']} days" if n["dso"] is not None else "no sales in the period",
         f"at go-live: {b['dso']} days" if b else ""),
        ("All overdue", inr(n["overdue"]), was("overdue")),
        ("Recovered since go-live", inr(n["recovered"]), ""),
        ("Promises kept", kept_rate(n), f"{n['promises_open']} still open"),
        ("Open dispute cases", str(n["open_cases"]), ""),
    ]


def daily_summary(store: Store, on: date, extra: list[str] = ()) -> str:
    n = snapshot(store, on)
    lines = [f"*Collections summary, {nice_date(on)}*",
             f"• Overdue over 45 days: {inr(n['over_45'])} ({', '.join(n['over_45_invoices']) or 'none'})",
             f"• All overdue: {inr(n['overdue'])} of {inr(n['owed'])} owed",
             f"• DSO: {n['dso']} days" if n["dso"] is not None else "• DSO: no sales in the period",
             f"• Recovered since go-live: {inr(n['recovered'])}",
             f"• Promises kept: {kept_rate(n)}; {n['promises_open']} still open",
             f"• Open dispute cases: {n['open_cases']}", *extra]
    return "\n".join(lines)


def _change(now, then, money=True, lower_is_better=True) -> str:
    if then is None or now is None:
        return "-"
    diff = Decimal(str(now)) - Decimal(str(then))
    if diff == 0:
        return "no change"
    word = "down" if diff < 0 else "up"
    good = (diff < 0) == lower_is_better
    amount = inr(abs(diff)) if money else f"{abs(diff)} days"
    return f"{word} {amount} {'✅' if good else '⚠️'}"


def monthly_report(store: Store, on: date) -> str:
    """Go-live baseline against today."""
    b, n = store.baseline, snapshot(store, on)
    if not b:
        return "No baseline saved yet: it is saved on the go-live day."
    return "\n".join([
        f"*Collections: go-live ({nice_date(date.fromisoformat(b['on']))}) vs today ({nice_date(on)})*",
        f"• Overdue over 45 days: {inr(b['over_45'])} → {inr(n['over_45'])} ({_change(n['over_45'], b['over_45'])})",
        f"• All overdue: {inr(b['overdue'])} → {inr(n['overdue'])} ({_change(n['overdue'], b['overdue'])})",
        f"• DSO: {b['dso']} → {n['dso']} days ({_change(n['dso'], b['dso'], money=False)})",
        f"• Recovered since go-live: {inr(n['recovered'])}",
        f"• Promises kept: {kept_rate(n)}",
    ])
