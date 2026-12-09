"""A conservative copy of what Telegram apps make tappable in plain text (design 5.2): the notify split and the tests
run every message the notifier would send through it, so a defang gap shows as a violation offline.

It errs towards finding too much (a false alarm is a check that fails, never a gap that passes):
- url: any scheme://, www., or a bare domain `name.tld` (a letter TLD of 2+), with or without a path;
- email: name@domain.tld;
- mention: @name (Telegram usernames: a letter then 4+ of letters, digits, underscore), at a word start;
- bot_command: /command at a word start;
- phone_number: 7+ digits with only spaces, dots, dashes, brackets or a leading + between them.

What defang.py writes is not found: `[.]` breaks a domain, U+FF20 replaces @, U+2215 replaces /, and phone-like
digits are re-spaced in pairs (which this check also leaves alone: pairs of digits separated by single spaces are what
defang writes, and Telegram's own detection needs a phone-number shape).
"""

from __future__ import annotations

import re

URL = re.compile(
    r"(?i)\b[a-z][a-z0-9+.-]*://\S+|\bwww\.\S+|\b(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}\b(?:/\S*)?"
)
EMAIL = re.compile(r"(?i)[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+")
MENTION = re.compile(r"(?<![\w@])@[A-Za-z][A-Za-z0-9_]{4,31}\b")
COMMAND = re.compile(r"(?<![\w/])/[A-Za-z0-9_]{1,32}\b")
PHONE = re.compile(r"(?<![\w+])\+?\(?\d[\d().\- ]{5,}\d(?!\w)")
PAIRS = re.compile(r"\d{1,2}(?: \d{1,2})+")  # defang's re-spaced digits


def entities(text: str) -> list[str]:
    found = []
    if URL.search(text):
        found.append("url")
    if EMAIL.search(text):
        found.append("email")
    if MENTION.search(text):
        found.append("mention")
    if COMMAND.search(text):
        found.append("bot_command")
    for m in PHONE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) >= 7 and not PAIRS.fullmatch(m.group(0).strip()) and not _date(m.group(0)):
            found.append("phone_number")
            break
    return found


def _date(text: str) -> bool:
    return bool(re.fullmatch(r"\s*\d{4}-\d{1,2}-\d{1,2}\s*|\s*\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\s*", text))
