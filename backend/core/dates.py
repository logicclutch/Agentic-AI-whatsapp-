"""Dates: the calendar we give the model, and a check on the dates it returns.

Small models are bad at calendar maths ("Monday" came back as a Saturday or a
Sunday in testing). So code does the maths: we put the next three weeks into
the prompt and the model only looks dates up. Then code checks the answer.
"""

import re
from datetime import date, timedelta

from backend.core.formatting import nice_date


def calendar_text(today: date, days: int = 21) -> str:
    """The next three weeks, one line per day, plus month end and next month."""
    labels = {0: "today, aaj", 1: "tomorrow, kal", 2: "day after tomorrow, parso"}
    lines = []
    for i in range(days):
        d = today + timedelta(days=i)
        label = labels.get(i)
        lines.append(f"- {nice_date(d)}" + (f"  ({label})" if label else ""))

    month_end = (today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    next_month = month_end + timedelta(days=1)
    lines.append(f"- End of this month: {nice_date(month_end)}")
    lines.append(f"- Start of next month: {nice_date(next_month)}")
    return "\n".join(lines)


# Weekday words customers use: English, Roman Hindi and Devanagari.
# Short forms like "mon" are left out on purpose ("mon" is inside "month").
_WEEKDAY_WORDS = {
    0: ["monday", "somvar", "somwar", "सोमवार"],
    1: ["tuesday", "mangalvar", "mangalwar", "मंगलवार"],
    2: ["wednesday", "budhvar", "budhwar", "बुधवार"],
    3: ["thursday", "guruvar", "guruwar", "गुरुवार"],
    4: ["friday", "shukravar", "shukrawar", "शुक्रवार"],
    5: ["saturday", "shanivar", "shaniwar", "शनिवार"],
    6: ["sunday", "ravivar", "raviwar", "itvaar", "इतवार", "रविवार"],
}
_DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def weekdays_mentioned(message: str) -> set[int]:
    text = message.lower()
    found = set()
    for day, words in _WEEKDAY_WORDS.items():
        for word in words:
            if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text):
                found.add(day)
    return found


def weekday_problems(message: str, dates: list[date]) -> list[str]:
    """Each weekday the customer named must match at least one returned date.

    "20k Monday, baaki month end" -> one of the dates must be a Monday.
    An empty list means the dates look right; anything else goes to a person.
    """
    if not dates:
        return []
    problems = []
    for day in sorted(weekdays_mentioned(message)):
        if not any(d.weekday() == day for d in dates):
            got = ", ".join(nice_date(d) for d in dates)
            problems.append(f"customer said {_DAY_NAMES[day]}, but the dates are {got}")
    return problems
