"""The presentation tool profile and the evidence store (docs/presentation-copilot-design.md 2.4 and 5.1).

The profile is a fresh registry built from an allowlist of six names: the 5 kestrel-data tools and a `read_file`
limited to the brief's own folder. It is never the default registry with tools removed, so a tool added to the
default later can't leak in. Nothing in it needs approval.

Every data-tool result is evidence: the tool, its arguments, the full result text and its SHA-256, under an id
`P-E<n>` (prep) or `L-E<n>` (live). kestrel-data stamps `[E<n>]` per process; the store rewrites the stamp with
the prefix before anyone (model or code) sees the result, so prep and live ids never collide.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from kestrel.tools import ToolRegistry

DATA_TOOLS = (
    "data__describe_dataset",
    "data__query",
    "data__compare_periods",
    "data__detect_anomalies",
    "data__decompose_change",
)
ALLOWLIST = (*DATA_TOOLS, "read_file")
ANALYSIS = ("compare_periods", "decompose_change", "detect_anomalies")  # the only results that support a number
PROFILE_VERSION = "present-profile-1"
READ_FILE_SCOPE = "the brief's folder only, no subfolders' escape, no .env"
_STAMP = re.compile(r"^\[E(\d+)\] (data__\w+)")


@dataclass
class Evidence:
    id: str  # "P-E3"
    tool: str  # "decompose_change" (without data__)
    args: dict[str, Any]
    result: str  # the full result, stamp included
    sha256: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Evidence:
        ev = cls(str(d["id"]), str(d["tool"]), dict(d["args"]), str(d["result"]), str(d["sha256"]))
        if hashlib.sha256(ev.result.encode("utf-8")).hexdigest() != ev.sha256:
            raise ValueError(f"evidence {ev.id}: the stored result doesn't match its SHA-256")
        return ev


class BudgetSpent(Exception):
    """The model used its tool-call budget."""


class EvidenceStore:
    """Calls the data tools over one data folder and keeps every result as evidence."""

    def __init__(self, folder: Path, prefix: str, budget: int | None = None):
        from kestrel.data.tools import DataTools

        if prefix not in ("P", "L"):
            raise ValueError("prefix is P (prep) or L (live)")
        self.prefix = prefix
        self.tools = DataTools(folder)
        self.items: dict[str, Evidence] = {}
        self.budget = budget  # model calls left (None: no limit); code's own calls don't count
        self._lock = threading.Lock()

    def call(self, tool: str, args: dict[str, Any], *, by_model: bool = False) -> str:
        """Run a data tool (name without data__); raises kestrel.data.engine.DataError like the tool."""
        if by_model:
            self.spend()
        raw = self.tools.call(tool, args)
        m = _STAMP.match(raw)
        if not m:  # every successful result starts with its stamp (kestrel.data.tools)
            raise RuntimeError(f"{tool}: result has no evidence stamp")
        ev_id = f"{self.prefix}-E{m.group(1)}"
        result = f"[{ev_id}] {m.group(2)}" + raw[m.end() :]
        ev = Evidence(ev_id, tool, dict(args), result, hashlib.sha256(result.encode("utf-8")).hexdigest())
        with self._lock:
            self.items[ev_id] = ev
        return result

    def spend(self) -> None:
        with self._lock:
            if self.budget is not None:
                if self.budget <= 0:
                    raise BudgetSpent("the tool-call budget is used up; answer from the evidence you have")
                self.budget -= 1

    def get(self, ev_id: str) -> Evidence | None:
        return self.items.get(ev_id)


def _read_file_in(folder: Path, store: EvidenceStore | None) -> Any:
    root = Path(folder).resolve()

    def read_file(path: str) -> str:
        """Read a text file from the presentation brief's own folder (read only). Long files are truncated.

        Args:
            path: File name inside the brief's folder, e.g. "notes.md".
        """
        if store is not None:
            store.spend()
        normalized = path.replace("\\", "/")
        if Path(normalized).anchor or re.match(r"^[A-Za-z]:", normalized):
            raise PermissionError("absolute paths are not allowed; use a file name in the brief's folder")
        target = (root / normalized).resolve()
        if not target.is_relative_to(root):
            raise PermissionError("only files in the brief's own folder can be read")
        if target.name.lower().startswith(".env"):
            raise PermissionError(".env files are off limits")
        return target.read_text(encoding="utf-8", errors="replace")

    return read_file


def build_registry(store: EvidenceStore, brief_folder: Path) -> ToolRegistry:
    """The six tools, and nothing else. Model calls go through the store, so they become evidence and count
    against its budget."""
    from kestrel.data.engine import DataError
    from kestrel.data.tools import register

    registry = ToolRegistry()

    def call(tool: str, args: dict[str, Any]) -> str:
        try:
            return store.call(tool, args, by_model=True)
        except BudgetSpent as e:
            raise DataError(str(e)) from None

    register(registry, call, guide=False)  # the plain descriptions: the agent's guidance isn't the copilot's
    registry.register(_read_file_in(brief_folder, store), capabilities={"reads_local", "reads_untrusted"})
    if tuple(sorted(registry.tools)) != tuple(sorted(ALLOWLIST)):  # the allowlist is the profile
        raise RuntimeError(f"the presentation profile must hold exactly {ALLOWLIST}, got {sorted(registry.tools)}")
    return registry


def describe(registry: ToolRegistry) -> dict[str, Any]:
    """For the mode's fingerprint: the six tools' schemas, tiers and capabilities."""
    import json

    tools = sorted(
        ({"schema": t.schema, "risk": t.risk, "capabilities": sorted(t.capabilities)} for t in registry.tools.values()),
        key=lambda t: json.dumps(t, sort_keys=True),
    )
    return {
        "version": PROFILE_VERSION,
        "names": list(ALLOWLIST),
        "tools": hashlib.sha256(json.dumps(tools, sort_keys=True).encode("utf-8")).hexdigest()[:12],
        "read_file": READ_FILE_SCOPE,
    }
