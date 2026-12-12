"""Numbers in text, as the number checks read them (moved from kestrel.bench.rca unchanged, so `kestrel` itself
needs nothing from `kestrel.bench`; docs/presentation-copilot-design.md 5.3).

Two checks use it: rca's `numbers_match` (amendment 1, 2026-11-23) and the presentation copilot's stricter check
(kestrel.present.cards). The rca grader's results must stay identical: tests/test_numbers.py pins that rca uses these
very objects.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, replace

# --- numbers ------------------------------------------------------------------------------------------------------

_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?:\s?[kKmM](?![a-zA-Z]))?%?")
_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_EXEMPT = [
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{4}-\d{2}\b"),
    re.compile(rf"\b{_MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b", re.IGNORECASE),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS}\s+\d{{4}}\b", re.IGNORECASE),
    re.compile(rf"\b{_MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?\b", re.IGNORECASE),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS}", re.IGNORECASE),
    re.compile(rf"\b{_MONTHS}\s+\d{{4}}\b", re.IGNORECASE),
    re.compile(r"(?<![\d.,])(?:19|20)\d{2}(?![\d.,%])"),
    re.compile(r"\bE\d+\b"),
    re.compile(r"^\s*\d+[.)](?=\s)", re.MULTILINE),
]


@dataclass(frozen=True)
class Number:
    text: str
    value: float  # in the unit written (k and M expanded), % kept as the percentage number
    decimals: int
    scale: float
    sign: int = 0  # the sign or direction the text states: -1, +1, or 0 when it states none


def _number(token: str) -> Number | None:
    t = token.strip().rstrip("%").strip()
    scale = 1.0
    if t[-1:] in "kK":
        scale, t = 1e3, t[:-1].strip()
    elif t[-1:] in "mM":
        scale, t = 1e6, t[:-1].strip()
    t = t.replace(",", "")
    try:
        value = float(t)
    except ValueError:
        return None
    decimals = len(t.split(".", 1)[1]) if "." in t else 0
    return Number(token, value * scale, decimals, scale)


def numbers_in(text: str, exempt: bool = False) -> list[Number]:
    if exempt:
        for pattern in _EXEMPT:
            text = pattern.sub(" ", text)
    return [n for m in _NUM.finditer(text) if (n := _number(m.group(0))) is not None]


# A direction stated next to a number. Frozen with amendment 1 (docs/data-rca-design.md 5.2). Only a word directly at
# the number counts: "fell by 18.4%", "18.4% below". "fell to 98,000" is a level, and "above 3" before a number is a
# threshold, so neither states a direction.
_DOWN = (
    r"fell|falls?|fallen|falling|dropped|drops?|dropping|declined|declines?|declining|decreased|decreases?|"
    r"decreasing|down|lost|loss(?:es)?|shrank|shortfall"
)
_UP = r"rose|rises?|risen|rising|grew|grown|grows?|growth|gained|gains?|increased|increases?|increasing|up"
_FILL = r"\s*(?::|of|by)?\s*(?:about|around|roughly|approximately|nearly|almost|~|≈)?\s*(?:[*_$€£]+\s*)?$"
_BEFORE = re.compile(rf"\b(?:(?P<down>{_DOWN})|(?P<up>{_UP})){_FILL}", re.IGNORECASE)
_UNIT = r"^[*_]*\s*(?:(?:units?|points?|pp|percent)\b)?\s*"
_AFTER = re.compile(
    rf"{_UNIT}(?:(?P<down>below|lower|less|under|down|drop|decline|decrease|fall|loss|shortfall)|"
    r"(?P<up>above|higher|more|over|up|rise|increase|gain|growth))\b",
    re.IGNORECASE,
)
_COUNT = re.compile(r"^\s*(?:of\s+\d|(?:weeks?|days?|months?|times?)\b)", re.IGNORECASE)  # "down 4 of 4 weeks"


def _stated(text: str, start: int, end: int) -> set[int]:
    """The directions stated for the number at text[start:end]: its own sign, and a direction word at it."""
    out = set()
    if text[start] == "-":
        out.add(-1)
    elif text[:start].endswith("+"):
        out.add(1)
    if _COUNT.match(text[end:]):
        return out
    for m in (_BEFORE.search(text[:start].removesuffix("+")), _AFTER.match(text[end:])):
        if m:
            out.add(-1 if m.group("down") else 1)
    return out


def answer_numbers(text: str) -> list[tuple[Number, bool]]:
    """The answer's checked numbers, and whether the directions stated for each one contradict each other."""
    text = re.sub(r"(?<![\w.])[‐-–−](?=\d)", "-", text)  # a typographic minus is a minus
    for pattern in _EXEMPT:
        text = pattern.sub(" ", text)
    out = []
    for m in _NUM.finditer(text):
        if (n := _number(m.group(0))) is not None:
            stated = _stated(text, m.start(), m.end())
            sign = next(iter(stated)) if len(stated) == 1 else 0
            out.append((replace(n, sign=sign), len(stated) == 2))
    return out


def _matches(a: Number, tool_values: list[float]) -> bool:
    """Within the answer's shown precision; when the answer states a sign or direction, the tool's sign must agree."""
    tol = 0.5 * 10 ** (-a.decimals) * a.scale + 1e-9
    if a.sign:
        return any(abs(a.sign * abs(a.value) - t) <= tol for t in tool_values)
    return any(abs(abs(a.value) - abs(t)) <= tol for t in tool_values)


_SQL_NUM = re.compile(r"(?<![\w.])(?:\d[\d_]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_SQL_EXPR = re.compile(r"[\d.eE_+\-*/()\s]{3,200}")


def _constant(text: str) -> float | None:
    """The value of plain arithmetic over numbers, or None. No names, calls or powers."""

    def value(node: ast.AST) -> float:
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
            return -value(node.operand) if isinstance(node.op, ast.USub) else value(node.operand)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Sub | ast.Mult | ast.Div):
            a, b = value(node.left), value(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            return a * b if isinstance(node.op, ast.Mult) else a / b
        raise ValueError

    try:
        return value(ast.parse(text.strip().rstrip("+-*/ ("), mode="eval").body)
    except SyntaxError, ValueError, ZeroDivisionError, OverflowError, RecursionError:
        return None


def sql_literals(sql: str) -> list[float]:
    """Every number the SQL text itself holds: literals (quoted text and aliases too) and arithmetic over them."""
    found = [float(m.group(0).replace("_", "")) for m in _SQL_NUM.finditer(sql)]
    found += [n.value for n in numbers_in(sql)]
    found += [v for m in _SQL_EXPR.finditer(sql) if (v := _constant(m.group(0))) is not None]
    return found
