"""Small shared types for the agents' output schemas."""

import re
from datetime import datetime
from typing import Annotated, TypeVar

from pydantic import AfterValidator, BaseModel, model_validator

T = TypeVar("T")

# Some models send null instead of [] for an empty list. Accept both and
# always give our code a real list.
ListOrNone = Annotated[list[T] | None, AfterValidator(lambda v: v or [])]


class AnswerForm(BaseModel):
    """Some models write the word "None" (or nothing) in a field they want to leave empty.

    Only optional fields are emptied: a missing required field is still an error.
    A date copied from the calendar in our prompt ("Sun 20 Dec 2026") is accepted too.
    """

    @model_validator(mode="before")
    @classmethod
    def _empty_words(cls, data):
        if not isinstance(data, dict):
            return data
        def empty(key, value):
            field = cls.model_fields.get(key)
            return (field is not None and not field.is_required() and isinstance(value, str)
                    and value.strip().lower() in ("", "none", "null"))
        def tidy(value):
            found = re.findall(r"\b(\d{1,2}) ([A-Za-z]{3})[a-z]* (\d{4})\b", value) if isinstance(value, str) else []
            if len(found) == 1:
                try:
                    return datetime.strptime(" ".join(found[0]), "%d %b %Y").date().isoformat()
                except ValueError:
                    pass
            return value
        return {k: tidy(v) if "date" in str(cls.model_fields[k].annotation if k in cls.model_fields else "") else v
                for k, v in data.items() if not empty(k, v)}
