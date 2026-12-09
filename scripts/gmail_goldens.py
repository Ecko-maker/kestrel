"""Write tests/fixtures/gmail/*.txt: workspace-mcp 2.3.0's own `search_gmail_messages` and
`get_gmail_message_content` text for the cases in tests/fixtures/gmail/cases.json. The notifier's email parser
(kestrel.notify.mail) is tested on these files, so it is checked against the server's real output rather than a copy
of its format (as scripts/gcal_goldens.py does for the calendar).

Offline: no Google call, no sign-in, no credentials. It runs the server's undecorated tools with a fake `service`
that returns the case's messages, using the installed server's own Python (it isn't in Kestrel's venv):

    & "$env:LOCALAPPDATA\\kestrel\\workspace-mcp-2.3.0\\Scripts\\python.exe" -I scripts\\gmail_goldens.py [--check]

Every address in the cases is an example one (owner@example.com and example.org/.net domains). A raw case's `eml` is
the whole message as Gmail would store it; its headers are also what the fake metadata fetch returns.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import email
import email.policy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "gmail"
OWNER = "owner@example.com"


class _Request:
    def __init__(self, result: dict | None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error

    def execute(self) -> dict | None:
        if self.error is not None:
            raise self.error
        return self.result


class _Batch:
    def __init__(self, callback) -> None:
        self.callback = callback
        self.requests: list[tuple[str, _Request]] = []

    def add(self, request: _Request, request_id: str) -> None:
        self.requests.append((request_id, request))

    def execute(self) -> None:
        for request_id, request in self.requests:
            try:
                self.callback(request_id, request.execute(), None)
            except Exception as e:
                self.callback(request_id, None, e)


def _headers(eml: str) -> list[dict]:
    message = email.message_from_string(eml, policy=email.policy.compat32)
    return [{"name": k, "value": str(v)} for k, v in message.items()]


class _Messages:
    def __init__(self, case: dict) -> None:
        self.case = case

    def list(self, **params: object) -> _Request:
        result: dict = {"messages": [{"id": m["id"], "threadId": m["threadId"]} for m in self.case["messages"]]}
        if self.case.get("next_page_token"):
            result["nextPageToken"] = self.case["next_page_token"]
        return _Request(result)

    def get(self, userId: str, id: str, format: str, metadataHeaders: list | None = None) -> _Request:
        if self.case["tool"] == "search":
            found = next(m for m in self.case["messages"] if m["id"] == id)
            if found.get("fail"):
                return _Request(None, RuntimeError("metadata fetch failed"))
            message: dict = {"id": id, "payload": {"headers": [{"name": k, "value": v} for k, v in found["headers"]]}}
            if found.get("labelIds"):
                message["labelIds"] = found["labelIds"]
            return _Request(message)
        if format == "raw":
            raw = base64.urlsafe_b64encode(self.case["eml"].encode("utf-8")).decode("ascii").rstrip("=")
            return _Request({"id": id, "raw": raw})
        return _Request({"id": id, "payload": {"headers": _headers(self.case["eml"])}, "sizeEstimate": 1000})


class _Users:
    def __init__(self, case: dict) -> None:
        self.case = case

    def messages(self) -> _Messages:
        return _Messages(self.case)


class _Service:
    def __init__(self, case: dict) -> None:
        self.case = case

    def users(self) -> _Users:
        return _Users(self.case)

    def new_batch_http_request(self, callback) -> _Batch:
        return _Batch(callback)


def _inner(function):
    while getattr(function, "__wrapped__", None) is not None:
        function = function.__wrapped__
    return function


def render(case: dict) -> str:
    import gmail.gmail_tools as tools

    service = _Service(case)
    if case["tool"] == "search":
        return asyncio.run(
            _inner(tools.search_gmail_messages)(
                service, case["query"], OWNER, page_size=case.get("page_size", 25), include_headers=True
            )
        )
    if case["tool"] == "raw":
        return asyncio.run(
            _inner(tools.get_gmail_message_content)(
                service, case["id"], OWNER, body_format="raw", format="full", include_headers=True
            )
        )
    return asyncio.run(_inner(tools.get_gmail_message_content)(service, case["id"], OWNER, format="metadata"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare instead of writing; exit 1 on a difference")
    args = parser.parse_args()
    import logging

    logging.disable(logging.CRITICAL)
    import importlib.metadata

    version = importlib.metadata.version("workspace-mcp")
    if version != "2.3.0":
        print(f"this is workspace-mcp {version}; the goldens are for 2.3.0")
        return 2
    cases = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
    stale = []
    for name, case in cases.items():
        text = render(case)
        path = FIXTURES / f"{name}.txt"
        if args.check:
            if not path.exists() or path.read_bytes() != text.encode("utf-8"):
                stale.append(name)
        else:
            path.write_bytes(text.encode("utf-8"))
    if args.check:
        print("goldens up to date" if not stale else f"stale: {', '.join(stale)}")
        return 1 if stale else 0
    print(f"wrote {len(cases)} goldens to {FIXTURES.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
