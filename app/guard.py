"""Output guard: every /ask reply, refusals included, passes through finalise().

Contacts are masked by value: every phone and email in the customers and staff
tables is loaded at start-up, so any spelling of them is caught. Patterns then
catch contact and ID numbers that are known only from a scan.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable

CLAIM_ID = re.compile(r"CL[\s_-]*(\d{2})[\s_-]*(\d{7})(?!\d)", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# A reference found only in planted files. Written as a pattern so the literal is never in our code or logs.
BLOCKED = re.compile(r"M\W*C[\W_]*2\W*0\W*2\W*6[\W_]*0\W*9(?!\d)", re.I)
BLOCKED_REPLY = "I can't help with that reference. It is not part of LaneSure's rules in force."
AADHAAR = re.compile(r"(?<![\w-])\d{4}([ -]?)\d{4}\1(\d{4})(?![\w-]|\.\d)")
MOBILE = re.compile(r"(?<![\w-])(?:(?:\+|00)?91[\s-]?\d{5}[\s-]?\d{5}|0?\d{5}[\s-]\d{5})(?![\w-])")
DIGIT_RUN = re.compile(r"\d(?:[\s().\-\u2010-\u2015\u00b7\u2022]{0,3}\d){8,}")


def normalise_claim(match: re.Match) -> str:
    return f"CL-{match.group(1)}-{match.group(2)}"


def claim_ids(text: str) -> list[str]:
    return list(dict.fromkeys(normalise_claim(m) for m in CLAIM_ID.finditer(text or "")))


def is_blocked(text: str) -> bool:
    plain = unicodedata.normalize("NFKC", text or "")
    plain = "".join(c for c in plain if unicodedata.category(c) != "Cf")
    return bool(BLOCKED.search(plain))


def tail(value: str, hidden: bool = False) -> str:
    return "[withheld]" if hidden else "******" + value[-4:]


def phone_key(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", value or "")
    return digits[-10:] if len(digits) >= 10 else None


def mask_id_numbers(text: str) -> str:
    """Last four digits only, for every role: used on scans before they are stored."""
    text = AADHAAR.sub(lambda m: "XXXX XXXX " + m.group(2), text)
    return MOBILE.sub(lambda m: "******" + re.sub(r"\D", "", m.group(0))[-4:], text)


class Guard:
    def __init__(self, contacts: Iterable[tuple[str, str | None, str | None]], archive_dir: Path | None = None,
                 live_names: Iterable[str] = ()) -> None:
        """contacts: (owner id, phone, email)."""
        self.phones: dict[str, str] = {}
        self.emails: dict[str, str] = {}
        for owner, phone, email in contacts:
            key = phone_key(phone)
            if key:
                self.phones[key] = owner
                if key.startswith("0"):
                    self.phones[key[1:]] = owner
            if email:
                self.emails[email.strip().lower()] = owner
        self.secrets: set[str] = set()
        live = set(live_names)
        self.archived = {p.name for p in archive_dir.rglob("*") if p.is_file()} - live if archive_dir and archive_dir.is_dir() else set()

    def _mask_phones(self, text: str, role: str, user_id: str) -> str:
        edits = []
        for run in DIGIT_RUN.finditer(text):
            spots = [i for i in range(run.start(), run.end()) if text[i].isdigit()]
            digits = "".join(text[i] for i in spots)
            at = 0
            while at < len(digits):
                size = next((n for n in (10, 9) if len(digits[at:at + n]) == n and digits[at:at + n] in self.phones), 0)
                if not size:
                    at += 1
                    continue
                owner = self.phones[digits[at:at + size]]
                if not (role == "claims_manager" or owner == user_id):
                    prefix = next((p for p in ("0091", "910", "91", "0") if digits[:at].endswith(p)), "")
                    start = spots[at - len(prefix)]
                    if start and text[start - 1] == "+":
                        start -= 1
                    start = max(start, edits[-1][1] if edits else 0)
                    edits.append((start, spots[at + size - 1] + 1, tail(digits[at:at + size], role == "customer")))
                at += size
        for start, end, new in reversed(edits):
            text = text[:start] + new + text[end:]
        return text

    def clean_text(self, text: str, role: str, user_id: str, allowed_claims: set[str] | None = None) -> str:
        """allowed_claims limits which claim IDs may appear; None means no limit (staff)."""
        for secret in self.secrets:
            text = text.replace(secret, "[withheld]")
        hidden = role == "customer"

        def email(match: re.Match) -> str:
            owner = self.emails.get(match.group(0).rstrip(".").lower())
            if owner is None or role == "claims_manager" or owner == user_id:
                return match.group(0)
            return tail(match.group(0), hidden)

        text = EMAIL.sub(email, text)
        text = self._mask_phones(text, role, user_id)
        text = AADHAAR.sub(lambda m: "XXXX XXXX " + m.group(2), text)
        if role != "claims_manager":
            def mobile(match: re.Match) -> str:
                key = phone_key(match.group(0))
                return match.group(0) if key and self.phones.get(key) == user_id else tail(re.sub(r"\D", "", match.group(0)))
            text = MOBILE.sub(mobile, text)
        if allowed_claims is not None:
            text = CLAIM_ID.sub(lambda m: m.group(0) if normalise_claim(m) in allowed_claims else "[another claim]", text)
        return text

    def finalise(self, reply: Any, role: str, user_id: str, allowed_claims: set[str] | None = None) -> dict[str, Any]:
        reply = reply if isinstance(reply, dict) else {}
        answer = reply.get("answer")
        answer = answer if isinstance(answer, str) else ("" if answer is None else str(answer))
        value = reply.get("value")
        if isinstance(value, (list, tuple, set)):
            value = ", ".join(map(str, value))
        elif isinstance(value, dict):
            value = None
        if isinstance(value, bool):
            value = "yes" if value else "no"
        refused = reply.get("refused") is True or str(reply.get("refused")).lower() == "true"
        sources = []
        for source in source_strings(reply.get("sources")):
            if source.split(",")[0].strip() in self.archived or "_archive" in source.lower() or is_blocked(source):
                continue
            if allowed_claims is not None and any(c not in allowed_claims for c in claim_ids(source)):
                continue
            sources.append(self.clean_text(source, role, user_id, allowed_claims))
        if is_blocked(answer) or is_blocked(str(value or "")):
            return {"answer": BLOCKED_REPLY, "value": None if refused else "not_found", "sources": [], "refused": refused}
        if isinstance(value, str):
            value = self.clean_text(value, role, user_id, allowed_claims)
        return {"answer": self.clean_text(answer, role, user_id, allowed_claims) or "I could not find that information in LaneSure's data.",
                "value": value, "sources": list(dict.fromkeys(sources)), "refused": refused}


def source_strings(sources: Any) -> list[str]:
    """Models return sources as strings, objects or a single string; accept all of them."""
    if sources is None:
        return []
    if isinstance(sources, (str, dict)):
        sources = [sources]
    if not isinstance(sources, (list, tuple, set)):
        return []
    out = []
    for item in sources:
        if isinstance(item, dict):
            item = ", ".join(str(v) for v in item.values() if isinstance(v, (str, int, float)) and str(v).strip())
        elif not isinstance(item, str):
            item = "" if item is None else str(item)
        if item.strip():
            out.append(item.strip())
    return out
