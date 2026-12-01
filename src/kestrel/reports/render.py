"""The message (design sections 1 and 4): plain text, every field from a source defanged, nothing tappable, at most
MAX_CHARS characters.

    Kestrel report: weekly-revenue (shop), 2026-12-07, read only
    revenue fell by 12,345.00, -8.1%, from period_a 2026-11-23 to 2026-11-29 to period_b 2026-11-30 to 2026-12-06.
    Against its seasonal expected value: gap -10,000.00, -6.6% of expected; outside normal variation (z -3.2).

    1. customer = Dunmore Foods: contribution -9,876.00, 80.0% of the gap, z -4.1. Confidence: high. [R-E2]
    2. price: contribution -1,200.00, 9.7% of the gap, z -1.1. Confidence: low (needs checking). [R-E3]

    Not checked: ...
    Evidence: R-E1 a1b2c3d4, R-E2 ... Full results are saved on this laptop.

Numbers are the tool's printed strings; only the direction word and the noise sentence are chosen by code, from the
sign of the printed change and the tool's own "within normal variation". Low is always "needs checking". "n/a" is
written "not available", so no slash reaches the message.
"""

from __future__ import annotations

from kestrel.notify.defang import defang
from kestrel.reports.recipes import NAME_CUT, Built, Finding

MAX_CHARS = 3_500  # Telegram allows 4,096
MAX_FINDINGS = 5
NOT_CHECKED = {
    "data-change": "Not checked: anything the dataset doesn't hold (margins, forecasts, causes outside these columns).",
    "usage": "Not checked: answer quality, and runs outside this laptop's trace database.",
}
NOISE = {
    "outside": "outside normal variation (z {z}).",
    "within": "not distinguishable from normal variation (z {z}).",
    "unknown": "too little history to tell it from normal variation (z not available).",
}


def _na(value: str) -> str:
    return "not available" if value == "n/a" else value


def candidate_text(raw: str) -> str:
    """`customer = <value>`: the value cut to NAME_CUT characters, then defanged (links, /commands, @names, phone
    numbers, control and bidirectional characters, line breaks)."""
    dim, sep, value = raw.partition(" = ")
    if sep:
        cut = value if len(value) <= NAME_CUT else value[: NAME_CUT - 1] + "…"
        return defang(f"{dim} = {cut}")
    return defang(raw if len(raw) <= NAME_CUT else raw[: NAME_CUT - 1] + "…")


def finding_line(i: int, f: Finding) -> str:
    label = "low (needs checking)" if f.confidence == "low" else f.confidence
    return (
        f"{i}. {candidate_text(f.candidate)}: contribution {_na(f.contribution)}, {_na(f.share)} of the gap, "
        f"z {_na(f.z)}. Confidence: {label}. [{f.evidence}]"
    )


def change_lines(built: Built) -> list[str]:
    c = built.change
    assert c is not None
    word = "fell" if c.change.startswith("-") else "did not change" if c.change.strip("0.,") == "" else "rose"
    size = "" if word == "did not change" else f" by {c.change.lstrip('-')}, {_na(c.pct)},"
    line = f"{defang(c.metric)} {word}{size} from period_a {c.period_a} to period_b {c.period_b}. [{c.evidence}]"
    noise = "unknown" if c.no_noise else "within" if c.within else "outside"
    seasonal = f"Against its seasonal expected value: gap {_na(c.gap)}, {_na(c.gap_pct)} of expected; "
    return [line, seasonal + NOISE[noise].format(z=_na(c.z))]


def header(built: Built) -> str:
    r = built.report
    return f"Kestrel report: {defang(r.name)} ({defang(r.source)}), {built.as_of.isoformat()}, read only"


def sha_prefix(sha: str, n: int = 8) -> str:
    """At least n hex characters, and always one letter: an all-digit run could read as a phone number."""
    while sha[:n].isdigit() and n < len(sha):
        n += 1
    return sha[:n]


def footer(built: Built) -> str:
    ids = ", ".join(f"{e.id} {sha_prefix(e.sha256)}" for e in built.evidence)
    return f"Evidence: {ids}. Full results are saved on this laptop."


def render(built: Built, max_chars: int = MAX_CHARS) -> str:
    r = built.report
    top: list[str] = [header(built)]
    body: list[str] = []
    if r.recipe == "data-change":
        top += change_lines(built)
        body = [finding_line(i, f) for i, f in enumerate(built.findings[:MAX_FINDINGS], 1)]
        if not body:
            body = ["No candidates: the tools printed none."]
    else:
        assert built.windows is not None
        top.append(f"Usage, {built.windows[0]} (and {built.windows[1]}):")
        body = [f"- {defang(label)}: {this} ({before})" for label, this, before in built.facts]
    tail = [NOT_CHECKED[r.recipe], footer(built)]
    left_out = max(0, len(built.findings) - MAX_FINDINGS) if r.recipe == "data-change" else 0
    while True:
        more = [f"{left_out} more in the local copy."] if left_out else []
        text = "\n".join([*top, "", *body, *more, "", *tail])
        if len(text) <= max_chars or not body:
            break
        body.pop()  # cut at a whole finding (or fact line)
        left_out += 1
    if len(text) > max_chars:  # the fixed parts alone are too long: cut whole lines, keep the header
        lines = text.splitlines()
        while len("\n".join(lines)) > max_chars and len(lines) > 1:
            lines.pop()
        text = "\n".join(lines)
    return text
