"""The notifier's own read-only Google Calendar reader (docs/notifications-design.md section 6; stage 2).

A second workspace-mcp process, separate from the agent's (`--tools google`):
- started with `--tools calendar --read-only` and every calendar tool but `get_events` disabled, so its sign-in asks
  only for `calendar.readonly` (plus the sign-in scopes) and it lists exactly one tool. Anything else listed, and
  the notifier refuses to use the server;
- its own token folder, KESTREL_NOTIFY_GOOGLE_CREDENTIALS_DIR (default %LOCALAPPDATA%\\kestrel\\google-notifier).
  Refused if it is the agent's folder (KESTREL_GOOGLE_CREDENTIALS_DIR or its default), inside it, or holding it,
  and refused inside the project or the workspace. A token in it with any scope beyond calendar.readonly and the
  sign-in scopes is refused too;
- called by code, never by a model: the tool name is a constant (any other raises) and the arguments are fixed
  (primary calendar, now to now + 24 h, expanded instances, detailed, 50 a page).

With the email stage (stage 3), the same process is started with `--tools gmail calendar --read-only` and exactly the
agent's three read tools left on (`get_events`, `search_gmail_messages`, `get_gmail_message_content`; the flags are
google_tools.SERVER_ARGS), and the token may hold gmail.readonly too (a second consent at the laptop). A token without
it reads as `missing` there, so the watcher asks for `kestrel notify signin`.

Nothing here is a tool and nothing reaches an Agent. The reply holds your address; it is masked
(`google_tools.mask`) before the parser sees it, and nothing here prints or logs a reply.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kestrel.google_tools import ADDRESS, HIDDEN, PIN, SIGN_IN_LINK, SIGN_IN_SCOPES, mask, model_schema, pinned
from kestrel.google_tools import SERVER_ARGS as EMAIL_SERVER_ARGS
from kestrel.notify.settings import NotifyConfigError
from kestrel.notify.store import iso
from kestrel.tools import ExternalToolError

SERVER = "google-notifier"  # its log: logs/mcp-google-notifier.log (git-ignored; workspace-mcp logs the address)
TOOL = "get_events"
DISABLED = ("list_calendars", "query_freebusy", "start_google_auth")
SERVER_ARGS = ("--single-user", "--tools", "calendar", "--read-only", "--disabled-tools", *DISABLED)
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
ALLOWED_SCOPES = frozenset({CALENDAR_SCOPE, *SIGN_IN_SCOPES})
EMAIL_SCOPES = ALLOWED_SCOPES | {GMAIL_SCOPE}
SEARCH = "search_gmail_messages"
READ = "get_gmail_message_content"
EMAIL_TOOLS = (TOOL, SEARCH, READ)
WINDOW = timedelta(hours=24)
PAGE_SIZE = 50
MAX_PAGES = 10
STATES_FILE = "oauth_states.json"  # written by workspace-mcp when a sign-in starts; its own store skips it too
GOOGLE_LINES = ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "USER_GOOGLE_EMAIL")


SIGN_IN = "**ACTION REQUIRED: Google Authentication Needed"  # how workspace-mcp 2.3.0's sign-in request begins
SERVER_OPENED = "automatically opened in your browser"  # its words when it opened the link itself
HINTS = (  # words in the server's error -> what is shown instead of it
    (
        ("accessNotConfigured", "SERVICE_DISABLED", "has not been used in project", "is not enabled"),
        "the Google Calendar or Gmail API isn't enabled for the project, docs/google.md",
    ),
    (
        ("callback server unavailable", "already in use"),
        "its localhost sign-in page couldn't start: stop other Kestrel runs with Google tools and try again",
    ),
)


@dataclass
class SignInLink:
    url: str = field(repr=False)  # holds the client ID and the address: never printed or logged
    server_opened: bool


class SourceError(RuntimeError):
    """The notifier's server can't be used; the message says why, without the address or any secret."""


def _local_appdata() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".kestrel") / "kestrel"


def default_credentials_dir() -> Path:
    return _local_appdata() / "google-notifier"


def agent_credentials_dir(env: Mapping[str, str]) -> Path:
    """The agent's token folder, as google_tools.load_settings resolves it."""
    return Path(env.get("KESTREL_GOOGLE_CREDENTIALS_DIR", "").strip() or _local_appdata() / "google-agent").resolve()


def _overlap(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


@dataclass
class SourceSettings:
    address: str = field(repr=False)
    command: str
    args: list[str]
    env: dict[str, str] = field(repr=False)  # holds the client secret: never printed
    credentials_dir: Path
    email: bool = False  # stage 3: Gmail read too

    @property
    def tools(self) -> tuple[str, ...]:
        return EMAIL_TOOLS if self.email else (TOOL,)


def load_source_settings(
    env: Mapping[str, str], *, project: Path, workspace: Path, email: bool = False
) -> SourceSettings:
    missing = [n for n in GOOGLE_LINES if not env.get(n, "").strip()]
    if missing:
        raise NotifyConfigError(
            f"KESTREL_NOTIFY_STAGES={'email' if email else 'calendar'} needs Google set up: {', '.join(missing)} "
            "missing from .env "
            "(names in .env.example; setup in docs/google.md)."
        )
    address = env["USER_GOOGLE_EMAIL"].strip()
    if not ADDRESS.fullmatch(address):
        raise NotifyConfigError("USER_GOOGLE_EMAIL in .env must be the Google account's address (name@domain).")
    creds = Path(env.get("KESTREL_NOTIFY_GOOGLE_CREDENTIALS_DIR", "").strip() or default_credentials_dir()).resolve()
    if _overlap(creds, agent_credentials_dir(env)):
        raise NotifyConfigError(
            "KESTREL_NOTIFY_GOOGLE_CREDENTIALS_DIR is the agent's Google token folder (or inside it, or holds it). "
            f"The notifier needs its own read-only token: leave the line out (default {default_credentials_dir()}) "
            "or point it at another folder."
        )
    for name, folder in (("the project folder", project), ("the workspace", workspace)):
        if creds.is_relative_to(Path(folder).resolve()):
            raise NotifyConfigError(
                f"KESTREL_NOTIFY_GOOGLE_CREDENTIALS_DIR is inside {name}; Google tokens must live outside it "
                f"(default {default_credentials_dir()})."
            )
    command = env.get("KESTREL_GOOGLE_COMMAND", "").strip()
    flags = EMAIL_SERVER_ARGS if email else SERVER_ARGS
    args = list(flags) if command else ["--python", "3.13", PIN, *flags]
    server_env = {
        "GOOGLE_OAUTH_CLIENT_ID": env["GOOGLE_OAUTH_CLIENT_ID"].strip(),
        "GOOGLE_OAUTH_CLIENT_SECRET": env["GOOGLE_OAUTH_CLIENT_SECRET"].strip(),
        "WORKSPACE_MCP_CREDENTIALS_DIR": str(creds),
    }
    return SourceSettings(address, command or "uvx", args, server_env, creds, email)


def token_scopes(folder: Path) -> list[str] | None:
    """The scopes of the saved sign-in in the folder, or None if there is none. Reads only each token file's
    `scopes` field: nothing else in it is read into a variable that outlives this function. STATES_FILE holds no
    credential and is never opened; any other .json file must be a readable token."""
    found: set[str] = set()
    files = sorted(p for p in folder.glob("*.json") if p.name != STATES_FILE) if folder.is_dir() else []
    for path in files:
        try:
            scopes = json.loads(path.read_text(encoding="utf-8")).get("scopes")
        except OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError:
            raise SourceError(f"a file in the notifier's token folder isn't a readable token ({path.name})") from None
        if not isinstance(scopes, list):
            raise SourceError("a token in the notifier's token folder has no scopes list")
        found |= {str(s) for s in scopes}
    return sorted(found) if files else None


def check_token(folder: Path, email: bool = False) -> str:
    """'ok', 'missing', or raises SourceError for a token wider than the stages need. With the email stage, a token
    without gmail.readonly is 'missing' (the second consent hasn't happened yet)."""
    scopes = token_scopes(folder)
    if scopes is None:
        return "missing"
    allowed = EMAIL_SCOPES if email else ALLOWED_SCOPES
    extra = sorted(set(scopes) - allowed)
    if extra:
        names = ", ".join(s.rsplit("/", 1)[-1] for s in extra)
        what = "calendar.readonly and gmail.readonly" if email else "calendar.readonly"
        raise SourceError(
            f"the notifier's token has scopes beyond {what} ({names}); delete the folder "
            f"{folder} and sign in again with: kestrel notify signin"
        )
    if CALENDAR_SCOPE not in scopes:
        raise SourceError("the notifier's token can't read the calendar; sign in again with: kestrel notify signin")
    if email and GMAIL_SCOPE not in scopes:
        return "missing"
    return "ok"


SEARCH_PAGE = 25


def search_args(query: str, page_token: str | None = None, page_size: int = SEARCH_PAGE) -> dict[str, Any]:
    """The search arguments the notifier sends: a query built by code (email_watch.py), never by a model."""
    args: dict[str, Any] = {"query": query, "page_size": page_size, "include_headers": True}
    if page_token:
        args["page_token"] = page_token
    return args


def read_args(message_id: str, *, raw: bool) -> dict[str, Any]:
    """One message: the raw original (its sender check) or the header summary only (a digest line)."""
    if raw:
        return {"message_id": message_id, "body_format": "raw", "format": "full", "include_headers": True}
    return {"message_id": message_id, "format": "metadata"}


def needs_sign_in(text: str) -> bool:
    """The server answered a call with a sign-in request (it starts the reply; or the link mask is in it)."""
    from kestrel.google_tools import LINK_MASK

    return text.startswith(SIGN_IN) or LINK_MASK in text


CONTACTS_BEFORE = timedelta(days=90)
CONTACTS_AFTER = timedelta(days=30)


def page_args(
    now: datetime,
    page_token: str | None = None,
    time_min: str | None = None,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, Any]:
    """The only get_events arguments the notifier ever sends: fixed but for the clock and the page. `start`/`end`
    widen the window for the contacts read (stage 3: the last 90 and next 30 days)."""
    args: dict[str, Any] = {
        "calendar_id": "primary",
        "time_min": time_min or iso(start or now).replace("+00:00", "Z"),
        "time_max": iso(end or now + WINDOW).replace("+00:00", "Z"),
        "max_results": PAGE_SIZE,
        "detailed": True,
        "single_events": True,
    }
    if page_token:
        args["page_token"] = page_token
    return args


class CalendarSource:
    """Start the notifier's server, check it offers exactly its tools (`get_events`, and with the email stage the two
    Gmail reads) with the pinned schemas, and call them. `target` replaces the stdio process in tests (an in-process
    MCP server)."""

    def __init__(self, settings: SourceSettings, *, target: Any = None, log_dir: Path = Path("logs")):
        self.settings = settings
        self.target = target
        self.log_dir = log_dir
        self.manager: Any = None
        self.sign_in_link: SignInLink | None = None  # from the last sign-in request
        self.lock = threading.Lock()  # the calendar and email watchers share one server process

    def start(self) -> None:
        """Start the server once; a second watcher sharing this source finds it running."""
        if self.manager is not None:
            return
        from mcp import StdioServerParameters

        from kestrel.mcp_client import MCPManager

        target = self.target or StdioServerParameters(
            command=self.settings.command, args=self.settings.args, env=self.settings.env
        )
        problems: list[str] = []
        self.manager = MCPManager({SERVER: target}, on_problem=lambda _s, m: problems.append(m), log_dir=self.log_dir)
        self.manager.start()
        conn = self.manager.connections[SERVER]
        if not conn.alive:
            self.close()
            raise SourceError(f"the notifier's Google server didn't start ({mask(conn.error or '', self.address)})")
        listed = sorted(t.name for t in conn.tools)
        wanted = sorted(self.settings.tools)
        if listed != wanted:
            self.close()
            raise SourceError(
                f"the notifier's Google server offers {len(listed)} tools, not just {', '.join(wanted)}; refused"
            )
        for tool in conn.tools:
            if model_schema(tool.input_schema or {}) != model_schema(pinned()[tool.name]["input_schema"]):
                self.close()
                raise SourceError(f"{tool.name} differs from the pinned {PIN} schema; refused (re-check the pin)")

    def check(self) -> str:
        """'ok' or 'missing' (no sign-in yet); raises SourceError for a token wider than the stages need."""
        return check_token(self.settings.credentials_dir, self.settings.email)

    @property
    def address(self) -> str:
        return self.settings.address

    def call(self, tool: str, args: dict[str, Any]) -> str:
        """Blocking; run it on a worker thread. The reply comes back with the address masked."""
        if tool not in self.settings.tools:
            raise SourceError(f"the notifier may only call {', '.join(self.settings.tools)}")
        if self.manager is None:
            raise SourceError("the notifier's Google server isn't started")
        full = {k: v for k, v in args.items() if k != HIDDEN} | {HIDDEN: self.address}
        try:
            with self.lock:
                text = self.manager.call(SERVER, tool, full)
        except ExternalToolError as e:  # where the sign-in request arrives; event text never does
            text = str(e)
            if SIGN_IN not in text:
                why = next((hint for words, hint in HINTS if any(w in text for w in words)), "its text is not shown")
                raise SourceError(f"the server reported an error ({why})") from None
            self._see_sign_in(text)
        except Exception as e:
            raise SourceError(f"the server didn't answer ({type(e).__name__})") from None
        else:
            if text.startswith(SIGN_IN):  # not just anywhere: an event's text could imitate it
                self._see_sign_in(text)
        return mask(text, self.address)

    def _see_sign_in(self, text: str) -> None:
        m = SIGN_IN_LINK.search(text)
        self.sign_in_link = SignInLink(m.group(0).rstrip(".,;"), SERVER_OPENED in text) if m else None

    def close(self) -> None:
        self.sign_in_link = None
        manager, self.manager = self.manager, None  # safe to call twice (the watcher and the bot's shutdown)
        if manager is not None:
            manager.close()
