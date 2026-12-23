"""Scoring, the lead's sales person and call slots (S-133). Plain code: settings are in backend/fake_data.py."""

import re
from datetime import date, datetime, time, timedelta

from backend import fake_data as fd
from backend.core.formatting import nice_date

SALES_PEOPLE = [name for name, job in fd.STAFF.items() if job == "Sales"]


def is_qualified(details: dict) -> bool:
    return all(details.get(k) for k in fd.QUALIFIED_NEEDS)


UNITS = {  # how people write a unit -> the unit in LEAD_SCORING["large_quantity"]
    "pcs": "pcs", "pc": "pcs", "piece": "pcs", "pieces": "pcs", "nos": "pcs", "no": "pcs", "number": "pcs", "unit": "pcs",
    "units": "pcs", "length": "pcs", "lengths": "pcs", "pipe": "pcs", "pipes": "pcs",
    "kg": "kg", "kgs": "kg", "kilo": "kg", "kilos": "kg", "ton": "ton", "tons": "ton", "tonne": "ton", "tonnes": "ton", "mt": "ton",
    "m": "m", "mtr": "m", "mtrs": "m", "meter": "m", "meters": "m", "metre": "m", "metres": "m",
    "l": "l", "ltr": "l", "ltrs": "l", "litre": "l", "litres": "l", "liter": "l", "liters": "l",
    "carton": "carton", "cartons": "carton", "box": "carton", "boxes": "carton", "bundle": "bundle", "bundles": "bundle",
    "tank": "tank", "tanks": "tank",
}


def quantities(text: str) -> list[tuple[float, str]]:
    """ "500 pcs, 2 ton, 1.5k m, 2 lakh litres" -> [(500, "pcs"), (2, "ton"), (1500, "m"), (200000, "l")]. No unit = pcs."""
    found = []
    for n, mult, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(k|lakh|lac)?\b\s*([a-zA-Z]+)?", text or ""):
        value = float(n.replace(",", "")) * {"k": 1000, "lakh": 100000, "lac": 100000}.get(mult.lower(), 1)
        word = (unit or "").lower()
        if word in ("inch", "mm", "x", "ml"):  # a size, not a quantity
            continue
        found.append((value, UNITS.get(word, "pcs")))
    return found


def is_large(quantity: str) -> bool:
    limits = fd.LEAD_SCORING.get("large_quantity", {})
    return any(unit in limits and value >= limits[unit] for value, unit in quantities(quantity))


def score(details: dict, signals, today: date) -> int:
    rules = fd.LEAD_SCORING
    points = sum(p for key, p in rules["details"].items() if details.get(key))
    points += rules["buyer_type"].get(details.get("buyer_type"), 0)
    points += rules["asked_price"] * ("price" in signals) + rules["asked_call"] * ("call" in signals)
    points += rules.get("large_order", 0) * is_large(details.get("quantity") or "")
    try:
        needed = datetime.strptime(details.get("required_by") or "", "%a %d %b %Y").date()
        days = (needed - today).days
        points += rules["needed_soon"] * (0 <= days <= rules["soon_days"])
        points += rules.get("urgent", 0) * (0 <= days <= rules.get("urgent_days", -1))
    except ValueError:  # not known, or not a date
        pass
    return min(points, 100)


def label(points: int) -> str:
    return "hot" if points >= fd.LEAD_SCORING["hot"] else "warm" if points >= fd.LEAD_SCORING["warm"] else "low"


def owner_for(store, who: str) -> str:
    """The lead's sales person. A new lead goes to the one with the fewest leads."""
    lead = store.lead(who)
    if lead["owner"]:
        return lead["owner"]
    if who in store.customers and store.customers[who].get("sales_owner"):
        return store.customers[who]["sales_owner"]
    owners = [x["owner"] for x in store.leads.values()]
    return min(SALES_PEOPLE, key=owners.count)


# --- calls ---------------------------------------------------------------------------

def nice_time(at: datetime) -> str:
    return f"{nice_date(at.date())} at {at.strftime('%-I:%M %p').lower()}"


def asked_time(on: date | None, clock_time: str | None) -> datetime | None:
    """What the AI read, as one date and time. "4 baje" is 4 pm: nobody books a call for 4 am."""
    found = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", clock_time or "")
    if not on or not found or int(found[1]) > 23 or int(found[2]) > 59:
        return None
    hour = int(found[1])
    if hour < fd.CALL_HOURS[0] and hour + 12 < fd.CALL_HOURS[1]:
        hour += 12
    return datetime.combine(on, time(hour, int(found[2])))


def is_free(store, owner: str, at: datetime, who: str) -> bool:
    start, end = (datetime.combine(at.date(), time(h)) for h in fd.CALL_HOURS)
    length = timedelta(minutes=fd.CALL_MINUTES)
    return (at.weekday() in fd.CALL_DAYS and start <= at and at + length <= end
            and at >= store.clock() + timedelta(hours=fd.CALL_NOTICE_HOURS)
            and not any(b["with"] == owner and b["customer"] != who
                        and abs(datetime.fromisoformat(b["at"]) - at) < length for b in store.bookings))


def offers(store, owner: str, who: str, on: date | None = None) -> list[datetime]:
    """Two free times at least 3 hours apart, on the day they asked for if there is one."""
    found: list[datetime] = []
    first = store.clock().date()
    for day in ([on] if on else [first + timedelta(days=i) for i in range(14)]):
        for hour in range(*fd.CALL_HOURS):
            at = datetime.combine(day, time(hour))
            if is_free(store, owner, at, who) and (not found or at - found[-1] >= timedelta(hours=3)):
                found.append(at)
                if len(found) == 2:
                    return found
    return found or (offers(store, owner, who) if on else [])


def offers_text(store, owner: str, who: str, on: date | None = None) -> str:
    times = " or ".join(nice_time(t) for t in offers(store, owner, who, on))
    return f"Offer a call with {owner} from sales: {times}. Ask which time suits."
