"""Payable amount for a claim, in exact decimal arithmetic.

Every rate, limit and start date is read from the policy wordings and the add-on wording in DATA_DIR, so a
changed wording changes the answer. A wording that cannot be read raises an error: no rate is ever assumed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}
# How the material in a claim record is named in Schedule A.
GROUPS = {"plastic": r"\bplastic", "rubber": r"\brubber", "nylon": r"\bnylon", "tyre": r"\btyre", "tube": r"\btube", "battery": r"\bbatter",
          "fibreglass": r"\bfibreglass", "fiberglass": r"\bfibreglass", "glass": r"\bglass"}
RATE = r"(Nil|\d+(?:\.\d+)?%)"


def _rate(text: str) -> Decimal:
    return Decimal(0) if text.lower() == "nil" else Decimal(text.rstrip("%")) / 100


def _find(pattern: str, text: str, what: str, flags: int = re.S | re.I) -> re.Match:
    match = re.search(pattern, text, flags)
    if not match:
        raise ValueError(f"could not read {what}")
    return match


@dataclass
class Wording:
    version: int
    source: str
    effective: date
    groups: list[tuple[str, Decimal]]
    metal: list[tuple[int | None, Decimal]]  # up to and including this completed month
    deductibles: list[tuple[int | None, Decimal]]  # up to and including this engine capacity
    total_loss_share: Decimal
    consumables_cap: Decimal | None

    @classmethod
    def read(cls, text: str, source: str) -> "Wording":
        head = _find(r"Policy wording LS-PC-W V(\d+)", text, f"the version of {source}")
        start = _find(r"Effective (\d{1,2} \w+ \d{4})", text, f"the start date of {source}").group(1)
        table = _find(r"Schedule A: Depreciation(.*?)Schedule B: Compulsory deductible(.*?)Schedule C", text, f"the schedules of {source}")
        lines = [x.strip() for x in table.group(1).splitlines() if x.strip()]
        groups, metal = [], []
        for label, value in zip(lines, lines[1:]):
            if not re.fullmatch(RATE, value, re.I):
                continue
            age = re.search(r"exceeding (\d+) (month|year)s?$", label, re.I)
            if re.match(r"(not )?exceeding", label, re.I):
                upto = int(age.group(1)) * (12 if age.group(2).lower() == "year" else 1) if re.search(r"not exceeding", label, re.I) else None
                metal.append((upto, _rate(value)))
            else:
                groups.append((label.lower(), _rate(value)))
        deductibles = [(int(limit.replace(",", "")) if kind.lower().startswith("up to") else None, Decimal(amount.replace(",", "")))
                       for kind, limit, amount in re.findall(r"(Up to and including|Above)\s+([\d,]+)\s*cc\s*(?:₹|Rs\.?)\s*([\d,]+)", table.group(2), re.I)]
        if len(groups) < 4 or not metal or metal[-1][0] is not None or not deductibles or deductibles[-1][0] is not None:
            raise ValueError(f"the schedules of {source} are incomplete")
        share = _find(r"\bC7\b.*?exceeds (\d+)\s*% of the IDV", text, f"the total loss share of {source}").group(1)
        clause = _find(r"\bC4A\b(.*?)\bC5\b", text, f"the consumables clause of {source}").group(1)
        cap = re.search(r"up to\s+(?:₹|Rs\.?)\s*([\d,]+)", clause, re.I)
        return cls(int(head.group(1)), source, datetime.strptime(start, "%d %B %Y").date(), groups, metal, deductibles,
                   Decimal(share) / 100, Decimal(cap.group(1).replace(",", "")) if cap else None)

    def depreciation(self, material: str, months: int) -> Decimal:
        name = (material or "").strip().lower()
        if name == "metal":
            return next(rate for upto, rate in self.metal if upto is None or months <= upto)
        pattern = next((p for key, p in GROUPS.items() if key in name), None)
        for label, rate in self.groups:
            if pattern and re.search(pattern, label):
                return rate
        raise ValueError(f"no depreciation rate for material {name!r}")

    def deductible(self, engine_cc: int) -> Decimal:
        return next(amount for upto, amount in self.deductibles if upto is None or engine_cc <= upto)


@dataclass
class Payable:
    amount: int
    wording: Wording
    sources: list[str]
    steps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    total_loss: bool = False


def rupees(value: Decimal | int) -> str:
    digits = str(int(Decimal(value).quantize(Decimal(1), ROUND_HALF_UP)))
    head, tail = digits[:-3], digits[-3:]
    while len(head) > 2:
        head, tail = head[:-2], head[-2:] + "," + tail
    return "₹" + (head + "," if head else "") + tail


def completed_months(start: str, end: str) -> int:
    a, b = date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
    return max(0, (b.year - a.year) * 12 + b.month - a.month - (b.day < a.day))


class Calculator:
    def __init__(self, texts: dict[str, str]) -> None:
        """texts: file name -> text, for every live document that may be a wording."""
        found = {name: text for name, text in texts.items() if re.search(r"Policy wording LS-PC-W V\d", text)}
        self.wordings = sorted((Wording.read(text, name) for name, text in found.items()), key=lambda w: w.effective)
        if not self.wordings:
            raise ValueError("no policy wording could be read")
        self.addons, addon_text = next(((n, t) for n, t in texts.items() if re.search(r"Add-on wording LS-PC-AO", t)), ("", ""))
        self.nil_dep_claims = WORDS[_find(r"applies to the first (\w+) own-damage claims", addon_text, "the Nil Depreciation claim limit").group(1).lower()]
        self.nil_dep_excludes = _find(r"\bN2\b\s*(.*?) are not covered by this add-on", addon_text, "the Nil Depreciation exclusions").group(1).lower()
        self.nil_dep_max_age = int(_find(r"not more than (\d+) years old", addon_text, "the Nil Depreciation age limit").group(1))

    @classmethod
    def from_documents(cls, files: list[Path], read_pdf) -> "Calculator":
        texts = {}
        for path in files:
            if path.suffix.lower() == ".pdf" and re.search(r"wording", path.name, re.I) and "Other_Insurers" not in str(path):
                texts[path.name] = read_pdf(path)
        return cls(texts)

    def governing(self, policy: dict[str, Any]) -> Wording:
        """Clause A2: the wording in force on the day the policy started."""
        start = date.fromisoformat(policy["start_date"][:10])
        in_force = [w for w in self.wordings if w.effective <= start]
        if not in_force:
            raise ValueError("no wording was in force when this policy started")
        return in_force[-1]

    def payable(self, claim: dict[str, Any], policy: dict[str, Any], items: list[dict[str, Any]], earlier_claims: int) -> Payable:
        """earlier_claims: claims on this policy intimated before this one and not rejected (clause N3)."""
        w = self.governing(policy)
        if not items:
            raise ValueError("no parts are recorded for this claim")
        if not policy.get("engine_cc"):
            raise ValueError("no engine capacity is recorded for this policy")
        addons = {a.strip().upper() for a in (policy.get("addons") or "").split(",") if a.strip()}
        months = completed_months(policy["registration_date"], claim["loss_date"])
        compulsory, voluntary = w.deductible(int(policy["engine_cc"])), Decimal(policy.get("voluntary_deductible") or 0)
        sources = [f"{w.source}, clause C8", f"{w.source}, Schedule A and Schedule B"]
        notes = []
        recorded = re.search(r"\d+", str(policy.get("wording_version") or ""))
        if recorded and int(recorded.group()) != w.version:
            notes.append(f"The policy record says version {recorded.group()}, but its start date puts it under version {w.version} (clause A2).")

        def finish(gross: Decimal, steps: list[str], total_loss: bool) -> Payable:
            net = max(Decimal(0), gross - compulsory - voluntary).quantize(Decimal(1), ROUND_HALF_UP)
            steps.append(f"less compulsory deductible {rupees(compulsory)} and voluntary deductible {rupees(voluntary)}")
            return Payable(int(net), w, sources + ["database: claims, claim_items, policies"], steps, notes, total_loss)

        estimate = sum((Decimal(i["part_cost"] or 0) + Decimal(i["labour_cost"] or 0) for i in items), Decimal(0))
        idv = Decimal(policy.get("idv") or 0)
        if idv and estimate > w.total_loss_share * idv:
            sources.insert(0, f"{w.source}, clause C7")
            return finish(idv, [f"repairs of {rupees(estimate)} exceed {w.total_loss_share * 100:.0f}% of the insured value, so it is a total loss: {rupees(idv)}"], True)

        nil_dep = "ZD" in addons and earlier_claims < self.nil_dep_claims
        if "ZD" in addons:
            sources.append(f"{self.addons}, clauses N1 to N3")
            if not nil_dep:
                notes.append(f"Nil Depreciation covers only the first {self.nil_dep_claims} claims in a policy year, so depreciation applies.")
            age = completed_months(policy["registration_date"], policy["start_date"])
            if age > self.nil_dep_max_age * 12:
                notes.append(f"The record shows Nil Depreciation on a car older than {self.nil_dep_max_age} years at the policy start, which clause N4 does not allow. A person should check it.")
        parts = labour = consumables = excluded = Decimal(0)
        for item in items:
            part, work = Decimal(item["part_cost"] or 0), Decimal(item["labour_cost"] or 0)
            material, category = str(item["material"] or "").lower(), str(item["category"] or "").lower()
            if "consumable" in (material, category):
                consumables += part
                continue
            if category == "engine" and claim.get("cause") == "flood_engine" and "EP" not in addons:
                excluded += part + work
                continue
            replaced = str(item.get("action") or "replace").lower() == "replace"
            pattern = next((p for key, p in GROUPS.items() if key in material), None)
            covered = nil_dep and not (pattern and re.search(pattern, self.nil_dep_excludes))
            parts += part if covered or not replaced else part * (1 - w.depreciation(material, months))
            labour += work
        steps = [f"parts after depreciation {rupees(parts)}", f"labour {rupees(labour)}"]
        if excluded:
            sources.append(f"{w.source}, clause E4")
            notes.append(f"Water damage to the engine ({rupees(excluded)}) is not covered without the Engine Protect add-on.")
        if "CON" in addons and consumables:
            paid = min(consumables, w.consumables_cap) if w.consumables_cap is not None else consumables
            sources += [f"{w.source}, clause C4A", f"{self.addons}, clauses K1 to K2"]
            steps.append(f"consumables {rupees(paid)}")
            return finish(parts + labour + paid, steps, False)
        return finish(parts + labour, steps, False)
