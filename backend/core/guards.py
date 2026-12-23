"""Safety checks on what Claude writes, run by code before anything is sent."""

import re
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[Decimal]:
    found = set()
    for raw in _NUMBER.findall(text):
        try:
            found.add(Decimal(raw.replace(",", "")).normalize())
        except InvalidOperation:
            pass
    return found


def unknown_numbers(reply: str, facts: str) -> list[str]:
    """Numbers in the reply that do not appear in the facts.

    Claude must never invent an amount, date or reference. An empty list means
    the reply is safe; anything else blocks sending and goes to a person.
    """
    allowed = _numbers(facts)
    return sorted({format(n, "f") for n in _numbers(reply) if n not in allowed})


_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")


def script_of(text: str) -> str:
    """'devanagari' if the text is mostly Hindi letters, else 'latin' (English letters)."""
    hindi = len(_DEVANAGARI.findall(text))
    return "devanagari" if hindi > len(_LATIN.findall(text)) else "latin"


def wrong_script(message: str, reply: str) -> bool:
    """True if the reply is written in a different script than the customer used.

    "kal tak kar dunga" (Hinglish in English letters) must not get a reply in
    Devanagari, and a message in Devanagari must not get an English-letters reply.
    """
    return script_of(message) != script_of(reply)


def undouble(reply: str) -> str:
    """Some models now and then write the whole message twice in a row. Keep it once."""
    twice = re.fullmatch(r"(.{20,}?)\s*\1", reply.strip(), re.DOTALL)
    return twice.group(1).strip() if twice else reply.strip()
