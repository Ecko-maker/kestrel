# One app: `kestrel` opens the console

Status: design (2026-12-14), **answered by the owner 2026-12-14** (section 9); PRs A and B are built together on
`feature/one-app`, **merged 2026-12-16** (PR #169, `333630d`). **The data tools were removed from the app on 2026-12-15** (section 11), so sections 1-5 describe a
switch that no longer exists. No Groq was used to write it: the fingerprints in section 4 were computed from schemas only
(no model, no network, no MCP server).

## 1. What it is

Today Kestrel is several programs: `kestrel` (terminal chat), `kestrel web` (console), `kestrel telegram`
(Telegram + reminders), `kestrel present live` (terminal cue cards), each configured by `.env` lines and flags read
once at start. To change the model or switch on the data tools, you stop the program, edit `.env` and start again.

**Goal:** `kestrel` with no arguments starts one process. It opens the web console in your browser, with a
**Settings** panel for:
- **Model:** demo, gemini, groq, ollama, routed.
- **Gmail/Calendar:** the Google tools, read only.
- **Data tools.**
- **Telegram:** runs in the same process.
- **Reminders/alerts.**
- **Presentation mode.**
- **Voice wake word.**

**Rules (from the owner):**
1. Opt-in tools are off by default. Switching one on shows a one-line explanation.
2. Changing tools or model starts a new conversation. Taint and profile never change mid-chat.
3. Approval cards are unchanged.
4. Groq is disabled while a measurement queue's lock exists.
5. Settings are saved locally. Secrets are never in the UI: keys stay in `.env`, and the UI shows only
   *set* / *not set*.
6. Existing commands keep working.

## 2. Screen sketch

```
+-- Kestrel ------------------------------------------------ [Chat] [Traces] [Stats] [Settings] --+
|                                                                                                  |
|  SETTINGS                                          Agent: 8a8174d8f17d  (measured: main v1.1)    |
|  Model                                                                                           |
|   ( ) demo     no key needed, scripted replies                                                   |
|   ( ) gemini   GEMINI_API_KEY: set        20 requests/day on the free tier                       |
|   (o) groq     GROQ_API_KEY: set          ! paused: data-queue.lock (its PID is running)         |
|   ( ) ollama   local, qwen3:4b            server: reachable                                      |
|   ( ) routed   student kestrel-student, teacher groq   ! paused with groq                        |
|                                                                                                  |
|  Tools                                                                                           |
|   [ ] Gmail and Calendar (read only)   GOOGLE_OAUTH_CLIENT_ID: set, ..._SECRET: set,             |
|                                        USER_GOOGLE_EMAIL: set                                    |
|   [ ] Data tools (read only)           KESTREL_DATA_DIR: set (3 datasets)                         |
|   [ ] Web fetch / time: not part of the measured agent   (kestrel.mcp.json: fetch, time)        |
|                                                                                                  |
|  Channels and alerts                                                                             |
|   [ ] Telegram                         TELEGRAM_BOT_TOKEN: set, TELEGRAM_ALLOWED_USER_ID: set    |
|   [ ] Reminders (/remind in Telegram)  needs Telegram on                                         |
|       Calendar alerts, email alerts:   not on main yet (feature/notify-calendar, -email)         |
|                                                                                                  |
|  Voice                                                                                           |
|   [ ] Wake word "Kestrel"              model: installed (68 MB)    microphone: off               |
|                                                                                                  |
|  Presentation mode                                                                               |
|   [ Open presentation mode... ]        its own six tools; chat tools and MCP don't apply         |
|                                                                                                  |
|  [ Apply: starts a new conversation ]    (disabled while a request or an approval card is open)  |
+--------------------------------------------------------------------------------------------------+
```

When a switch is turned on, one line appears under it before Apply:

| Switch | The one line |
|---|---|
| Gmail and Calendar | "Kestrel can read your mail and calendar; every call shows a card first, and nothing is sent." |
| Data tools | "Kestrel can run read-only queries on the datasets in KESTREL_DATA_DIR; nothing leaves this computer." |
| Web fetch / time | "Starts the servers in kestrel.mcp.json; fetch can read web pages you or Kestrel name. Not part of the measured agent." |
| Telegram | "Your bot answers only TELEGRAM_ALLOWED_USER_ID; Telegram's servers see the text (not end-to-end)." |
| Reminders | "Reminders arrive in Telegram only while this laptop is awake." |
| Wake word | "The microphone listens for 'Kestrel'; audio stays in memory, never on disk." |
| groq | "Uses the same daily quota as measurements; paused while a measurement queue runs." |
| routed | "Easy turns go to the local student, others to groq (decision 28); memory is off." |

## 3. How it works

### 3.1 Starting

`kestrel` with no subcommand and no flag:
1. reads the saved settings (3.4);
2. starts the web server on 127.0.0.1 (same `WebConfig`, token and host checks as `kestrel web`);
3. opens the console link in the default browser.

`--no-open` prints the link instead.

**Everything else is unchanged.** Any flag (`--provider`, `--tools`, `--model`, `--debug`, `--no-mcp`,
`--list-models`) still means terminal chat, exactly as today. So do `kestrel web`, `kestrel telegram`,
`kestrel present ...`, `kestrel bench ...` and the rest. They read `.env` and flags only, never the saved settings
file. A new `kestrel chat` is terminal chat with no flags (question Q1).

### 3.2 One profile at a time

A **profile** is one settings snapshot: model + tool sets + MCP on/off. The process holds exactly one. Every
conversation, in the console and in Telegram, is built from the current profile.

**Apply** does five things, in order:
1. **Refuses** if any conversation has a request running or an approval card open. The button says why. Nothing
   changes mid-turn (question Q4).
2. **Builds a fresh `ToolRegistry`** for the new profile:
   - the built-in tools, copied the way `bench.stubs.main_registry` copies them;
   - the Google, data and MCP tools registered into it.

   It doesn't add tools to the module-global `tools.registry` as `start_google` / `start_data` do today. That's
   what lets the app switch tools without a restart, and it leaves the global registry (and with it the bench's
   default fingerprint) untouched.
3. **Starts and stops MCP managers** to match: Google, data, and the `kestrel.mcp.json` servers. If one fails to
   start, the old profile stays and the panel shows the error. Errors are masked as today: the Google address is
   never shown.
4. **Ends every open conversation:**
   - each console tab gets a `settings_changed` event and a new `Agent` (new `session_id`, so new traces and a fresh
     taint);
   - each Telegram chat gets the fixed line "Settings changed: this is a new conversation." and a new `Agent` on
     its next message.
5. **Saves the settings** and shows the new profile's fingerprint (section 4).

**Why taint can't leak across:** taint lives in the `Agent`'s `Session` (`permissions.py`), and a profile change
always makes new `Agent`s. No `Session` is copied or reused, and the old conversation's history isn't carried over.

### 3.3 Groq paused during a measurement

Before every turn, and when the panel opens, the app checks the runs folder for a live lock:
- `data-queue.lock`, `google-before-queue.lock`, `google-after-queue.lock`;
- any `*.json.lock` (a single `bench run`).

The folder is `..\kestrel-runs\evals\results`, or `KESTREL_RUNS_DIR` if set.

**Live** = the lock names a PID that is running. The check reuses `bench.lock.pid_alive`, which is the same rule
`data_queue.ps1` applies (lines 303-306), so a stale lock like the one left after the 2026-12-14 Windows Update
doesn't block chat. The check:
- reads only the lock files (a PID, a few bytes);
- never opens `data-queue.log` or a results file;
- never opens anything for writing.

On 12-13, an open reader on `data-queue.log` crashed the queue's `Add-Content` twice (Windows PowerShell 5.1 fails
even with shared reads), so this list is fixed in code and a test checks it.

**When a lock is live:**
- `groq`, `routed` (its teacher is groq) and a `.env` chain that contains groq are **paused**. The panel shows
  which lock and PID.
- A turn on a paused profile is **refused** with: "Groq is paused while a measurement runs (data-queue.lock). Pick
  another model in Settings; that starts a new conversation."
- The app **never falls back** to another provider on its own: that would change the model mid-chat (rule 2).

Telegram turns get the same check and the same line.

**What it doesn't cover:** CI runs on Groq leave no lock on this laptop, so they aren't seen. The guard protects
the queues and bench runs started here, which is where quota clashes have happened (known issue #53).

### 3.4 Saved settings

Settings are saved in `.kestrel/settings.json` in the project folder (git-ignored, beside `.env`; question Q3). It
holds only switch positions and names:

```json
{"version": 1, "model": "groq", "tools": ["data"], "mcp": true, "telegram": false, "reminders": false,
 "wake": false}
```

It never holds:
- a key, token, address, user id or path;
- the console token.

Every one of those stays in `.env` (or in its env variable), and the panel only reports *set* / *not set* (plus
counts, like "3 datasets"). Reading `.env` stays `load_dotenv()` at start. The app never writes `.env`.

The UI's "set" check returns booleans only. The API (`GET /api/settings`) is tested never to carry a value: the test
sets every secret env var to a canary and checks the canary is absent from every response.

A missing or unreadable file means **defaults**: model from `.env` (`KESTREL_PROVIDERS`, default gemini), every
opt-in off, **Web fetch / time off** (owner, Q2: so the default app is exactly the measured agent), Telegram,
reminders and wake off. An unknown key or value is refused
with a message, never guessed.

### 3.5 Telegram in the same process

`telegram.bot.run()` blocks in `run_polling()`. Uvicorn also wants the main loop. python-telegram-bot 22.8 (the
pinned version) can be started inside an existing loop: `await app.initialize(); await app.start();
await app.updater.start_polling(...)`, and the reverse to stop. The app does that from the web server's lifespan
when the Telegram switch is on.

**Reused as is:**
- `TelegramBot` (access checks, one `Agent` per chat, cards with buttons);
- `single_instance()`: `logs/telegram.lock`, so the app and a separate `kestrel telegram` can't both poll (Telegram
  would answer 409 Conflict);
- the reminders ticker (`notify`, stage 1).

**The only new thing:** `TelegramBot` takes its `Agent`s from the current profile instead of building its own.

Calendar and email alerts live on `feature/notify-calendar` and `feature/notify-email`, not on `main`. The panel
lists them as "not on main yet" until those branches merge.

### 3.6 Presentation mode

Presentation mode is a different agent, with its own fingerprint (`1caa40c96797` for groq), six tools and its own
prompts. MCP and the chat's tools never apply to it (`kestrel present` never starts them).

In the app it is a separate page, not a chat setting:
1. pick a sheet from `presentations/`;
2. the page runs `present.live` over the WebSocket: type a question, get a private cue card.

The chat profile is untouched while it's open. Listening (stage 3) and speaking (stage 4) keep their own switches,
and the microphone starts off.

This page is the largest new piece (question Q6). It can ship after the rest.

### 3.7 Wake word

Today the wake service is built once at start, only with `KESTREL_WAKE=on`, and `/api/wake` can then pause or
resume it. In the app, the switch builds the service when turned on and stops it when off. The model files must
already be installed: the panel says "not installed" and links `docs/voice-wake.md`, and never downloads anything.

Wake turns go through the same chat, so they follow the current profile. The wake word sends only text to the agent,
so it never changes a fingerprint.

## 4. Settings → fingerprints

`agent_fingerprint` hashes the provider, the model, the system prompt, the tool list (names, descriptions,
parameters, risk tiers, capabilities), the limits and the approval rules. With routed it also includes the router
settings; with opt-in tools, their `describe()`. Wake, Telegram, reminders, the console and the MCP switch's
*setting* are not in it. Below, the number in brackets is the tool count.

Computed 2026-12-14 on `main` (`0875702`), each provider's default model, router settings from defaults:

| Model | No opt-in | Gmail/Calendar | Data | Both |
|---|---|---|---|---|
| groq `openai/gpt-oss-120b` | **`8a8174d8f17d`** (10) | `b76a43765a4f` (13) | `05beb66a49d3` (15) | `8d2e2a1fa0fe` (18) |
| gemini `gemini-3.6-flash` | `8957c1e4d8e1` (10) | `8a0d904f5885` (13) | `4e36fa3f69a7` (15) | `e3895fa786b9` (18) |
| ollama `qwen3:4b` | `73ee633af5f0` (10) | `8cdd3dc5e84f` (13) | `646f6d0e2136` (15) | `7ab4e5abba2e` (18) |
| demo `scripted` | `f727de6fb6f0` (10) | `1cd8403ec7c9` (13) | `1532694a6d06` (15) | `73bcb1f1ac7d` (18) |
| routed `qwen3:4b -> openai/gpt-oss-120b` | `b21bca81a379` (10) | `c3af910e0ce5` (13) | `09004b61c1dc` (15) | `c649c97439a5` (18) |

| Presentation mode | Fingerprint |
|---|---|
| groq | `1caa40c96797` (`present.fingerprint`) |
| gemini | `731b651ac240` |

Notes on the table:
- **Routed:** the fingerprint also depends on `KESTREL_ROUTER_*` (student, lineage, thresholds), so it moves with
  those settings.
- **Measured fingerprints:** only these have measurements:
  - groq: the default (main v1.1, safety), Google (`google-before`) and data (`data-before`, running now);
  - presentation `1caa40c96797`: planned.

  The panel shows "measured" with the report's name only for fingerprints listed in a small checked-in table
  (`evals/measured.toml`, new). Every other combination says "not measured".
- **Web fetch / time (the `kestrel.mcp.json` servers):** not in any fingerprint. The bench never starts MCP
  servers, so the measured agent has none. In the app they are one toggle, **off by default** (owner, Q2), so the
  default app is exactly the measured agent `8a8174d8f17d`. Switched on, the panel adds "+ Web fetch / time: not
  part of the measured agent" under the fingerprint. The existing `kestrel web` (and terminal chat) keep today's
  behavior, MCP servers on unless `--no-mcp` / `KESTREL_MCP=off`, until the app replaces them.
- **Twin fix:** `fix/twin-helpfulness` changes the Google and data columns for groq (rebased onto rules
  `tiers-v2.3`: to `683fe9d85d39` / `899e25b8bf84` / `468973a7ec3c`) and leaves the default alone. `fix/agent-behaviour` changes the default to
  `ab34b0fba3c0`. The app doesn't hard-code any of these: it calls `agent_fingerprint` on the profile's registry.

### How the default is proved to stay `8a8174d8f17d`

What the build changes and what it leaves alone:
1. **What it doesn't touch:**
   - `SYSTEM_PROMPT`, any tool's schema, risk or capabilities, `RULES_VERSION`, the limits;
   - `agent_fingerprint` itself;
   - `google_tools.describe` / `data.tools.describe`;
   - `present`'s prompts or profile.

   The diff is checked for that in review. The existing pin tests stay unchanged and must pass:
   - `test_data_optin`, `test_google_tools`, `test_present` (the default and `1caa40c96797`);
   - `test_netguard`, `test_permissions`, `test_router_taint`.
2. **New test: the app's defaults are the measured agent.** It builds the profile registry from default settings
   with model groq, MCP off, and asserts:

   `agent_fingerprint("groq", "openai/gpt-oss-120b", registry)["sha"] == "8a8174d8f17d"`,

   with `tools` `ede3efa38c54` and system prompt `36d57c7e8a82`. With Google, data, or both, it asserts the other
   three main-branch values in the table. So the registry the app builds is byte for byte the one the bench measures.
3. **New test: the global registry is untouched.** After Apply with every opt-in on, then off again,
   `tools.registry` has the same 10 tools, and `agent_fingerprint("groq", "openai/gpt-oss-120b")` is still
   `8a8174d8f17d`.
4. **New test: Apply creates a new agent.** After Apply, a conversation's `Agent` is a new object with a new
   `session_id` and an untainted `Session`, and Apply is refused while a run or a card is open.
5. **CI:** KestrelBench's subset prints the run's agent fingerprint. The PR run must show `8a8174d8f17d` (or main's
   default at merge time, if `fix/agent-behaviour` merged first; the test pins the constant used in the other pin
   tests, not a second copy).

## 5. Built vs reused

| Piece | Reused | New |
|---|---|---|
| Web server, token, host and origin checks, CSP | `web/app.py`, `WebConfig` as is | `GET/POST /api/settings`; a `settings_changed` event |
| Chat, approval cards | `Agent`, `ApprovalGate`, `WebApprover`, `ApprovalCard.tsx` unchanged | – |
| Agent construction | `Agent(tools=...)` (the parameter exists) | a `Profile` object: registry + managers + `llm`; `make_agent` reads the current one |
| Tool sets | `google_tools.start/register`, `data.tools.start/register`, `MCPManager` | registering into the profile's registry, not the global one; stop on switch-off |
| Model choice | `build_llm`, `provider_chain`, router | rebuild on Apply |
| Groq pause | `bench.lock.pid_alive` | `runs_guard.py`: the lock list, `KESTREL_RUNS_DIR` |
| Telegram | `TelegramBot`, `single_instance`, access checks, approver, outbox | start/stop inside the web server's loop; `Agent`s from the profile |
| Reminders | `notify` stage 1 (store, ticker, parse) | started with Telegram |
| Wake word | `wake.build_wake_service`, `/api/wake`, `WakeChip.tsx` | build/stop on the switch |
| Presentation | `present.live`, cards, profile, fingerprint | a Present page (console) + WebSocket messages |
| Settings | – | `.kestrel/settings.json` (+ a `.gitignore` line), loader with refusal of unknown values, Settings page (`console/src/pages/SettingsPage.tsx`) |
| CLI | every subcommand and flag | no-argument branch in `main()`, `kestrel chat`, `--no-open` |

About 600-900 lines of Python plus the Settings page. The Present page is about as much again.

## 6. PRs, CI cost and order

Every build PR touches `src/kestrel/`, so CI runs the KestrelBench subset on Groq: **~60k per PR** (PR run + merge
run, measured 53,868 on #156), plus **~30k per extra push** to an open PR. The console's checks (typecheck, lint,
build) cost no Groq.

| PR | Holds | Groq | Measurement after |
|---|---|---|---|
| this one | `docs/one-app-design.md` | 0 (KestrelBench "not run") | – |
| A | settings file and page, profiles and Apply, Groq pause, model switch, tool switches, wake switch, `kestrel chat`, the no-argument start | ~60k | none: every fingerprint is unchanged (section 4's tests prove it), so no agent changed |
| B | Telegram and reminders in the same process | ~60k | none; the owner's phone check: 1 message, 1 card, 1 reminder |
| C | Present page | ~60k | none: the present fingerprint stays `1caa40c96797` |

**Total ~180k for three PRs, ~120k if A and B go together** (question Q5). No KestrelBench run beyond CI is
needed, because no fingerprint changes.

**When:** after the data measurement. No PR touching `src/kestrel/` is opened while the queue runs. In the merge
plan (`docs/merge-plan-2026-12.md`), A fits after `fix/agent-behaviour`. Built on the final rules, A's new tests pin
whatever main's default is then.

## 7. What it doesn't do

- **No installer, tray icon or desktop window:** it's a browser tab on 127.0.0.1.
- **No remote access:** the host checks are unchanged, and Docker keeps `kestrel web`.
- **No editing of `.env` from the UI, and no showing any part of a key.**
- **No downloads from the UI** (wake model, Ollama models, the student).
- **No changes to approval cards or rules, or to any prompt or tool.**
- **No memory:** it stays parked (roadmap, option B).
- **No calendar or email alerts until their branches merge.**

## 8. Open questions (recommendations)

**Q1. What does a bare `kestrel` mean, and where does terminal chat go?**
- Bare `kestrel` opens the app.
- Any flag keeps terminal chat, so README lines 134 and 160 and launch.json's "Kestrel (Groq)" keep working.
- Add `kestrel chat` for terminal chat without flags.
- Change launch.json's "Kestrel (Gemini)" to `chat`.

*Recommendation: yes.* The alternative, a new `kestrel app` subcommand that leaves a bare `kestrel` as terminal chat,
is safer but misses the goal.

**Q2. MCP servers (fetch, time) in the app's default: on, as `kestrel web` today, or off, so the live agent is
exactly the measured one?**

*Recommendation: on.* `kestrel web` keeps working the way you use it, and the panel says plainly that fetch and time
are outside the measured agent. The alternative is off by default, with the switch to turn them on.

**Q3. Where do the saved settings go?**

*Recommendation: `.kestrel/settings.json` in the project folder, git-ignored.* It sits beside `.env` (one folder, one
configuration), and gitleaks scans it anyway. The alternative is `%LOCALAPPDATA%\Kestrel\settings.json`, which
survives a fresh clone but is invisible from VS Code.

**Q4. Apply while a request or card is open: refuse, or wait and apply after?**

*Recommendation: refuse,* with the reason on the button. Waiting means a queued change the owner can forget, and
"cancel the request" isn't something the agent can do today.

**Q5. Ship A and B (Telegram) in one PR (~120k total with C) or separately (~180k)?**

*Recommendation: together.* B is small once profiles exist, and it saves ~60k. The phone check happens before the
PR is opened, so there's no second push.

**Q6. Presentation page now (PR C) or later?**

*Recommendation: later,* after the presentation measurement (E1-E4) has run on `kestrel present live`. A new UI
before the measurement adds nothing to it, and the measured stage is the terminal one.

**Q7. Groq pause: also pause gemini when its 20/day is used up?**

*Recommendation: no.* The guard is about measurements, which run only on Groq. Gemini's limit already shows as a
provider error.

**Q8. When a lock appears mid-conversation on groq: refuse the next turn (as above), or let the current conversation
finish on groq?**

*Recommendation: refuse.* A conversation can go on for hours. The queue's estimates assume nothing else uses the
quota, and the refusal names the lock and says how to switch.

## 9. Owner decisions (2026-12-14)

| Q | Decision |
|---|---|
| Q1 | **Yes:** a bare `kestrel` opens the app; any flag keeps terminal chat; `kestrel chat` added; launch.json's "Kestrel (Gemini)" uses `chat`. |
| Q2 | **Off:** the app's default has no MCP servers, so the default app is exactly the measured agent `8a8174d8f17d`. fetch and time are one toggle, "Web fetch / time: not part of the measured agent", off by default. The existing `kestrel web` keeps today's behavior (MCP on unless `--no-mcp` / `KESTREL_MCP=off`) until the app replaces it. |
| Q3 | **`.kestrel/settings.json`**, git-ignored, never secrets. |
| Q4 | **Refuse** Apply while a request or an approval card is open. |
| Q5 | **A and B together** in one PR. |
| Q6 | **Later:** the Present page after the presentation measurement. |
| Q7 | **No:** gemini isn't paused by the guard. |
| Q8 | **Refuse** the next groq turn when a lock appears mid-conversation. |

Build: A + B on `feature/one-app` from `main`, offline; no PR while the data queue uses Groq.

## 10. Built (`feature/one-app`, 2026-12-14, offline)

A and B are built together (Q5); the Present page is not (Q6). Design decision 37 lists what each
piece is. Differences from the text above:
- **`--no-open`** belongs to `kestrel app` (a bare `kestrel` has no flags by definition): `kestrel app --no-open`
  prints the link without opening the browser.
- **Presentation mode** shows a one-line pointer to `kestrel present live` until the Present page is built.
- **Calendar and email alerts** show as "not on main yet".
- **A Telegram or wake switch that fails to start** (a missing `.env` line, the wake model not installed) is turned
  back off and its reason is shown; the rest of Apply still happens.
- **`tests/test_cli.py`:** its "no usable provider" check now runs `kestrel chat`, since a bare `kestrel` opens the
  app (Q1). The check itself is unchanged.

## 11. Data tools removed (2026-12-15)

The data tools were measured and **failed their quality gate** (R4,
[verdict](../evals/reports/data-verdict-2026-12-15.md)). Under the frozen rule they stay off and undocumented, so the app
doesn't offer them:

- **No switch** in Settings, no `KESTREL_DATA_DIR` line, and no data code in `src/kestrel/app/`.
- **A settings file or request that names `data` is refused** with the reason. Nothing is dropped silently.
- **`evals/measured.toml`** no longer lists `05beb66a49d3`, which it called "in progress".
- **Section 4's Data and Both columns** can't be reached from the app. The default (`8a8174d8f17d`) and Google
  (`b76a43765a4f`) fingerprints are unchanged.
- **Presentation mode** shows "On hold": it builds on the data tools (decision 36).
- **Unchanged:** `kestrel --tools data` still runs them in the terminal, for development only.

If a later version passes a new pre-registered measurement, the switch can come back with its own label.
