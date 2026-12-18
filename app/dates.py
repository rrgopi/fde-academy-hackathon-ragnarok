"""The desk's working date and the date forms people and documents use."""
from __future__ import annotations

import os
import re
from datetime import date, datetime

TODAY = date.fromisoformat(os.environ.get("DESK_DATE", "2026-12-18"))  # the date the data was prepared for
MONTHS = "January February March April May June July August September October November December".split()
_MONTH = "|".join(m if len(m) < 4 else f"{m}|{m[:3]}" for m in MONTHS) + "|Sept"
DATE = rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTH})\.?,?(?:\s+20\d{{2}})?|(?:{_MONTH})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?!\d)(?:,?\s+20\d{{2}})?|20\d{{2}}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}/20\d{{2}}"
MONTH_YEAR = rf"\b({_MONTH})\.?,?(?:\s+(20\d{{2}}))?\b"


def month_number(name: str) -> int:
    return next(i for i, m in enumerate(MONTHS, 1) if m.lower().startswith(name.lower()[:3]))


def to_date(text: str) -> date | None:
    text = text.strip()
    try:
        if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", text):
            return date.fromisoformat(text)
        if "/" in text:
            return datetime.strptime(text, "%d/%m/%Y").date()
        day = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", text)
        year = re.search(r"20\d{2}", text)
        return date(int(year.group()) if year else TODAY.year, month_number(re.search(_MONTH, text, re.I).group()), int(day.group(1)))
    except (ValueError, AttributeError):
        return None


def find_dates(text: str) -> list[date]:
    return [d for m in re.finditer(rf"\b(?:{DATE})", text, re.I) if (d := to_date(m.group(0)))]


def spoken(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"
