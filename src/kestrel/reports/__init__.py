"""Analytics reports to the owner's own Telegram chat (docs/analytics-reports-design.md, D-pending-analytics-reports).

Code only (owner decision 2026-12-01, question 1): a report is a fixed recipe of read-only tool calls and a fixed
template. No model reads anything, so no dataset value or trace can steer a report, every number is copied from a
stored tool result, and it costs nothing. Off by default: nothing runs without a `reports.toml` the owner writes.

    config.py    reports.toml: one [[report]] per report; unknown keys (a recipient, say) refused
    recipes.py   data-change (the data tools, in-process) and usage (the trace database, read-only)
    render.py    the message: header, change line, findings with evidence + confidence, "not checked", footer
    send.py      one send path, to TELEGRAM_ALLOWED_USER_ID's private chat; no recipient argument anywhere
    schedule.py  `when = "mon 08:30"`: sent by `kestrel telegram`'s ticker, reminders' delivery protocol
    cli.py       kestrel report list | preview <name> | send <name>

Nothing here is a tool, nothing registers a tool, and nothing runs through the Agent: the default agent fingerprint
stays 8a8174d8f17d (tests/test_reports.py).
"""
