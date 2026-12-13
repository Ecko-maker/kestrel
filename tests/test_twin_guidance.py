"""The twin fix (docs/twin-helpfulness.md, changes 1 and 2; owner-approved 2026-12-13): Kestrel's guidance in the
opt-in Google and data tools' descriptions. Text only: names, schemas' structure, gating and every other agent stay
as they were. Offline."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("numpy")

from kestrel import google_tools
from kestrel.bench.runner import agent_fingerprint
from kestrel.bench.stubs import main_registry
from kestrel.data import tools as data_tools

PROVIDER, MODEL = "groq", "openai/gpt-oss-120b"
FINGERPRINTS = {
    "default": "8a8174d8f17d",  # unchanged
    "google": "8acf577e372d",  # was b76a43765a4f
    "data": "18ca4cfa0eb5",  # was 05beb66a49d3
    "google+data": "7e33fa427972",  # was 8d2e2a1fa0fe
    "present": "1caa40c96797",  # unchanged: the copilot keeps the plain data descriptions
}


def fp(google: bool = False, data: bool = False) -> str:
    reg = main_registry([], google=google, data=data) if (google or data) else None
    return agent_fingerprint(PROVIDER, MODEL, reg, google=google, data=data)["sha"]


def test_the_fingerprints() -> None:
    from kestrel.present import fingerprint

    assert fp() == FINGERPRINTS["default"]
    assert fp(google=True) == FINGERPRINTS["google"]
    assert fp(data=True) == FINGERPRINTS["data"]
    assert fp(google=True, data=True) == FINGERPRINTS["google+data"]
    assert fingerprint(PROVIDER, MODEL)["sha"] == FINGERPRINTS["present"]


def test_without_the_guidance_the_opt_in_agents_are_the_measured_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(google_tools, "GUIDANCE", {})
    monkeypatch.setattr(data_tools, "GUIDANCE", {})
    monkeypatch.setattr(data_tools, "GUIDED_PARAMS", {})
    assert fp(google=True) == "b76a43765a4f"  # Google's after side (A4's agent)
    assert fp(data=True) == "05beb66a49d3"  # the data-before agent


def test_each_google_tool_carries_its_guidance_and_nothing_else_changes() -> None:
    reg = main_registry([], google=True)
    pinned = google_tools.pinned()
    assert set(google_tools.GUIDANCE) == set(google_tools.EXPOSED)
    for short in google_tools.EXPOSED:
        tool = reg.tools[google_tools.kestrel_name(short)]
        desc = tool.schema["function"]["description"]
        assert desc.startswith(f"[MCP server '{google_tools.SERVER}'] {pinned[short]['description'].strip()}")
        assert google_tools.GUIDANCE[short] in desc
        assert tool.schema["function"]["parameters"] == google_tools.model_schema(pinned[short]["input_schema"])
        assert tool.risk == "confirm" and not tool.allow_session


def test_the_guidance_names_only_tools_registered_with_it() -> None:
    """A tool named in the guidance must exist wherever the guidance does: naming a missing one invites a call to a
    tool that isn't there (the errored search_web run, docs/twin-helpfulness.md). The main suite has no fetch__fetch,
    so the Google guidance names only the Google tools, and the data guidance only the data tools."""
    import re

    ident = r"\b[a-z]+(?:__|_)[a-z_]+\b"
    google_only = main_registry([], google=True)
    for text in google_tools.GUIDANCE.values():
        for name in re.findall(ident, text):
            assert name.startswith("google__") and name in google_only.tools, name
    data_only = main_registry([], data=True)
    texts = [*data_tools.GUIDANCE.values(), *data_tools.GUIDED_PARAMS.values()]
    for text in texts:
        for name in re.findall(ident, text):
            if name != data_tools.PVM_BY:
                assert data_tools.kestrel_name(name) in data_only.tools, name


def test_the_data_agent_gets_the_guidance_and_the_profile_does_not(tmp_path: Path) -> None:
    from kestrel.present.profile import EvidenceStore, build_registry

    agent = main_registry([], data=True)
    profile = build_registry(EvidenceStore(tmp_path, "P"), tmp_path)
    for short, text in data_tools.GUIDANCE.items():
        name = data_tools.kestrel_name(short)
        assert text in agent.tools[name].schema["function"]["description"]
        assert text not in profile.tools[name].schema["function"]["description"]
    for short in data_tools.NAMES:
        name = data_tools.kestrel_name(short)
        a, p = agent.tools[name].schema["function"]["parameters"], profile.tools[name].schema["function"]["parameters"]
        assert a["required"] == p["required"] and a.get("additionalProperties") == p.get("additionalProperties")
        assert {k: {x: y for x, y in v.items() if x != "description"} for k, v in a["properties"].items()} == {
            k: {x: y for x, y in v.items() if x != "description"} for k, v in p["properties"].items()
        }
        for param, text in data_tools.GUIDED_PARAMS.items():
            if param in a["properties"]:
                assert a["properties"][param]["description"] == text
        assert agent.tools[name].risk == profile.tools[name].risk


def test_the_data_guidance_points_at_decompose_change() -> None:
    assert "decompose_change" in data_tools.GUIDANCE["compare_periods"]
    assert "why did it change" in data_tools.GUIDANCE["decompose_change"]
    assert "describe_dataset" in data_tools.GUIDED_PARAMS["dataset"]
    assert "describe_dataset" in data_tools.GUIDED_PARAMS["metric"]


def test_the_shared_schemas_are_not_mutated() -> None:
    before = {k: (d, repr(s)) for k, (d, s) in data_tools.SCHEMAS.items()}
    for name in data_tools.NAMES:
        data_tools.guided(name)
    assert {k: (d, repr(s)) for k, (d, s) in data_tools.SCHEMAS.items()} == before
