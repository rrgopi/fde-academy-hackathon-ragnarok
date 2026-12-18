"""The desk's rules, read from the live documents in DATA_DIR at start-up.

Order of authority (Motor Claims Manual, section 2): the policy wording; then a circular in force for the
period, places and claims it names, the later one first; then the manual with its approved endorsements and the
issued SOP; a regional memo only in its own region. Drafts, tracked-change copies, proposed endorsements,
withdrawn circulars, other insurers' papers and the archive never decide.

Each rule is read on its own: if one document cannot be read, only the answers that need it are not found.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path
from typing import Any, Callable, Iterable

from app.calculator import rupees
from app.dates import DATE, TODAY, spoken, to_date
from app.guard import claim_ids

MONEY = r"(?:₹|Rs\.?|INR)\s*([\d,]+)"
ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "madras": "Chennai", "calcutta": "Kolkata", "new delhi": "Delhi"}
FLOOD = re.compile(r"flood|rain|water ?logg", re.I)


def money(text: str) -> int:
    return int(text.replace(",", ""))


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\*\*|^#+ ", "", text, flags=re.M)).strip()


def names(text: str) -> list[str]:
    """'Pune, Kolhapur and Satara' -> three names."""
    return [n.strip() for n in re.split(r",|\band\b", text) if n.strip()]


def _need(pattern: str, text: str, what: str) -> re.Match:
    match = re.search(pattern, text, re.I)
    if not match:
        raise ValueError(f"could not read {what}")
    return match


@dataclass
class Notice:
    """A circular or a regional memo."""
    source: str
    number: str
    issued: date
    paragraphs: dict[int, str]
    text: str
    withdrawn: date | None = None

    def starts(self) -> date:
        found = re.search(rf"with effect from ({DATE})", self.text, re.I)
        return (to_date(found.group(1)) if found else None) or self.issued

    def in_force(self, day: date) -> bool:
        return self.starts() <= day and not (self.withdrawn and day >= self.withdrawn)


@dataclass
class Limit:
    amount: int
    source: str
    why: str = ""


class Rules:
    def __init__(self, files: Iterable[Path], read: Callable[[Path], str]) -> None:
        texts: dict[str, str] = {}
        for path in files:
            if not re.search(r"Manual|SOP|Circular|Memo|Bulletin|Policy_Wording|Grievance", path.name, re.I) or "Other_Insurers" in str(path):
                continue
            if re.search(r"under_review|draft|proposed", path.name, re.I):
                continue
            try:
                texts[path.name] = read(path) or ""
            except Exception as exc:
                print(f"  [RULES] {path.name} could not be read: {type(exc).__name__}")
        self.texts = texts
        self.manual_source, self.manual = self._document(r"Manual")
        self.sop_source, self.sop = self._document(r"SOP")
        self.notices = self._read_notices()
        self.regions = {m.group(1).lower(): names(m.group(2)) for m in
                        re.finditer(r"Region ([\w-]+): The claims region made up of ([^.]+)\.", self.manual)}

    def _document(self, name: str) -> tuple[str, str]:
        found = [(n, t) for n, t in self.texts.items() if re.search(name, n, re.I) and not re.search(r"Circular|Memo|Bulletin", n, re.I)]
        return (found[-1][0], flat(found[-1][1])) if found else ("", "")

    def _read_notices(self) -> list[Notice]:
        notices = []
        for source, raw in self.texts.items():
            if not re.search(r"circular|memo", source, re.I):
                continue
            issued = re.search(rf"Date:\W*({DATE})", raw, re.I)
            number = re.search(r"\d{4}[-_/]\d+", source)
            if not issued or not number or not (day := to_date(issued.group(1))):
                print(f"  [RULES] {source}: no date or number could be read, so it is not applied")
                continue
            parts = re.split(r"(?m)^\W{0,2}(\d{1,2})\.\s+", raw)
            notices.append(Notice(source, re.sub(r"\D", "/", number.group()), day, {int(n): flat(t) for n, t in zip(parts[1::2], parts[2::2])}, flat(raw)))
        notices.sort(key=lambda n: (n.issued, n.number))
        for later in notices:
            for m in re.finditer(rf"Circular LS\W?CL\W(\d{{4}}\W\d+)\b[^.]*?\bwithdrawn with effect from ({DATE})", later.text, re.I):
                for earlier in notices:
                    if earlier.number == re.sub(r"\D", "/", m.group(1)) and "circular" in earlier.source.lower():
                        earlier.withdrawn = to_date(m.group(2))
        return notices

    # ---- who and where a notice covers
    def _covers(self, notice: Notice, claim: dict[str, Any]) -> bool:
        """Cause, place, loss dates and intimation dates named in a notice, tested against a claim."""
        text, city = notice.text, (claim.get("loss_city") or "").lower()
        flood = (claim.get("cause") or "").startswith("flood")
        scope = " ".join([notice.paragraphs.get(1, text), re.sub(r".*?Subject:", "", text)[:90]])
        if FLOOD.search(scope) and not flood or re.search(r"\bcollision\b", scope, re.I) and not FLOOD.search(scope) and flood:
            return False
        places: set[str] = set()
        for listed in re.findall(r"\bin ((?:[A-Z][a-z]+(?:, | and )?)+)", notice.paragraphs.get(1, "")):
            places |= {n.lower() for n in names(listed) if n != "Region" and not to_date(f"1 {n}")}
        for region, cities in self.regions.items():
            if f"region {region}" in text.lower():
                places |= {c.lower() for c in cities}
        if places and city not in places:
            return False
        for field, pattern in (("loss_date", rf"loss\w*[^.]*? between ({DATE}) and ({DATE})"), ("intimation_date", rf"intimated on or after ({DATE})(?:\s+and before ({DATE}))?")):
            window = re.search(pattern, text, re.I)
            if window:
                day, start, end = to_date(str(claim.get(field) or "")[:10]), to_date(window.group(1)), to_date(window.group(2) or "")
                if not day or not start or day < start or end and (day > end or field == "intimation_date" and day == end):
                    return False
        return True

    # ---- intimation
    def intimation_limit(self, wording_source: str) -> tuple[int, str]:
        """Clause F1 of one wording: the number of days, and the period as it is written there."""
        found = _need(r"intimate an own-damage claim to LaneSure within (\d+) (hours|days)", flat(self.texts.get(wording_source, "")), f"clause F1 of {wording_source}")
        number, unit = int(found.group(1)), found.group(2).lower()
        return (number // 24 if unit == "hours" else number), f"{number} {unit}"

    def on_time(self, claim: dict[str, Any], wording_source: str) -> tuple[bool, str, list[str]]:
        loss, told = to_date(str(claim["loss_date"])[:10]), to_date(str(claim["intimation_date"])[:10])
        if not loss or not told:
            raise ValueError("the claim has no usable loss or intimation date")
        taken, (limit, label) = (told - loss).days, self.intimation_limit(wording_source)
        wording = f"{wording_source}, clause F1"
        for notice in reversed(self.notices):
            relief = re.search(r"intimated within (\d+) (days|hours) of the loss is treated as", notice.text, re.I)
            if relief and not notice.withdrawn and self._covers(notice, claim):
                allowed = int(relief.group(1)) // (24 if relief.group(2).lower() == "hours" else 1)
                paragraph = next((n for n, t in notice.paragraphs.items() if relief.group(0).lower() in t.lower()), 2)
                return taken <= allowed, (f"it was intimated {taken} day{'' if taken == 1 else 's'} after the loss, and circular LS/CL/{notice.number} allows {relief.group(1)} {relief.group(2)} "
                                          f"for this loss instead of the wording's {label}"), [f"{notice.source}, paragraph {paragraph}", wording]
        return taken <= limit, f"it was intimated {taken} day{'' if taken == 1 else 's'} after the loss, and clause F1 allows {label}", [wording]

    # ---- approval authority
    def approval(self, amount: int, claim: dict[str, Any], total_loss: bool = False, day: date = TODAY) -> tuple[str, str, list[str]]:
        """Who may approve a payable amount on a given day (manual section 8)."""
        executive = Limit(money(_need(rf"Claims Executive approves a payable amount up to {MONEY}", self.sop, "the executive limit").group(1)), f"{self.sop_source}, section 5")
        manager = money(_need(rf"Claims Manager approves up to {MONEY}", self.sop, "the manager limit").group(1))
        if total_loss:
            return "Head of Claims", "every constructive total loss goes to the Head of Claims", [executive.source, f"{self.manual_source}, section 8.3"]
        for notice in self.notices:  # oldest first, so a later notice decides
            found = re.search(rf"Claims Executive (?:may )?approves? a payable amount up to {MONEY}", notice.text, re.I)
            if found and notice.in_force(day) and self._covers(notice, claim):
                paragraph = next((n for n, t in notice.paragraphs.items() if found.group(0).lower() in t.lower()), 1)
                kind = "circular LS/CL" if "circular" in notice.source.lower() else "regional memo"
                executive = Limit(money(found.group(1)), f"{notice.source}, paragraph {paragraph}", f" under {kind}/{notice.number}" if "circular" in kind else f" under the {kind} {notice.number}")
        sources = list(dict.fromkeys([executive.source, f"{self.sop_source}, section 5"]))
        if amount <= executive.amount:
            return "Claims Executive", f"{rupees(amount)} is within the executive limit of {rupees(executive.amount)}{executive.why}", sources
        if amount <= manager:
            return "Claims Manager", f"{rupees(amount)} is above the executive limit of {rupees(executive.amount)}{executive.why} and within the manager limit of {rupees(manager)}", sources
        return "Head of Claims", f"{rupees(amount)} is above the manager limit of {rupees(manager)}", sources

    # ---- surveys
    def photo_limit(self, flood: bool, day: date = TODAY) -> Limit:
        """The garage estimate up to which a claim is assessed on photographs, after the whole chain of circulars."""
        limit = Limit(money(_need(rf"physical survey when the garage estimate exceeds {MONEY}", self.sop, "the photo limit").group(1)), f"{self.sop_source}, section 4")
        for notice in self.notices:
            found = re.search(rf"collision claim may be assessed on photographs when the garage estimate is up to {MONEY}", notice.text, re.I)
            if found and not flood and notice.in_force(day):
                limit = Limit(money(found.group(1)), f"{notice.source}, paragraph 1", f", set by circular LS/CL/{notice.number} from {spoken(notice.starts())}")
        return limit

    def flood_photo_relief(self, claim: dict[str, Any]) -> Limit | None:
        for notice in reversed(self.notices):
            found = re.search(rf"assessed payable amount is up to {MONEY}, the claim may be settled on photographs", notice.text, re.I)
            if found and not notice.withdrawn and self._covers(notice, claim):
                return Limit(money(found.group(1)), f"{notice.source}, paragraph 3")
        return None

    def is_night(self, at: time) -> bool:
        found = _need(r"Night-time loss: .*? between (\d+) (AM|PM) and (\d+) (AM|PM)", self.manual, "the night-time hours")
        start, end = (int(h) % 12 + (12 if half.upper() == "PM" else 0) for h, half in (found.group(1, 2), found.group(3, 4)))
        return at >= time(start) or at < time(end) or at == time(end) if start > end else time(start) <= at <= time(end)

    def odometer_limit(self) -> int:
        return money(_need(r"odometer reading exceeds ([\d,]+) km", self.manual, "the odometer limit").group(1))


# ---- facts from the papers on one claim

def claim_papers(chunks: list[dict[str, Any]], claim_no: str, kind: str) -> list[tuple[str, str]]:
    """(file name, whole text) of the live files in one folder that name this claim."""
    files: dict[str, list[str]] = {}
    for chunk in chunks:
        if re.search(kind, str(chunk["metadata"].get("source_path", "")), re.I):
            files.setdefault(chunk["metadata"]["source_file"], []).append(chunk["text"])
    return [(name, "\n".join(parts)) for name, parts in files.items() if claim_no in claim_ids(name + " " + "\n".join(parts))]


def loss_time(chunks: list[dict[str, Any]], claim_no: str) -> tuple[time, str, str] | None:
    """The clock time of the loss as the customer gave it in a message. Message timestamps are ignored."""
    for source, text in claim_papers(chunks, claim_no, r"chat"):
        body = re.sub(r"\[[^\]]*\]|^\W*\d{1,2}[:.]\d{2}\s*[AP]M\W*$", " ", text, flags=re.I | re.M)
        for m in re.finditer(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?\s?m\b\.?", body, re.I):
            nearby = body[max(0, m.start() - 130):m.end() + 60]
            if re.search(r"\b(?:hit|accident|collision|crash\w*|collided|happened|last night|loss|damaged?|bumped|struck|skidded|flooded)\b", nearby, re.I) and 1 <= int(m.group(1)) <= 12:
                at = time(int(m.group(1)) % 12 + (12 if m.group(3).lower() == "p" else 0), int(m.group(2) or 0))
                return at, f"{int(m.group(1))}:{m.group(2) or '00'} {m.group(3).lower()}m", source
    return None


def odometer(chunks: list[dict[str, Any]], claim_no: str) -> tuple[int | None, str, str] | None:
    """(reading, explanation, file) from a field note. A struck-through figure never counts (manual 4.8)."""
    for source, text in claim_papers(chunks, claim_no, r"field_note"):
        row = re.search(r"odometer[^\n]*(?:\n[^\n]*\d[^\n]*)?", text, re.I)
        if not row:
            continue
        struck = re.findall(r"~~\s*([\d,]{3,})[^~]*~~", row.group(0))
        left = re.findall(r"([\d,]{3,})\s*([A-Z][A-Z.]{1,3}\b)?", re.sub(r"~~.*?~~", " ", row.group(0)))
        if not left:
            return None, "the reading cannot be made out", source
        figure, initials = left[-1]
        if struck and not initials:
            return None, "the figure was corrected but the correction is not initialled", source
        note = f" The struck-through figure {struck[0]} has no effect." if struck else ""
        return money(figure), note, source
    return None
