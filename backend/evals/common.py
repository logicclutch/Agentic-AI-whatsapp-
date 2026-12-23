"""Test-case types and the helpers used to check Claude's answers."""

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Case:
    """One customer message and the answer we expect from the UNDERSTAND step.

    expect maps a field path to the expected value:
      "intent": "promise"                   exact value
      "intent": ("promise", "needs_time")   any of these is fine
      "city": has("pune")                   a check function
      "promise_parts.0.pay_date": date(...) index into lists with numbers
      "products.len": 2                     length of a list
    Fields not listed are not checked.
    """

    id: str
    who: str  # customer id or lead id from fake_data
    message: str
    expect: dict[str, Any]
    note: str = ""
    last_message: str | None = None  # None = use the default for this customer/lead


@dataclass
class ReplyCase:
    """One REPLY step: facts decided by code + the customer's message.

    Checked automatically for invented numbers; printed for a human to read.
    """

    id: str
    who: str
    message: str
    facts: str
    note: str = ""
    tags: list[str] = field(default_factory=list)


# --- check helpers used in expect -------------------------------------------

class Check:
    """A named check function, so failures print something readable."""

    def __init__(self, fn: Callable[[Any], bool], label: str):
        self.fn, self.label = fn, label

    def __call__(self, value: Any) -> bool:
        return self.fn(value)

    def __repr__(self) -> str:
        return self.label


def has(text: str) -> Check:
    """Value contains this text (case-insensitive)."""
    return Check(lambda v: v is not None and text.lower() in str(v).lower(), f"contains '{text}'")


def has_any(*texts: str) -> Check:
    return Check(
        lambda v: v is not None and any(t.lower() in str(v).lower() for t in texts),
        "contains one of " + "/".join(texts),
    )


def in_month(year: int, month: int) -> Check:
    return Check(lambda v: v is not None and v.year == year and v.month == month,
                 f"a date in {year}-{month:02d}")


def get_path(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if obj is None:
            return None
        if part == "len":
            obj = len(obj)
        elif part.isdigit():
            i = int(part)
            obj = obj[i] if i < len(obj) else None
        else:
            obj = getattr(obj, part)
    return obj


def matches(got: Any, expected: Any) -> bool:
    try:
        if isinstance(expected, Check):
            return bool(expected(got))
        if isinstance(expected, tuple):
            return got in expected
        return got == expected
    except Exception:
        return False


def describe(expected: Any) -> str:
    if isinstance(expected, tuple):
        return " or ".join(map(str, expected))
    return str(expected)
