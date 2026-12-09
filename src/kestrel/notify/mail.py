"""Stage 3's reading and rules (docs/notifications-design.md section 4; owner decisions 2026-11-13 and 2026-12-08).

Pure functions, no I/O: the email watcher (email_watch.py) feeds them the server's text.

**Reading workspace-mcp 2.3.0's replies, strictly.** Its text copies header values as they are, so a subject can
imitate the reply's own lines. The parsers check the whole shape (counts, line order, fixed prefixes) and refuse the
reply (`Unreadable`) if anything doesn't fit; nothing in a refused reply is used.

**Sender authentication: the raw read (owner decision 2026-12-08).** The server's header summary never includes
`Authentication-Results`, so the watcher reads each new message with `body_format="raw"`: the original message,
whose topmost `Authentication-Results` header is the one Gmail itself adds on arrival (every header a sender writes
sits below Gmail's own). Only that topmost header counts, only if its authserv-id is `mx.google.com`, and only if a
`Received: ... by mx.google.com` line (Gmail's arrival line) sits above it; every other copy (forged ones in the
sender's part of the message included) is ignored. It passes on `dmarc=pass` aligned with the
From domain, or `dkim=pass` from the From domain or a parent of it; anything else is a failed check. The summary's
From must equal the raw message's From, or the reply is refused. Until the owner's live check (`kestrel notify
check-email`) confirms the raw reply carries Gmail's header, no check passes (email_watch.py).

**The ceiling** comes only from sender facts (your VIP list, your calendar contacts, your Sent mail, Gmail's
authentication, bulk headers and categories), never from the words. The triage model can only choose at or below it.
"""

from __future__ import annotations

import email
import email.policy
import html
import re
from dataclasses import dataclass, field
from email.headerregistry import Address
from html.parser import HTMLParser

from kestrel.notify.defang import defang

LEVELS = ("none", "digest", "quiet", "push")  # low to high
REASONS = ("deadline", "meeting", "payment", "personal", "reply_needed", "other")
BODY_MAX = 1500
NAME_MAX = 40
SUBJECT_MAX = 120
GOOGLE = "mx.google.com"
BULK_CATEGORIES = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES", "CATEGORY_FORUMS"}
LABEL = "📨 Email"
DIGEST_LABEL = "📨 Digest"
FOOTER = "Text from the email, not from Kestrel. Kestrel hasn't acted on it."
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")

RULE_TEXT = {
    "vip": "VIP sender",
    "vip_unauth": "unknown sender",
    "vip_unconfirmed": "VIP sender, sender check not set up yet (kestrel notify check-email)",
    "contact": "calendar contact",
    "written_to": "you've written to them",
    "bulk": "bulk mail",
    "unknown": "unknown sender",
}


class Unreadable(ValueError):
    """The reply as a whole can't be trusted; nothing in it is used."""


def rank(level: str) -> int:
    return LEVELS.index(level)


def capped(level: str, ceiling: str) -> str:
    return level if rank(level) <= rank(ceiling) else ceiling


# --- search_gmail_messages (include_headers=True) -----------------------------------------------------------------


@dataclass(frozen=True)
class Hit:
    id: str
    thread_id: str
    labels: frozenset[str] = frozenset()
    headers: bool = True  # False: the server couldn't fetch this one's metadata


@dataclass
class SearchPage:
    hits: list[Hit]
    next_token: str | None = None


ID = r"[A-Za-z0-9]{1,64}"
FOUND = re.compile(r"Found (\d+) messages matching '(?P<query>.*)':")
NO_MESSAGES = re.compile(r"No messages found for query: '.*'")
NUMBERED = re.compile(rf"  (?P<n>\d+)\. Message ID: (?P<id>{ID})")
WEB = re.compile(rf"     Web Link: https://mail\.google\.com/mail/u/0/#all/(?P<id>{ID})")
THREAD = re.compile(rf"     Thread ID: (?P<id>{ID})")
THREAD_LINK = re.compile(rf"     Thread Link: https://mail\.google\.com/mail/u/0/#all/(?P<id>{ID})")
LABELS = re.compile(r"     Labels: (?P<labels>[A-Za-z0-9_, -]*)")
PAGINATION = re.compile(
    r"📄 PAGINATION: To get the next page, call search_gmail_messages again with page_token='(?P<token>[A-Za-z0-9_-]+)'"
)
USAGE = (
    "💡 USAGE:",
    "  • Pass the Message IDs **as a list** to get_gmail_messages_content_batch()",
    "    e.g. get_gmail_messages_content_batch(message_ids=[...])",
    "  • Pass the Thread IDs to get_gmail_thread_content() (single) or get_gmail_threads_content_batch() (batch)",
)


def parse_search(text: str) -> SearchPage:
    """One search page. Only ids and labels are taken: subjects and senders come from each message's own read."""
    if NO_MESSAGES.fullmatch(text):
        return SearchPage([])
    lines = text.split("\n")
    head = FOUND.fullmatch(lines[0]) if lines else None
    if head is None or lines[1:3] != ["", "📧 MESSAGES:"]:
        raise Unreadable("not a search reply")
    token = None
    if (m := PAGINATION.fullmatch(lines[-1])) and lines[-2] == "":
        token = m.group("token")
        lines = lines[:-2]
    if tuple(lines[-len(USAGE) :]) != USAGE:
        raise Unreadable("the search reply doesn't end as expected")
    body = lines[3 : -len(USAGE)]
    hits: list[Hit] = []
    i = 0
    while i < len(body):
        m = NUMBERED.fullmatch(body[i])
        if m is None or int(m.group("n")) != len(hits) + 1:
            raise Unreadable("a result doesn't start where one ended")
        mid = m.group("id")
        i += 1
        labels: frozenset[str] = frozenset()
        ok = True
        if i < len(body) and body[i] == "     Headers: unavailable (metadata fetch failed)":
            ok = False
            i += 1
        else:
            fixed = body[i : i + 3]
            if (
                len(fixed) != 3
                or not fixed[0].startswith("     Subject: ")
                or not fixed[1].startswith("     From: ")
                or not fixed[2].startswith("     Date: ")
            ):
                raise Unreadable("a result's headers aren't in the expected order")
            i += 3
            if i < len(body) and (lm := LABELS.fullmatch(body[i])):
                labels = frozenset(x.strip() for x in lm.group("labels").split(",") if x.strip())
                i += 1
        tail = body[i : i + 4]
        if (
            len(tail) != 4
            or not (w := WEB.fullmatch(tail[0]))
            or w.group("id") != mid
            or not (t := THREAD.fullmatch(tail[1]))
            or not (tl := THREAD_LINK.fullmatch(tail[2]))
            or tl.group("id") != t.group("id")
            or tail[3] != ""
        ):
            raise Unreadable("a result doesn't end as expected")
        hits.append(Hit(mid, t.group("id"), labels, ok))
        i += 4
    if int(head.group(1)) != len(hits):
        raise Unreadable("the result count doesn't match the results found")
    return SearchPage(hits, token)


# --- get_gmail_message_content ------------------------------------------------------------------------------------

RAW_MARK = "\n\n--- RAW MIME ---\n"
SUMMARY_FIRST = ("Subject: ", "From: ", "Date: ")
SUMMARY_OPTIONAL = ("Reply-To: ", "Message-ID: ", "In-Reply-To: ", "References: ")
SUMMARY_LAST = ("List-Unsubscribe: ", "Precedence: ", "List-Id: ")


def _summary(lines: list[str]) -> dict[str, str]:
    """The server's header summary (_format_message_header_lines), in its fixed order."""
    if len(lines) < 5 or [line[: len(p)] for line, p in zip(lines, SUMMARY_FIRST, strict=False)] != list(SUMMARY_FIRST):
        raise Unreadable("the header summary doesn't start as expected")
    found = {p[:-2]: line[len(p) :] for line, p in zip(lines, SUMMARY_FIRST, strict=False)}
    rest = lines[3:]
    order = list(SUMMARY_OPTIONAL)
    while rest and (p := next((p for p in order if rest[0].startswith(p)), None)):
        found[p[:-2]] = rest.pop(0)[len(p) :]
        order = order[order.index(p) + 1 :]
    if len(rest) < 2 or not rest[0].startswith("To: ") or not rest[1].startswith("Cc: "):
        raise Unreadable("the header summary has no To and Cc lines where expected")
    rest = rest[2:]
    order = list(SUMMARY_LAST)
    while rest and (p := next((p for p in order if rest[0].startswith(p)), None)):
        found[p[:-2]] = rest.pop(0)[len(p) :]
        order = order[order.index(p) + 1 :]
    if rest:
        raise Unreadable("the header summary has unexpected lines")
    return found


@dataclass(frozen=True)
class Sender:
    address: str | None  # lower-cased; None if the From header isn't one plain address
    name: str


@dataclass
class Message:
    id: str
    sender: Sender
    subject: str
    bulk_headers: bool  # List-Unsubscribe present
    authenticated: bool  # Gmail's own check passed (see the module docstring)
    gmail_header: bool  # Gmail's own Authentication-Results header is there at all (the live check counts these)
    body: str = field(repr=False)  # the first BODY_MAX characters of the text: only ever for the triage model


def _sender(value: str) -> Sender:
    try:
        parsed = email.message_from_string(f"From: {value}\n\n", policy=email.policy.default)["From"]
        addresses: tuple[Address, ...] = tuple(parsed.addresses) if parsed is not None else ()
    except Exception:
        addresses = ()
    if len(addresses) != 1:
        return Sender(None, value)
    spec = addresses[0].addr_spec.strip().lower()
    return Sender(spec if ADDRESS.fullmatch(spec) else None, addresses[0].display_name or "")


def _clauses(value: str) -> tuple[str, list[str]]:
    no_comments = re.sub(r"\([^()]*\)", " ", value)
    parts = [p.strip() for p in no_comments.split(";")]
    return parts[0].split()[0].lower() if parts[0].split() else "", parts[1:]


def _aligned(domain: str, from_domain: str) -> bool:
    domain = domain.lower().lstrip("@").rstrip(".")
    return bool(domain) and (from_domain == domain or from_domain.endswith("." + domain))


def gmail_header(headers: list[tuple[str, str]]) -> str | None:
    """The value of Gmail's own Authentication-Results header: the topmost one, if its authserv-id is mx.google.com
    and Gmail's arrival line (`Received: ... by mx.google.com`) sits above it. None otherwise."""
    names = [k.lower() for k, _ in headers]
    if "authentication-results" not in names:
        return None
    at = names.index("authentication-results")
    arrived = [
        i for i, (k, v) in enumerate(headers) if k.lower() == "received" and f"by {GOOGLE}" in " ".join(str(v).split())
    ]
    if not arrived or arrived[0] > at:  # Gmail's own header sits below its own arrival line, never above it
        return None
    top = " ".join(str(headers[at][1]).split())
    return top if _clauses(top)[0] == GOOGLE else None


def gmail_authenticated(headers: list[tuple[str, str]], from_address: str | None) -> bool:
    """True only if Gmail's own header (gmail_header) says the From domain checked out."""
    top = gmail_header(headers)
    if from_address is None or top is None:
        return False
    _, clauses = _clauses(top)
    from_domain = from_address.rsplit("@", 1)[1]
    for clause in clauses:
        words = clause.split()
        if not words or "=" not in words[0]:
            continue
        method, result = (w.lower() for w in words[0].split("=", 1))
        props = dict(w.split("=", 1) for w in words[1:] if "=" in w)
        if method == "dmarc" and result == "pass" and _aligned(props.get("header.from", ""), from_domain):
            return True
        if method == "dkim" and result == "pass":
            signer = props.get("header.d") or props.get("header.i", "").rpartition("@")[2]
            if _aligned(signer, from_domain):
                return True
    return False


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _body(message: email.message.EmailMessage) -> str:
    try:
        part = message.get_body(preferencelist=("plain", "html"))
        if part is None:
            return ""
        content = part.get_content()
        if not isinstance(content, str):
            return ""
        if part.get_content_subtype() == "html":
            reader = _Text()
            reader.feed(content)
            content = " ".join(reader.parts)
        return html.unescape(" ".join(content.split()))[:BODY_MAX]
    except Exception:
        return ""


def parse_raw(text: str, message_id: str) -> Message:
    """get_gmail_message_content(body_format="raw") for one message."""
    summary_text, mark, raw = text.partition(RAW_MARK)
    if not mark:
        raise Unreadable("no raw message in the reply")
    summary = _summary(summary_text.split("\n"))
    _head, sep, _ = raw.replace("\r\n", "\n").partition("\n\n")
    if not sep:
        raise Unreadable("the raw message has no end of headers (too long or cut)")
    parsed = email.message_from_string(raw.replace("\r\n", "\n"), policy=email.policy.default)
    assert isinstance(parsed, email.message.EmailMessage)
    try:
        raw_headers = [(k, str(v)) for k, v in parsed.items()]
    except Exception:
        raise Unreadable("the raw message's headers can't be read") from None
    froms = [v for k, v in raw_headers if k.lower() == "from"]
    if len(froms) != 1:
        raise Unreadable("the raw message doesn't have exactly one From")
    sender = _sender(froms[0])
    if _sender(summary["From"]).address != sender.address:
        raise Unreadable("the summary's From isn't the raw message's From")
    subjects = [v for k, v in raw_headers if k.lower() == "subject"]
    return Message(
        id=message_id,
        sender=sender,
        subject=subjects[0] if subjects else "",
        bulk_headers=any(k.lower() == "list-unsubscribe" for k, _ in raw_headers),
        authenticated=gmail_authenticated(raw_headers, sender.address),
        gmail_header=gmail_header(raw_headers) is not None,
        body=_body(parsed),
    )


def parse_metadata(text: str) -> tuple[Sender, str]:
    """get_gmail_message_content(format="metadata"): (sender, subject), for a digest line."""
    if RAW_MARK in text or "\n--- BODY ---\n" in text:
        raise Unreadable("not a metadata reply")
    summary = _summary(text.split("\n"))
    return _sender(summary["From"]), summary["Subject"]


# --- the rules ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Facts:
    vip: bool = False
    authenticated: bool = False
    contact: bool = False
    written_to: bool = False
    bulk: bool = False
    check_confirmed: bool = True  # False until the owner's live check: no sender check can pass then


@dataclass(frozen=True)
class Decision:
    rule: str  # a RULE_TEXT key
    ceiling: str
    final: bool  # True: the rules decided; no triage


def decide(facts: Facts) -> Decision:
    """Design 4.1's table, in its order. Words never reach this function."""
    authenticated = facts.authenticated and facts.check_confirmed
    if facts.vip and authenticated:
        return Decision("vip", "push", True)
    if facts.vip and not facts.check_confirmed:
        return Decision("vip_unconfirmed", "digest", False)
    if facts.vip:
        return Decision("vip_unauth", "digest", False)
    if facts.contact and authenticated:
        return Decision("contact", "push", False)
    if facts.written_to:
        return Decision("written_to", "quiet", False)
    if facts.bulk:
        return Decision("bulk", "none", True)
    return Decision("unknown", "digest", False)


def is_bulk(message: Message, labels: frozenset[str]) -> bool:
    return message.bulk_headers or bool(labels & BULK_CATEGORIES)


# --- the template ---------------------------------------------------------------------------------------------------


def field_text(text: str, limit: int) -> str:
    clean = defang(text).replace('"', "'").strip()
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _from(sender: Sender) -> str:
    address = defang(sender.address) if sender.address else "[address not readable]"
    name = field_text(sender.name, NAME_MAX)
    return f'"{name}" <{address}>' if name else f"<{address}>"


def _what(rule: str, sender: Sender, reason: str | None) -> str:
    what = RULE_TEXT[rule]
    if rule == "vip_unauth" and sender.address:
        what += f", claims to be {defang(sender.address)}, failed sender check"
    return f"{what} · {reason}" if reason and reason != "other" else what


def alert_text(level: str, rule: str, sender: Sender, subject: str, reason: str | None, *, repeat: str = "") -> str:
    """One email alert: the label first, the fields only after `From:` / `Subject:`, the footer last."""
    lines = [repeat] if repeat else []
    lines += [
        f"{LABEL} · {level} · {_what(rule, sender, reason)}",
        f"From: {_from(sender)}",
        f'Subject: "{field_text(subject, SUBJECT_MAX)}"',
        FOOTER,
    ]
    return "\n".join(lines)


def digest_line(rule: str, sender: Sender, subject: str, reason: str | None, note: str = "") -> str:
    extra = f"; {note}" if note else ""
    what = _what(rule, sender, reason)
    return f'- From: {_from(sender)} · Subject: "{field_text(subject, SUBJECT_MAX)}" ({what}{extra})'


def digest_text(lines: list[str], total: int, limit: int = 20) -> str:
    out = [f"{DIGEST_LABEL}: {total} email{'s' if total != 1 else ''} (from email, not from Kestrel)"]
    out += lines[:limit]
    if total > min(len(lines), limit):
        out.append(f"- and {total - min(len(lines), limit)} more in Gmail")
    out.append(FOOTER)
    return "\n".join(out)
