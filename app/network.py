"""Garage status over time, towing limits, labour rates and depreciation rates, read from the live documents."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Callable, Iterable

import openpyxl

from app.calculator import GROUPS, RATE, rupees
from app.dates import DATE, TODAY, spoken, to_date
from app.rules import ALIASES, MONEY, flat, money, names


@dataclass
class Event:
    day: date
    cashless: bool
    source: str
    text: str


class Garages:
    """The network list as of its date, changed by each bulletin (manual 12.1)."""

    def __init__(self, files: Iterable[Path]) -> None:
        self.listed: dict[str, bool] = {}
        self.list_source, self.list_day = "", TODAY
        self.events: dict[str, list[Event]] = {}
        files = list(files)
        for path in files:
            if re.search(r"Network_Garages", path.name, re.I) and path.suffix.lower() in {".xlsx", ".xlsm"}:
                try:
                    self._read_list(path)
                except Exception as exc:
                    print(f"  [RULES] {path.name} could not be read: {type(exc).__name__}")
        for path in sorted((p for p in files if re.search(r"bulletin", p.name, re.I) and p.suffix.lower() in {".md", ".txt"}), key=lambda p: p.name):
            self._read_bulletin(path.name, flat(path.read_text(encoding="utf-8", errors="replace")))
        for events in self.events.values():
            events.sort(key=lambda e: e.day)

    def _read_list(self, path: Path) -> None:
        for sheet in openpyxl.load_workbook(path, data_only=True):
            columns: dict[str, int] = {}
            for row in sheet.iter_rows(values_only=True):
                cells = [str(c or "").strip() for c in row]
                if "garage_id" in [c.lower() for c in cells]:
                    columns = {c.lower(): i for i, c in enumerate(cells)}
                elif columns and re.fullmatch(r"G-\d+", cells[columns["garage_id"]], re.I):
                    self.listed[cells[columns["garage_id"]].upper()] = cells[columns["cashless"]].lower().startswith("y")
        as_of = re.search(r"20\d{2}-\d{2}-\d{2}", path.name)
        self.list_source, self.list_day = f"{path.name}, sheet Network", (to_date(as_of.group()) if as_of else None) or TODAY

    def _read_bulletin(self, source: str, text: str) -> None:
        for m in re.finditer(rf"Correction[^.]*?garage (G-\d+)[^.]*?from ({DATE}), not ({DATE})", text, re.I):
            garage, right, wrong = m.group(1).upper(), to_date(m.group(2)), to_date(m.group(3))
            for event in self.events.get(garage, []):
                if event.day == wrong and right:
                    event.day, event.source, event.text = right, source, m.group(0)
        for m in re.finditer(rf"From ({DATE}), garage (G-\d+)\b([^.]*)\.", text, re.I):
            day, change = to_date(m.group(1)), m.group(3).lower()
            if not day or "cashless" not in change and "network" not in change:
                continue
            if re.search(r"suspended|removed|left|leaves|withdrawn|no longer|delisted", change):
                cashless = False
            elif re.search(r"\bback\b|joined|joins|returned|reinstated|restored|added", change):
                cashless = True
            else:
                continue
            self.events.setdefault(m.group(2).upper(), []).append(Event(day, cashless, source, m.group(0)))

    def status(self, garage: str, day: date = TODAY) -> tuple[bool | None, str, list[str]]:
        events = self.events.get(garage, [])
        before = [e for e in events if e.day <= day]
        after = [e for e in events if e.day > day]
        listed = self.listed.get(garage)
        if before and not (listed is not None and self.list_day <= day and before[-1].day < self.list_day and before[-1].cashless != listed):
            last = before[-1]
            sources = [f"{last.source}, garage {garage}"]
            if last.day <= self.list_day <= day and listed is not None:
                sources.append(self.list_source)
            return last.cashless, f"the bulletin reports: {last.text}", sources
        if day < self.list_day and after and after[0].day <= self.list_day:
            first = after[0]  # the first later change shows what the status was before it
            return not first.cashless, f"the first change after that date is: {first.text}", [f"{first.source}, garage {garage}"]
        if listed is None:
            if after:
                return False, f"it was not on the network list, and {after[0].text}", [self.list_source, f"{after[0].source}, garage {garage}"]
            return None, "it is not on the network list or in any bulletin", [self.list_source]
        return listed, f"the network list as of {spoken(self.list_day)} shows it as {'cashless' if listed else 'not cashless'} and no bulletin up to that date changes it", [self.list_source]


@dataclass
class Endorsement:
    number: str
    section: str
    change: str
    effective: date | None
    status: str


class Towing:
    """Manual 7.3 with the approved endorsements of Annexure C that amend it."""

    def __init__(self, source: str, manual: str) -> None:
        self.source = source
        base = re.search(rf"towing up to {MONEY} per claim when the loss happens within a Metro City, and up to {MONEY}", manual, re.I)
        cities = re.search(r"Metro City: Each of the following cities[^:]*: ([^.]+)\.", manual, re.I)
        self.metro = names(cities.group(1)) if cities else []
        self.base = {"metro": money(base.group(1)), "other": money(base.group(2))} if base else {}
        register = re.search(r"Annexure C: Register of endorsements(?!.*Annexure C: Register of endorsements)(.*)", manual, re.I)
        self.endorsements = []
        for number, row in re.findall(r"\bE- ?(\d{2}) (.*?)(?=\bE- ?\d{2} |Annexure D:|$)", register.group(1) if register else ""):
            status = re.search(r"\b(Withdrawn|Proposed|Approved)\b", row, re.I)
            head = row[:status.start()] if status else row
            when = list(re.finditer(DATE, head, re.I))
            self.endorsements.append(Endorsement(f"E-{number}", row.split()[0], head, to_date(when[-1].group()) if when else None, status.group(1).lower() if status else ""))

    def limit(self, metro: bool, day: date = TODAY) -> tuple[int, list[str], str]:
        if not self.base or not self.metro:
            raise ValueError("the towing limit in the manual could not be read")
        amount, sources, why = self.base["metro" if metro else "other"], [f"{self.source}, section 7.3"], ""
        approved = sorted((e for e in self.endorsements if e.section == "7.3" and e.status == "approved" and e.effective and e.effective <= day), key=lambda e: e.effective)
        for e in approved:
            about_metro = bool(re.search(r"within a Metro City", e.change, re.I))
            about_other = bool(re.search(r"outside a Metro City", e.change, re.I))
            found = re.search(MONEY, e.change)
            if found and (about_metro if metro else about_other):
                amount, why = money(found.group(1)), f" under approved endorsement {e.number} from {spoken(e.effective)}"
                sources = [f"{self.source}, section 7.3 and Annexure C, endorsement {e.number}"]
        if metro:
            sources.append(f"{self.source}, section 1.14")
        return amount, sources, why

    def place(self, text: str, cities: list[str]) -> tuple[str, bool] | None:
        """The city named in the question and whether it counts as a Metro City (no wider area, manual 1.14)."""
        low = text.lower()
        for old, new in ALIASES.items():
            low = re.sub(rf"\b{old}\b", new.lower(), low)
        for city in self.metro:
            found = re.search(rf"(\b(?:navi|outside|near|beyond|greater)\s+(?:of\s+)?)?\b{re.escape(city.lower())}\b", low)
            if found:
                return (found.group(0).title() if found.group(1) else city), not found.group(1)
        city = next((c for c in cities if re.search(rf"\b{re.escape(c.lower())}\b", low)), None)
        if city:
            return city, False
        if re.search(r"\bnon[- ]metro\b|\boutside (?:a |the )?metro|\bhighway\b|\bvillage\b|\brural\b|\bsmall town\b", low):
            return "outside a Metro City", False
        if re.search(r"\bmetro(?:politan)? (?:city|cities)\b", low):
            return "a Metro City", True
        return None


class Labour:
    """Base rate x city-tier multiplier, from the rate card for the year (manual 12.2)."""

    def __init__(self, files: Iterable[Path]) -> None:
        self.base: dict[str, tuple[Decimal, str]] = {}
        self.tiers: dict[int, Decimal] = {}
        self.source = self.sheet = ""
        for path in files:
            if not re.search(r"Labour_Rate_Card", path.name, re.I) or path.suffix.lower() not in {".xlsx", ".xlsm"}:
                continue
            try:
                for sheet in openpyxl.load_workbook(path, data_only=False):
                    rows = [r for r in sheet.iter_rows(values_only=True) if r and r[0]]
                    if re.search(r"superseded|draft|proposed", sheet.title, re.I):
                        continue
                    for row in rows:
                        tier = re.fullmatch(r"Tier (\d)", str(row[0]).strip(), re.I)
                        if tier and isinstance(row[1], (int, float)):
                            self.tiers[int(tier.group(1))] = Decimal(str(row[1]))
                        elif len(row) > 2 and isinstance(row[2], (int, float)):
                            self.base[str(row[0]).strip()] = (Decimal(str(row[2])), str(row[1] or "").strip())
                            self.source, self.sheet = path.name, sheet.title
            except Exception as exc:
                print(f"  [RULES] {path.name} could not be read: {type(exc).__name__}")

    def operation(self, question: str) -> str | None:
        stems = {re.sub(r"(ing|s|es)$", "", w) for w in re.findall(r"[a-z]{4,}", question.lower())} | set(re.findall(r"[a-z]{4,}", question.lower()))
        best, score = None, 0.0
        for name in self.base:
            words = [w for w in re.findall(r"[a-z]{4,}", name.lower()) if w != "labour"]
            hits = sum(re.sub(r"(ing|s|es)$", "", w) in stems or w in stems for w in words) / max(1, len(words))
            if hits > score:
                best, score = name, hits
        return best if score >= 0.5 else None

    def rate(self, operation: str, tier: int) -> tuple[int, str]:
        base, unit = self.base[operation]
        if tier not in self.tiers:
            raise ValueError(f"the rate card has no multiplier for city tier {tier}")
        amount = int((base * self.tiers[tier]).quantize(Decimal(1), ROUND_HALF_UP))
        return amount, f"{rupees(base)} x {self.tiers[tier].normalize():f} for a tier {tier} city = {rupees(amount)} {unit}"


class Addendum:
    """A rate card addendum that replaces Schedule A for policies starting on or after a date."""

    def __init__(self, files: Iterable[Path], read: Callable[[Path], str]) -> None:
        self.source, self.start, self.rates = "", None, {}
        for path in files:
            if not re.search(r"Rate_Card_Addendum", path.name, re.I):
                continue
            try:
                text = read(path)
            except Exception as exc:
                print(f"  [RULES] {path.name} could not be read: {type(exc).__name__}")
                continue
            start = re.search(rf"policies that start on or\s+after\s+({DATE})", text, re.I)
            rows = re.findall(rf"^\W*([A-Za-z][A-Za-z0-9 ,]+?)\W+{RATE}\W*$", text, re.M | re.I)
            if start and rows and re.search(r"\bApproved\b", text):
                self.source, self.start = path.name, to_date(re.sub(r"\s+", " ", start.group(1)))
                self.rates = {label.strip().lower(): value for label, value in rows}

    def rate(self, material: str) -> str | None:
        return next((v for label, v in self.rates.items() if re.search(GROUPS[material], label) and not label.startswith("metal")), None)


MATERIAL_WORDS = [("fibreglass", r"fib(?:re|er)[ -]?glass|spoiler"), ("tyre", r"t[yi]res?"), ("tube", r"tubes?"), ("battery", r"batter(?:y|ies)"), ("plastic", r"plastic"),
                  ("rubber", r"rubber"), ("nylon", r"nylon"), ("metal", r"metal|steel"), ("glass", r"glass|windshields?|windscreens?")]


def material_in(question: str) -> str | None:
    return next((m for m, p in MATERIAL_WORDS if re.search(rf"\b(?:{p})\b", question, re.I)), None)
