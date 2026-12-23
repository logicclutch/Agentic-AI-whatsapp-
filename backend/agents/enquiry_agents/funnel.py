"""The funnel from enquiry to order, and how fast we answer (S-136)."""

from backend import fake_data as fd
from backend.core.leads import FUNNEL

NAMES = {"new": "Enquiries", "talking": "Replied to us", "qualified": "Qualified", "quoted": "Quotation sent", "ordered": "Ordered"}


def counts(store) -> dict[str, int]:
    return {step: sum(step in lead["reached"] for lead in store.leads.values()) for step in FUNNEL}


def minutes(value: float) -> str:
    return "under a minute" if value < 1 else f"{value:.0f} min" if value < 120 else f"{value / 60:.0f} hours"


def rows(store) -> list[tuple[str, str, str]]:
    n = counts(store)
    total = n["new"]
    result = [(NAMES[step], str(n[step]), f"{100 * n[step] / total:.0f}% of enquiries" if total and step != "new" else "")
              for step in FUNNEL]
    leads = list(store.leads.values())
    result.append(("Lost", str(sum(x["status"] in ("declined", "cold") for x in leads)),
                   f"{sum(x['status'] == 'declined' for x in leads)} not interested, {sum(x['status'] == 'cold' for x in leads)} gone cold"))
    times = [t for x in leads for t in x["responses"]]
    if times:
        fast = sum(t <= fd.RESPONSE_TARGET_MINUTES for t in times)
        result.append(("Response time", f"{minutes(sum(times) / len(times))} on average",
                       f"{fast} of {len(times)} answers within {fd.RESPONSE_TARGET_MINUTES} min"))
    else:
        result.append(("Response time", "no answers yet", ""))
    result.append(("Waiting for our answer", str(sum(bool(x["asked_at"]) for x in leads)), ""))
    return result
