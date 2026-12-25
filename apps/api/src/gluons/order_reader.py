"""Reads an order message without guessing.

Every piece of the message ends up in exactly one place: an order line, the delivery day, a
courtesy, a note for the approver, or a question for a person. Nothing is dropped in silence,
because an order that looks clean but lost "deliver to the new warehouse" is worse than a review.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

UNIT_ALIASES = {
    "kg": "kg", "kgs": "kg", "kilo": "kg", "kilos": "kg",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "case": "case", "cases": "case", "cs": "case",
    "box": "box", "boxes": "box",
    "bag": "bag", "bags": "bag",
    "each": "each", "ea": "each", "unit": "each", "units": "each", "pc": "each", "pcs": "each",
}
NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "a": 1, "an": 1,
}
_QTY = r"(?:\d+(?:\.\d+)?|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"
_UNIT = "|".join(sorted(UNIT_ALIASES, key=len, reverse=True))
_ITEM = r"[A-Za-z0-9][\w\s\-/&']*?"
_LINE = re.compile(rf"^(?P<qty>{_QTY})(?:\s*x(?=\s)|(?=\s)|(?=(?:{_UNIT})\b))\s*(?:(?P<unit>{_UNIT})\b\.?\s*)?(?:of\s+)?(?P<item>{_ITEM})$", re.I)
_ITEM_FIRST = re.compile(rf"^(?P<item>[A-Za-z][\w\-/&' ]*?)(?:\s*:\s*|\s+[x×–—-]\s+)(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>{_UNIT})?$", re.I)
_NOT_ITEMS = re.compile(r"^(?:tel|telephone|phone|mobile|cell|fax|ref|reference|po|p\.o|purchase order|invoice|order|account|acct|total|subtotal|vat|tax|zip|postcode)\b", re.I)

_WEEKDAYS = {name: index for index, names in enumerate((
    ("monday", "mon"), ("tuesday", "tue", "tues"), ("wednesday", "wed"), ("thursday", "thu", "thur", "thurs"),
    ("friday", "fri"), ("saturday", "sat"), ("sunday", "sun"))) for name in names}
_MONTHS = {name: index for index, names in enumerate((
    ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",), ("june", "jun"), ("july", "jul"),
    ("august", "aug"), ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"), ("december", "dec")), start=1) for name in names}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DAY = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_DATE = (
    r"(?P<iso>\d{4}-\d{2}-\d{2})|(?P<rel>today|tomorrow)|"
    rf"(?:(?:{_DAY})\s+)?(?:(?:the\s+)?(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m1>{_MONTH})|(?P<m2>{_MONTH})\.?\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?)(?:\s+(?P<y>\d{{4}}))?|"
    r"(?P<slash>\d{1,2}/\d{1,2}(?:/\d{2,4})?)|"
    rf"(?P<day>{_DAY})"
)
_TIME = (r"(?:in the\s+)?(?:first thing|(?:early |late )?(?:morning|afternoon|evening)|noon|midday|lunchtime|end of (?:the )?day|eod|close of business|cob)|"
         r"(?:(?:before|by|after|around|at)\s+)?\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)")
_DELIVER = r"(?:(?:please|pls|kindly)\s+)?(?:for\s+|we\s+|i\s+|to be\s+|must be\s+|can you\s+|could you\s+)?(?:deliver(?:y|ed)?|ship(?:ped|ping|ment)?|dispatch(?:ed)?|send(?: it| them| this| everything)?|need(?:ed)?(?: it| them| this| these| everything)?|arriv(?:e|ing|al)|required|wanted|due)"
_WHEN = re.compile(
    rf"(?:^|\s)(?P<lead>{_DELIVER})?\s*(?:(?:date|day)\s*(?:is)?)?\s*[:\-]?\s*(?:(?:is\s+|to arrive\s+)?(?P<prep>on|by|for|before|after|from|this|next|last|every|until|no later than|not later than)\s+)?"
    rf"(?:(?P<prep2>this|next|last|every)\s+)?(?:(?P<t1>{_TIME})\s+(?:on\s+)?)?(?:{_DATE})(?:\s+(?:at\s+)?(?P<t2>{_TIME}))?$", re.I)
_SOON = re.compile(rf"(?:^|\s)(?:{_DELIVER}\s+)?(?:asap|a\.s\.a\.p|as soon as (?:possible|you can)|urgent(?:ly)?|right away)$", re.I)

_LEAD = re.compile(
    r"^(?:(?:and|also|plus|then|ok|okay|so|just|pls|please|kindly)\s+|"
    r"(?:can|could|may|might|would)\s+(?:i|we|you)\s+(?:please\s+)?(?:get|have|order|send(?:\s+(?:me|us|over))?|do|deliver|bring)\s+|"
    r"(?:i|we)(?:'d|\s+would)\s+like\s+(?:to\s+(?:order|get|have)\s+)?|(?:i|we)(?:'ll|\s+will)\s+(?:take|have|need)\s+|"
    r"(?:i|we)\s+(?:need|want|require)\s+|(?:i|we)\s+(?:want|need)\s+to\s+order\s+|"
    r"(?:order|send|deliver|get|need|want|bring|ship)\s+(?:me\s+|us\s+|over\s+)?|(?:our|my|the|this week's|today's)?\s*order(?:\s+is)?\s*:?\s+|add\s+)", re.I)
_TRAIL = re.compile(r"\s+(?:please|pls|thanks|thank you|if possible|for us|for me)$", re.I)

_GREETING = re.compile(r"^(?:hi|hiya|hello|hey|dear|greetings|good (?:morning|afternoon|evening|day)|morning|afternoon)\b(?P<rest>.*)$", re.I)
_SIGN_OFF = re.compile(
    r"^(?:(?:many |with |kind |best |warm |kindest |warmest )*(?:thanks|thank you|thx|ta|regards|wishes|cheers|sincerely|best)"
    r"(?: (?:so much|very much|again|a lot|in advance|and regards|for your help|for everything|guys|all|team|both))*|yours(?: sincerely| faithfully| truly)?|"
    r"all the best|take care|talk soon|speak soon)$", re.I)
_COURTESY = re.compile(
    r"^(?:(?:i )?hope (?:you(?:'re| are)|all is|this finds you|everyone is|you had).{0,40}|have a (?:great|good|nice|lovely) \w+(?: ahead)?|"
    r"please confirm(?: (?:receipt|the order|this order|this|by email|when received))*|(?:please )?let (?:me|us) know if (?:you have |there are )?any (?:questions|problems|issues)|"
    r"(?:much|really|greatly) appreciated|(?:i )?appreciate it|looking forward to (?:it|hearing from you|your reply)|merry christmas|happy (?:new year|holidays|friday|monday)|"
    r"(?:here is|here's|this is|please find|find|see|below is|attached is|please see)?\s*(?:below |attached )?(?:our|my|the|a|this|today's|this week's|next)?\s*"
    r"(?:new |weekly |daily |latest |next |standard )?(?:order|purchase order|items?|list|products?)(?: (?:below|attached|for you|for this week|as follows|is as follows|from us))*|"
    r"(?:we|i)(?:'d| would) like to (?:place|order|make)(?: (?:an|a|the|our))?(?: new)?(?: order)?(?: for)?(?: the)?(?: following)?|(?:please )?(?:send|order|supply|deliver)(?: us| me)?(?: the)?(?: following)?|"
    r"(?:we|i) need(?: the following)?|the following|as follows|sent from my \w+(?: \w+)?|get outlook for \w+|yes|ok|okay|please)$", re.I)
_HEADER = re.compile(r"^(?:from|to|cc|date|sent|subject|attn|attention)\s*:", re.I)
_REFERENCE = re.compile(r"^(?:(?:our|your|customer|my)\s+)?(?:po|p\.o\.?|purchase order|order (?:no|number|ref)|reference|ref)\b\.?\s*(?:no\.?|number|ref|#|:)*\s*(?P<ref>#?[A-Za-z0-9][\w\-/]*\d[\w\-/]*)$", re.I)
_QUOTE_START = re.compile(r"^(?:on .{4,120} wrote:?|-{2,}\s*(?:original|forwarded) message\s*-*|begin forwarded message:?|_{10,})$", re.I)
_CONTACT = re.compile(
    r"(?:https?://|www\.|@[\w-]+\.\w)|^(?:(?:tel|telephone|phone|mobile|cell|fax|t|m|p|e|email|w)\b\s*[:.]?\s*)?\+?[\d\s().\-]{7,}$|"
    r"\b(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|blvd|boulevard|suite|unit|floor|way|square|plaza|court|highway|hwy|parkway|po box)\b\.?|"
    r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b|\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.I)

# Words that ask for something. A name, a greeting or a signature doesn't have them.
_ASKING = re.compile(r"\b(?:also|too|ps|p\.s|no|not|never|add|need|needs|want|please|pls|send|order|ship|bring|deliver|get|give|make|can|could|would|if|but|only|unless|approve|confirm)\b", re.I)

# Words that change what the customer is asking for. They stop a line from passing as a courtesy or a signature,
# and pick the wording of the question. Anything else that isn't understood is still a question.
_TOPICS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("asks to stop or cancel something", re.compile(r"\b(?:cancel|cancell?ed|stop|hold off|don'?t|do not|remove|without|skip|except|ignore|disregard|void)\b", re.I)),
    ("may change an earlier order", re.compile(r"\b(?:instead|change|amend|update|replace|swap|substitute|correction|actually|previous|earlier|yesterday|already|last order|existing order)\b", re.I)),
    ("refers to a past or usual order", re.compile(r"\b(?:same|usual|repeat|again|last (?:week|month|time)|standing|regular|as before)\b", re.I)),
    ("mentions where to deliver", re.compile(r"\b(?:address|warehouse|location|site|branch|store room|back door|loading|collect|pick ?up|(?:deliver|ship|send)(?: it| this| them)? to|drop (?:it )?off)\b", re.I)),
    ("mentions tax", re.compile(r"\b(?:tax|vat|gst|exempt(?:ion)?|reverse charge)\b", re.I)),
    ("mentions a price, currency or payment", re.compile(r"[$€£₹¥]|\b(?:price|priced|cost|discount|total|subtotal|usd|eur|euros?|gbp|inr|cad|aud|dollars?|rupees?|sterling|invoice|bill|pay(?:ment)?|charge|card|credit|net \d+|quote[ds]?)\b", re.I)),
    ("doesn't give an exact quantity", re.compile(r"\b(?:some|few|couple|several|more|extra|enough|half|about|around|approx(?:imately)?|roughly|as many|plenty|rest|another|dozen|double)\b", re.I)),
    ("mentions a delivery day that isn't clear", re.compile(rf"\b(?:deliver(?:y|ed)?|week|weekend|month|days?|before|until|soon|{_DAY}|{_MONTH})\b", re.I)),
)


@dataclass
class RequestedLine:
    raw: str
    quantity: float
    unit: str | None
    item_text: str


@dataclass
class Reading:
    lines: list[RequestedLine] = field(default_factory=list)
    delivery_date: str | None = None
    delivery_text: str | None = None
    notes: list[str] = field(default_factory=list)      # For the approver to see. They don't stop the order.
    questions: list[str] = field(default_factory=list)  # A person has to settle these first.
    unread: list[str] = field(default_factory=list)     # The text behind the questions, as the customer wrote it.
    ignored: list[str] = field(default_factory=list)    # Courtesies, signatures and quoted mail, kept for the record.

    def ask(self, text: str, why: str | None = None) -> None:
        if text not in self.unread:
            self.unread.append(text)
            self.questions.append(f"This {why}: '{text}'." if why else f"Could not read this line: '{text}'.")


def _plain(text: str) -> bool:
    """True when nothing in the text asks for or changes anything."""
    return _topic(text) is None and _ASKING.search(text) is None and not re.search(r"\d", text)


def _topic(text: str) -> str | None:
    return next((label for label, pattern in _TOPICS if pattern.search(text)), None)


def _clauses(line: str) -> list[str]:
    line = re.sub(rf"\b((?:{_MONTH})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?),\s*(\d{{4}})\b", r"\1 \2", line, flags=re.I)
    line = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", line)
    parts = re.split(r";|(?<=[^\s.])[.!?]+(?=\s|$)|,(?!\d)|\s+&\s+(?=\d)|\s+(?:and|plus)\s+(?=(?:also\s+)?" + _QTY + r"\s)", line, flags=re.I)
    return [part.strip(" \t.,!?") for part in parts if part and part.strip(" \t.,!?")]


def _without_quote(lines: list[str]) -> tuple[list[str], list[str]]:
    """Text the customer is answering is not a new request, so it never adds order lines."""
    for index, line in enumerate(lines):
        if _QUOTE_START.match(line) and any(item.strip() for item in lines[:index]):
            return lines[:index], [item for item in lines[index:] if item]
    return [item for item in lines if not item.startswith(">")], [item for item in lines if item.startswith(">")]


def _resolve_date(match: re.Match[str], sent: date) -> tuple[date | None, str | None]:
    """A calendar day, or why the words could mean more than one."""
    prep = {(match.group("prep") or "").lower(), (match.group("prep2") or "").lower()}
    if prep & {"last", "every", "before", "after", "from", "until"}:
        return None, "mentions a delivery day that isn't clear"
    try:
        if match.group("iso"):
            return date.fromisoformat(match.group("iso")), None
        if match.group("rel"):
            return sent + timedelta(days=0 if match.group("rel").lower() == "today" else 1), None
        if match.group("day"):
            ahead = (_WEEKDAYS[match.group("day").lower()] - sent.weekday()) % 7
            if "next" in prep or ahead == 0:
                return None, "could mean this week or next week"
            return sent + timedelta(days=ahead), None
        if match.group("slash"):
            parts = [int(item) for item in match.group("slash").split("/")]
            first, second = parts[:2]
            if first <= 12 and second <= 12 and first != second:
                return None, "has a date that could be read as day first or month first"
            month, day = (first, second) if first <= 12 else (second, first)
            year = (parts[2] + 2000 if parts[2] < 100 else parts[2]) if len(parts) == 3 else None
        else:
            month = _MONTHS[(match.group("m1") or match.group("m2")).lower()]
            day, year = int(match.group("d1") or match.group("d2")), int(match.group("y")) if match.group("y") else None
        if year is not None:
            return date(year, month, day), None
        found = date(sent.year, month, day)
        # "Jan 4" written in late December is next year. A date a few days back is a mistake to ask about.
        return (date(sent.year + 1, month, day) if (sent - found).days > 180 else found), None
    except ValueError:
        return None, "has a date that doesn't exist"


def _is_name(text: str, known: set[str]) -> bool:
    words = re.findall(r"[^\W\d_]+", text.casefold())
    return bool(words) and all(word in known for word in words)


def _is_signature(text: str) -> bool:
    """"Jo Park" or "Head Chef, Harbor Bistro". Lowercase words after "Thanks" could just as well be another item."""
    words = [word for word in text.split() if word.lower() not in {"of", "the", "and", "at", "for", "de", "&", "|", "-"}]
    return 0 < len(words) <= 6 and _plain(text) and all(word[0].isupper() or not word[0].isalpha() for word in words)


def read_order(text: str, *, subject: str = "", sent_at: datetime | None = None, today: date | None = None,
               names: Iterable[str] = ()) -> Reading:
    """Reads one message. `sent_at` is in the business's time zone, so "tomorrow" is the customer's tomorrow."""
    from gluons.core import utcnow

    reading = Reading()
    sent = sent_at.date() if sent_at is not None else today or utcnow().date()
    known = {word for name in names for word in re.findall(r"[^\W\d_]+", name.casefold()) if len(word) > 1}
    dates: dict[date, str] = {}
    raw_lines = [re.sub(r"\s+", " ", line.replace("’", "'")).strip() for line in re.split(r"\r\n|\r|\n", text)]
    lines, quoted = _without_quote(raw_lines)
    reading.ignored += quoted

    def take_line(clause: str, match: re.Match[str]) -> None:
        quantity = match.group("qty").lower()
        reading.lines.append(RequestedLine(clause, float(NUMBER_WORDS.get(quantity, quantity)),
                                           UNIT_ALIASES.get((match.group("unit") or "").lower()), match.group("item").strip()))

    signature = False
    for line in lines:
        if not line:
            continue
        if line in {"--", "__", "- -", "***"}:
            signature = True
            continue
        body = re.sub(r"^(?:[-*•·]|\d{1,2}[.)](?=\s))\s*", "", line)
        if re.search(r"\d,\d{1,2}(?!\d)", body):
            reading.ask(body, "has a number that could be read two ways")
            continue
        if _HEADER.match(body):
            (reading.notes.append(f"The message says: '{body}'.") if body.lower().startswith("att") else reading.ignored.append(body))
            continue
        if signature and _CONTACT.search(body) and _topic(re.sub(_CONTACT, "", body)) is None and not re.match(rf"^{_QTY}\s*(?:{_UNIT})\b", body, re.I):
            reading.ignored.append(body)
            continue
        for clause in _clauses(body):
            rest = clause.strip(" :-")
            if not rest:
                continue
            reference = _REFERENCE.match(rest)
            if reference:
                reading.notes.append(f"Customer's own order number: {reference.group('ref')}.")
                continue
            if _SIGN_OFF.match(rest):
                reading.ignored.append(rest)
                signature = True
                continue
            rest = _TRAIL.sub("", rest)
            soon = _SOON.search(rest)
            if soon:
                reading.notes.append(f"Asked for as soon as possible: '{clause}'.")
                rest = rest[:soon.start()].strip(" :-")
            when = _WHEN.search(rest)
            if when:
                day, problem = _resolve_date(when, sent)
                before = rest[:when.start()].strip(" :-")
                quantity_only = re.fullmatch(_QTY + rf"(?:\s*(?:{_UNIT}))?", before, re.I)
                if quantity_only:
                    problem = "mentions a delivery day that isn't clear"
                elif day is not None and day < sent:
                    problem = "asks for a day that has passed"
                elif day is not None and (day - sent).days > (366 if when.group("iso") or when.group("y") else 180):
                    problem = "asks for a day that is a long way off"
                if problem or day is None:
                    reading.ask(clause, problem)
                else:
                    dates.setdefault(day, clause)
                    if when.group("t1") or when.group("t2"):
                        reading.notes.append(f"Time asked for: '{clause}'.")
                rest = re.sub(rf"\s*\b{_DELIVER}$", "", before, flags=re.I).strip(" :-") if before else ""
            if not rest:
                continue
            if _COURTESY.match(rest) and not (re.match(r"(?:i )?hope", rest, re.I) and not _plain(rest)):
                reading.ignored.append(rest)
                continue
            greeting = _GREETING.match(rest)
            if greeting:
                name = greeting.group("rest").strip(" ,")
                if not name or (len(name.split()) <= 4 and _plain(name)):
                    reading.ignored.append(rest)
                    continue
                rest = name
            core, amended = rest, False
            while True:
                lead = _LEAD.match(core)
                if lead is None or not core[lead.end():]:
                    break
                amended = amended or lead.group(0).strip().lower() == "add"
                core = core[lead.end():]
            core = _TRAIL.sub("", core).strip(" :-")
            match = _LINE.match(core) or (None if _NOT_ITEMS.match(core) else _ITEM_FIRST.match(core))
            if match:
                if signature and not match.group("unit") and (_CONTACT.search(core) or float(NUMBER_WORDS.get(match.group("qty").lower(), 0) or match.group("qty")) > 9999):
                    reading.ignored.append(rest)
                    continue
                if amended and not reading.lines:
                    reading.ask(clause, "may change an earlier order")
                take_line(clause, match)
                signature = False  # The message went on after its "thanks".
                continue
            topic = _topic(rest)
            if topic is None and (_is_name(rest, known) or (signature and _is_signature(rest))):
                reading.ignored.append(rest)
                continue
            reading.ask(clause, topic)

    subject = re.sub(r"\s+", " ", subject).strip()
    if subject:
        # The subject never adds a line, but it can change what the message means.
        concern = next((label for label, pattern in _TOPICS[:5] if pattern.search(subject)), None)
        if concern is None and re.search(rf"\b{_QTY}\s*(?:{_UNIT})\b", subject, re.I):
            concern = "has an order line only in the subject"
        if concern is None and not dates and re.search(rf"\b(?:{_DATE})\b", subject, re.I):
            concern = "mentions a delivery day only in the subject"
        if concern:
            reading.ask(f"Subject: {subject}", concern)
    if len(dates) > 1:
        reading.ask(" / ".join(dates.values()), "asks for more than one delivery day")
    elif dates:
        day, reading.delivery_text = next(iter(dates.items()))
        reading.delivery_date = day.isoformat()
    return reading
