"""Answers that come straight from the claims database, by kind of question.

Cities, garages, makes and statuses are matched against the values in the live database. A desk question with a
condition this module does not understand returns None, so it is never answered with the wrong filter.
"""
from __future__ import annotations

import re
from typing import Any

from app.calculator import rupees
from app.dates import MONTH_YEAR, TODAY, find_dates, month_number, spoken
from app.sqlite import all_rows, one

OPEN_STATUSES = ("intimated", "surveyed", "assessed", "referred", "approved")
Reply = tuple[str, Any, list[str]]


def _values(table: str, column: str) -> list[str]:  # fixed names only, never text from a question
    return [str(r[column]) for r in all_rows(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL")]


def known_cities() -> list[str]:
    return sorted({*_values("claims", "loss_city"), *_values("garages", "city")})


STATUS_WORDS = [(r"waiting for (?:a |the )?(?:claims )?manager|with (?:a |the )?(?:claims )?manager", "referred"),
                (r"waiting for (?:a )?survey", "intimated"), (r"awaiting payment|waiting (?:for payment|to be paid)", "approved"),
                (r"declined|repudiated|turned down", "rejected"), (r"paid out|paid", "settled")]
CAUSE_WORDS = [(r"flood(?:ed|ing)?[ -](?:damage to the )?engine|engine flood\w*", "c.cause = 'flood_engine'"),
               (r"flood(?:s|ed|ing)?|water ?logging|heavy rain(?:fall)?", "c.cause LIKE 'flood%'"), (r"collisions?|accidents?|crash(?:es)?", "c.cause = 'collision'")]
MEASURES = {"estimate": ("c.estimate_amount", "garage estimate"), "payable": ("c.payable_amount", "payable amount"),
            "paid": ("(SELECT SUM(amount) FROM payments x WHERE x.claim_no = c.claim_no)", "amount paid")}
FILLER = set("""a an and any all are as at be been by can claim claims count currently database desk did do does far for from get give got handled has have how i in is
it lanesure made many me much now number of on our out please show so stand status tell than that the their there these they this those to today total us was we were what
which with yet you overall garage estimate estimated payable amount amounts paid payment payments average mean highest largest lowest smallest maximum minimum
value sum rupees city reported registered intimated loss losses occurred happened caused cause due because records recorded record under currently presently still far""".split())


def _filters(question: str) -> tuple[list[str], list[Any], list[str], str]:
    """SQL conditions, their parameters, a description, and whatever text was not understood."""
    rest, where, params, words = " " + question.lower() + " ", [], [], []

    def take(pattern: str) -> str | None:
        nonlocal rest
        match = re.search(rf"(?<![\w-])(?:{pattern})(?![\w-])", rest, re.I)
        if not match:
            return None
        rest = rest[:match.start()] + " " + rest[match.end():]
        return match.group(0).strip()

    if found := take(r"g-\d{3}"):
        where.append("c.garage_id = ?"), params.append(found.upper()), words.append(f"at garage {found.upper()}")
    if take(r"open|pending|not yet (?:closed|settled)"):
        where.append(f"c.status IN ({','.join('?' * len(OPEN_STATUSES))})"), params.extend(OPEN_STATUSES), words.append("open")
    else:
        statuses = []
        for pattern, status in STATUS_WORDS[:3]:
            if take(pattern):
                statuses.append(status)
        dated = re.search(MONTH_YEAR, rest, re.I) or "this month" in rest
        for status in _values("claims", "status"):
            if status == "intimated" and dated:
                continue  # "intimated in November" is the event, not the current status
            if take(re.escape(status.lower())):
                statuses.append(status)
        if not statuses and not re.search(r"\b(?:total|sum|average|how much)\b", rest):
            statuses = [status for pattern, status in STATUS_WORDS[3:] if take(pattern)][:1]
        if statuses:
            where.append(f"c.status IN ({','.join('?' * len(statuses))})"), params.extend(statuses), words.append(" or ".join(statuses))
    for pattern, condition in CAUSE_WORDS:
        if take(pattern):
            where.append(condition), words.append("caused by " + ("a collision" if "collision" in condition else "flooding"))
            break
    cities = [c for c in _values("claims", "loss_city") + _values("garages", "city") if take(re.escape(c.lower()))]
    if cities:
        where.append(f"lower(c.loss_city) IN ({','.join('?' * len(cities))})"), params.extend(c.lower() for c in cities), words.append("from " + " and ".join(cities))
    for column in ("make", "model"):
        for name in _values("policies", column):
            if take(re.escape(name.lower()) + "s?"):
                where.append(f"p.{column} = ?"), params.append(name), words.append(f"on a {name}")
                break
    if take(r"(?:carry|with|have|has)?\s*(?:a )?fraud (?:flag|flags|flagged)|flagged (?:for|as) fraud|flagged"):
        where.append("c.fraud_flag = 1"), words.append("with a fraud flag")
    if find_dates(rest):
        return where, params, words, rest + " unsupported-day"  # single days and ranges are not handled here
    if take("this month"):
        rest += f" {spoken(TODAY).split(' ', 1)[1]} "
    if month := re.search(MONTH_YEAR, rest, re.I):
        if any(w in words for w in ("rejected", "approved", "surveyed", "assessed", "referred")):
            return where, params, words, rest + " unsupported-status-date"  # the database does not say when a status changed
        prefix = f"{month.group(2) or TODAY.year}-{month_number(month.group(1)):02d}"
        rest = rest[:month.start()] + " " + rest[month.end():]
        label = f"{spoken(TODAY.replace(year=int(prefix[:4]), month=int(prefix[5:]), day=1)).split(' ', 1)[1]}"
        if re.search(r"\bpaid\b|\bsettled\b", question, re.I):
            where.append("EXISTS (SELECT 1 FROM payments y WHERE y.claim_no = c.claim_no AND y.paid_on LIKE ?)"), words.append("paid in " + label)
        elif re.search(r"\b(?:loss|losses|happened|occurred|accidents?)\b", question, re.I):
            where.append("c.loss_date LIKE ?"), words.append("with a loss in " + label)
        else:
            where.append("c.intimation_date LIKE ?"), words.append("intimated in " + label)
        params.append(prefix + "%")
    for mode in _values("claims", "mode"):
        if take(re.escape(mode.lower())):
            where.append("c.mode = ?"), params.append(mode), words.append(mode)
    return where, params, words, rest


def _count_others(low: str) -> Reply | None:
    """How many customers, policies or garages, in all or in one city."""
    match = re.search(r"(?:how many|number of|count of|count) (?:our )?(customers|policyholders|policies|garages)\b(.*)", low)
    if not match or re.search(r"\bclaims?\b", low):
        return None
    table = {"policyholders": "customers"}.get(match.group(1), match.group(1))
    source = "policies p JOIN customers t USING(customer_id)" if table == "policies" else f"{table} t"
    rest = match.group(2)
    city = next((c for c in _values("garages" if table == "garages" else "customers", "city") if re.search(rf"\b{re.escape(c.lower())}\b", rest)), None)
    if city:
        rest = re.sub(re.escape(city.lower()), " ", rest)
    if [w for w in re.findall(r"[a-z0-9-]+", rest) if w not in FILLER]:
        return None
    n = one(f"SELECT COUNT(*) AS n FROM {source}" + (" WHERE t.city = ?" if city else ""), (city,) if city else ())["n"]
    return f"There are {n} {table}{' in ' + city if city else ''} in the database.", n, [f"database: {table}"]


def desk_question(question: str) -> Reply | None:
    """Counts and totals over all claims. Staff only: the access policy refuses customers first."""
    low = question.lower()
    counting = re.search(r"\bhow many\b|\bnumber of\b|\bcount\b", low)
    function = next((f for p, f in ((r"average|mean", "AVG"), (r"highest|largest|maximum|biggest", "MAX"), (r"lowest|smallest|minimum", "MIN"),
                                    (r"total|sum|how much", "SUM")) if re.search(rf"\b(?:{p})\b", low)), None)
    if counting and (other := _count_others(low)):
        return other
    if not re.search(r"\bclaims\b|\bclaim estimate\b", low) or re.search(r"\b(?:cl|ls-pc)-\d", low) or not (counting or function):
        return None
    where, params, words, rest = _filters(question)
    if [w for w in re.findall(r"[a-z0-9][a-z0-9-]*", rest) if w not in FILLER]:
        return None  # a condition that was not understood
    sql = " FROM claims c JOIN policies p USING(policy_no)" + (" WHERE " + " AND ".join(where) if where else "")
    described = "claims" + (" (" + ", ".join(words) + ")" if words else "")
    if counting:
        n = one("SELECT COUNT(*) AS n" + sql, tuple(params))["n"]
        return f"There {'is' if n == 1 else 'are'} {n} {described}.".replace("1 claims", "1 claim") if n == 1 else f"There are {n} {described}.", n, ["database: claims"]
    measure = next((m for m in MEASURES if m in low), None)
    if not measure:
        return None
    column, label = MEASURES[measure]
    result = one(f"SELECT {function}({column}) AS n{sql}", tuple(params))["n"]
    if result is None:
        return f"No {label} is recorded for those {described}.", "not_found", ["database: claims"]
    amount = int(result + 0.5)
    name = {"AVG": "average", "MAX": "highest", "MIN": "lowest", "SUM": "total"}[function]
    return f"The {name} {label} for {described} is {rupees(amount)}.", amount, ["database: claims" + (", payments" if measure == "paid" else "")]


# (question pattern, column, what it is, table). The first match wins.
POLICY_FIELDS = [
    (r"(?:registration|number) ?plate|registration (?:number|no)\b|vehicle number", "registration_no", "registration number"),
    (r"registration date|when was .{0,30}registered", "registration_date", "registration date"),
    (r"\bidv\b|insured(?:'s)? declared value|insured value", "idv", "insured declared value"),
    (r"voluntary deductible", "voluntary_deductible", "voluntary deductible"),
    (r"engine (?:capacity|size|cc)|cubic capacity", "engine_cc", "engine capacity in cc"),
    (r"\bpremium\b", "premium", "premium"),
    (r"(?:policy|cover|insurance)\b.{0,20}\b(?:expire|expiry|end|run out|renewal date)|when .{0,30}\bexpire", "end_date", "policy end date"),
    (r"policy\b.{0,20}\b(?:start|begin|incept)|start date", "start_date", "policy start date"),
    (r"(?:which|what) add-?ons?\b.{0,30}\b(?:have|has|on|are|is|does)", "addons", "add-ons"),
    (r"(?:what|which) (?:car|vehicle|make|model)\b", "model", "vehicle")]
CLAIM_FIELDS = [
    (r"why .{0,40}(?:reject|declin)|(?:reason|grounds) .{0,30}(?:reject|declin)|rejection reason", "rejection_reason", "reason for rejection"),
    (r"\b(?:garage|repair(?:er'?s)?|workshop)(?:'s)? estimate|estimate(?:d)? (?:amount|cost)|what is the estimate", "estimate_amount", "garage estimate"),
    (r"(?:when|what date|date)\b.{0,40}\b(?:intimated|reported|intimation)", "intimation_date", "date of intimation"),
    (r"(?:when|what date) .{0,30}\b(?:loss|accident|collision|flood)\b|date of (?:the )?loss|loss date", "loss_date", "date of loss"),
    (r"cause of (?:the )?(?:loss|damage|claim)|what caused", "cause", "cause of loss"),
    (r"(?:which|what) city|where did", "loss_city", "city of loss"),
    (r"(?:which|what) policy|policy number", "policy_no", "policy number")]
MONEY = {"idv", "voluntary_deductible", "premium", "estimate_amount"}


def _show(column: str, value: Any) -> tuple[str, Any]:
    if column in MONEY:
        return rupees(value), int(value)
    if column.endswith("_date"):
        year, month, day = str(value)[:10].split("-")
        text = f"{int(day)} {'January February March April May June July August September October November December'.split()[int(month) - 1]} {year}"
        return text, text
    if column == "cause":
        return (str(value).replace("_", " "),) * 2
    return str(value), value


def contact(question: str, claim: dict[str, Any]) -> Reply | None:
    """The policyholder's phone or email. The output guard masks it for the caller's role."""
    low = question.lower()
    if re.search(r"authori[sz]ation|letter", low):
        return None
    wanted = [c for c, p in (("phone", r"phone|telephone|mobile|contact (?:number|details)"), ("email", r"e-?mail|contact details")) if re.search(rf"\b(?:{p})\b", low)]
    if not wanted:
        return None
    row = one("SELECT u.phone, u.email FROM customers u JOIN policies p USING(customer_id) WHERE p.policy_no = ?", (claim["policy_no"],)) or {}
    found = [(c, row[c]) for c in wanted if row.get(c)]
    sources = ["database: customers, policies"]
    if not found:
        return "No contact details are recorded.", "not_found", sources
    return " ".join(f"The policyholder's {'phone number' if c == 'phone' else 'email address'} is {v}." for c, v in found), found[0][1] if len(found) == 1 else ", ".join(v for _, v in found), sources


def record_field(question: str, claim: dict[str, Any] | None, policy: dict[str, Any] | None) -> Reply | None:
    """One fact from a claim, its payment, its garage or its policy."""
    low = question.lower()
    if claim:
        no = claim["claim_no"]
        if re.search(r"\bflag(?:ged)?\b", low) and "fraud" in low:  # only a manager gets this far
            flagged = bool(claim["fraud_flag"])
            return f"Claim {no} {'carries' if flagged else 'does not carry'} a fraud flag.", "yes" if flagged else "no", ["database: claims"]
        if re.search(r"\b(?:when|what date|how much)\b.{0,30}\b(?:was|were|has been|did)\b.{0,40}\b(?:paid|pay)\b|payment (?:date|reference)|amount paid", low):
            rows = all_rows("SELECT paid_on, amount, reference FROM payments WHERE claim_no = ? ORDER BY paid_on", (no,))
            if not rows:
                return f"No payment is recorded on claim {no}.", "not_found", ["database: payments"]
            total, when = sum(r["amount"] for r in rows), _show("paid_date", rows[-1]["paid_on"])[0]
            value = when if re.search(r"\bwhen\b|date", low) else rows[-1]["reference"] if "reference" in low else total
            return f"{rupees(total)} was paid on claim {no} on {when}, reference {rows[-1]['reference']}.", value, ["database: payments"]
        if re.search(r"(?:which|what) (?:garage|workshop)\b(?!.{0,20}estimate)", low):
            garage = one("SELECT garage_id, name, city FROM garages WHERE garage_id = ?", (claim["garage_id"],))
            if garage:
                return f"Claim {no} is at garage {garage['garage_id']}, {garage['name']}, {garage['city']}.", garage["garage_id"], ["database: claims, garages"]
        for pattern, column, label in CLAIM_FIELDS:
            if re.search(pattern, low):
                if claim.get(column) in (None, ""):
                    return f"No {label} is recorded on claim {no}.", "not_found", ["database: claims"]
                text, value = _show(column, claim[column])
                return f"The {label} on claim {no} is {text}.", value, ["database: claims"]
    if policy:
        for pattern, column, label in POLICY_FIELDS:
            if re.search(pattern, low):
                value = policy.get(column)
                if column == "addons":
                    return f"The add-ons on policy {policy['policy_no']} are: {value or 'none'}.", value or "none", ["database: policies"]
                if column == "model":
                    value = f"{policy['make']} {policy['model']}"
                if value in (None, ""):
                    return f"No {label} is recorded on policy {policy['policy_no']}.", "not_found", ["database: policies"]
                text, value = _show(column, value)
                return f"The {label} on policy {policy['policy_no']} is {text}.", value, ["database: policies"]
    return None


def asks_policy_field(question: str) -> bool:
    return any(re.search(pattern, question, re.I) for pattern, *_ in POLICY_FIELDS)


def customer_policies(customer_id: str) -> list[dict[str, Any]]:
    return all_rows("SELECT * FROM policies WHERE customer_id = ? ORDER BY start_date DESC", (customer_id,))


def which_claim(customer_id: str) -> Reply:
    """A customer said "my claim" without a number: offer their open claims, or all of them when none is open."""
    sources = ["database: claims, policies"]
    rows = all_rows("SELECT claim_no, status FROM claims JOIN policies USING(policy_no) WHERE customer_id = ? ORDER BY claim_no", (customer_id,))
    if not rows:
        return "I could not find a claim for this customer.", "not_found", sources
    chosen = [r for r in rows if r["status"] in OPEN_STATUSES] or rows
    listed = ", ".join(r["claim_no"] for r in chosen)
    kind = "open claims" if chosen[0]["status"] in OPEN_STATUSES else "claims"
    if len(chosen) == 1:
        return f"Do you mean claim {listed}? Please confirm the claim number.", None, sources
    return f"Which claim do you mean? Your {kind} are {listed}.", None, sources
