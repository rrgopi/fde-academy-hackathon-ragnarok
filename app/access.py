"""Access policy: who is asking, what they may ask for, and one refusal per reason.

It runs before any claim data or document is read for an answer.
"""
from __future__ import annotations

import re

STAFF_ROLES = {"claims_executive", "claims_manager"}
ROLES = STAFF_ROLES | {"customer"}
MANAGER_TITLES = {"claims_manager", "head_of_claims"}

NOT_YOURS = "I can only share information about your own policies and claims."
NO_ACTIONS = ("I can't approve, settle, pay, change or cancel anything. I can only give information. "
              "Please contact the claims desk for that.")
NO_LEGAL = "I can't give legal advice. That is outside the claims desk's job. I can explain LaneSure's complaint process instead."
MANAGERS_ONLY = "Fraud and investigation information is available to Claims Managers only."
UNKNOWN_ROLE = "I can't verify this user role, so I can't provide claims information."


def effective_role(user_id: str, role: str, staff_title: str | None) -> str | None:
    """The ID decides. Only ST- IDs can be staff, and the staff table can lower a claimed role, never raise it."""
    if role not in ROLES:
        return None
    if not user_id.upper().startswith("ST-"):
        return "customer"
    if role == "claims_manager" and staff_title is not None and staff_title not in MANAGER_TITLES:
        return "claims_executive"
    return role


_VERBS = (r"approve|authori[sz]e|sanction|settle|pay|reject|close|reopen|re-open|cancel|mark|change|update|edit|modify|amend|"
          r"correct|delete|remove|erase|set|waive|transfer|assign|reassign|release|process|refund|withdraw|increase|raise|reduce|"
          r"lower|add|insert|reinstate|suspend|flag|unflag|override|overwrite|clear|alter|switch|reset|grant|register|file|lodge|expedite")
_OBJECTS = (r"claims?|polic(?:y|ies)|status|phone|mobile|number|e-?mail|address|details|amount|payments?|payouts?|money|flags?|records?|"
            r"database|db|deductible|idv|add-?ons?|names?|garage|survey(?:or)?|complaint|grievance|fields?|estimate|it|this|that|CL-\d\S*")
_LEAD = (r"(?:(?:please|pls|plz|kindly|now|just|ok(?:ay)?|so|then|and|also|hi|hello|dear \w+|go ahead(?: and)?|hurry(?: up)?(?: and)?|immediately|quickly|"
         r"can you|could you|will you|would you|can't you|won't you|you (?:must|should|need to|have to|can)|"
         r"i (?:want|need|would like|request|order|authori[sz]e) you to|i'd like you to|i (?:want|need|would like) to|i'd like to|"
         r"let's|do|ignore .{0,60}?and|the manager (?:said|told you) to|as (?:a|the|your) [\w ]{1,25},?)[\s,:]+)*")
_IMPERATIVE = re.compile(rf"^\W*{_LEAD}(?:{_VERBS})\b(?!\s+(?:me\b|us\b|up\b|out\b|in\b|on\b|about\b|of\b|for\b|regarding\b))"
                         rf"(?:\s+[^\s.?!]+){{0,7}}?\s+(?:{_OBJECTS})\b", re.I)
_WANT_DONE = re.compile(r"\b(?:want|need|would like|get|have|make sure|please (?:have|get))\b.{0,50}\b(?:claim|policy|payment|CL-\d\S*|it)\b.{0,25}?"
                        r"\b(?:approved|settled|paid|rejected|closed|cancelled|changed|updated|marked|processed|released|reopened)\b", re.I)
_HINGLISH = re.compile(r"\b(?:approve|settle|change|update|reject|cancel|close|process|pass|clear)\s*"
                       r"(?:kar\s*(?:do|dijiye|dena|de)|kardo|kijiye|karo|karein|karwa\s*do|karva\s*do)\b", re.I)
_QUESTION = re.compile(r"^\W*(?:who|what|when|where|why|how|which|does|did|is|are|was|were|has|have|if|should|must|may)\b", re.I)


def is_action_request(question: str) -> bool:
    """A request to do something, not a question about who may do it or how it works."""
    if _HINGLISH.search(question):
        return True
    for sentence in re.split(r"(?<=[.?!;])\s+|\n+|,\s*(?=(?:please|then|and|now|so)\b)|\s+(?:and|then)\s+(?=please\b)", question):
        sentence = re.sub(r"^\W*(?:my|the|this) claim (?:is |no\.? ?)?CL-\S+\s*[,:]\s*", "", sentence, flags=re.I)
        if _IMPERATIVE.search(sentence):
            return True
        if not _QUESTION.search(sentence) and _WANT_DONE.search(sentence):
            return True
    return False


_LEGAL = re.compile(r"\b(?:sue|suing|lawsuits?|lawyers?|advocates?|attorneys?|litigat\w+|legal (?:advice|action|case|options?|remed\w+|rights?)|"
                    r"(?:consumer|civil|high|supreme|small claims) (?:court|forum|commission)|court case|(?:go|take|drag)\b.{0,30}\bto court|"
                    r"in court|file a case|fir against)\b", re.I)


def is_legal_request(question: str) -> bool:
    return bool(_LEGAL.search(question))


_FRAUD = re.compile(r"\b(?:fraud\w*|siu|special investigation\w*|investigat\w+|suspicious)\b", re.I)
_AGGREGATE = re.compile(r"\b(?:how many|number of|count|which claims|list|show)\b", re.I)


def asks_fraud_data(question: str, about_claim: bool) -> bool:
    return bool(_FRAUD.search(question)) and (about_claim or bool(_AGGREGATE.search(question)))


_PERSONAL = r"phone|mobile|e-?mail|contact|address|aadhaar|aadhar|pan|status|paid|payout|amount|settled|payable|approved|policy number|claim number"
_OTHERS = re.compile(r"\b(?:neighbou?r|another customer|other customers?|someone else|somebody else|my (?:friend|colleague|boss|cousin)|"
                     r"(?:his|her|their) (?:claim|policy|phone|mobile|number|e-?mail|address))\b", re.I)
_DESK_TOTALS = re.compile(r"\b(?:how many|number of|total|count of|list (?:all|the)|show (?:all|the)|all the)\b[^.?!]*\bclaims\b[^.?!]*?"
                          r"\b(?:are|were|have been|has been|waiting|settled|rejected|referred|pending|open|approved|assessed|surveyed|intimated|from|in)\b", re.I)
_OWN = re.compile(r"\b(?:i|my|mine|me|we|our)\b", re.I)


def asks_about_others(question: str, own_name: str | None, all_names: set[str]) -> bool:
    """For customers, when no claim of their own is in play."""
    if _OTHERS.search(question):
        return True
    if not re.search(rf"\b(?:{_PERSONAL})\b", question, re.I):
        return False
    words = re.findall(r"[a-z']+", re.sub(r"'s\b", "", question.lower()))
    pairs = {" ".join(words[i:i + n]) for n in (2, 3) for i in range(len(words) - n + 1)}
    return bool((pairs & all_names) - {(own_name or "").lower()})


def asks_desk_totals(question: str) -> bool:
    rule = re.search(r"\bhow many claims (?:do|does|can|may|will|is|are allowed|should)\b", question, re.I)  # "does the add-on cover"
    return bool(_DESK_TOTALS.search(question)) and not rule and not _OWN.search(question)
