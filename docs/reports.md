# Analytics reports to your Telegram chat

Kestrel can send you a short report in your own Telegram chat: how a metric changed between two periods and what
drove it (from a local dataset), or how Kestrel itself was used this week. Design and owner decisions:
[analytics-reports-design.md](analytics-reports-design.md).

- **Code only.** No model reads anything: a report is a fixed list of read-only tool calls and a fixed template.
  It costs nothing and needs no API key.
- **Only to you.** It goes to `TELEGRAM_ALLOWED_USER_ID`'s private chat. There is no recipient setting anywhere.
- **Read-only.** The data recipe runs `compare_periods` and `decompose_change` on a locked, read-only DuckDB; the
  usage recipe opens the trace database read-only and reads counts, never message text.
- **Nothing tappable.** Plain text, no link previews, every value from a dataset defanged (links, `/commands`,
  `@names` and phone numbers can't be tapped). Sent silently and, unless you say otherwise, protected (no
  forwarding or saving).
- **Off by default.** Nothing happens without a `reports.toml`.

## Set up

1. For data reports: the data extra and a dataset (`uv sync --extra data`, then [data.md](data.md)).
2. For sending: the Telegram channel set up ([telegram.md](telegram.md)).
3. Write `reports.toml` in the project folder (or point `KESTREL_REPORTS` at it). It is git-ignored.

```toml
[[report]]
name = "monthly-revenue"
recipe = "data-change"
dataset = "shop"
metric = "revenue"
period = "last-month"            # last-week | last-month | "2025-12 vs 2026-01"
dimensions = ["customer", "product", "price_volume_mix"]   # 1 to 5

[[report]]
name = "usage"
recipe = "usage"                 # the last 7 days against the 7 before
when = "mon 08:30"               # optional: "daily 08:30" or a weekday
protect = false                  # optional, default true
```

`last-week` and `last-month` are the last complete week (Monday to Sunday) or calendar month **in the dataset**,
and the one before it. An unknown key (`to`, `chat_id`, ...) refuses the whole file.

## Use

```powershell
uv run kestrel report list
uv run kestrel report preview monthly-revenue   # prints the message, saves the local copy, sends nothing
uv run kestrel report send monthly-revenue      # to your chat
```

In Telegram (`kestrel telegram` running): `/reports` lists them, `/report monthly-revenue` runs one. `/report` takes
only a configured name.

**Scheduled reports** (`when`) are sent only while `kestrel telegram` runs with `KESTREL_NOTIFY=on`, by the same
ticker as reminders: once per due time, retried at most 3 times; up to `KESTREL_NOTIFY_LATE_GRACE` late it is sent
labelled "Late"; older, you get one "missed while Kestrel was off" line and can run it with `/report`.

## Reading a report

```
Kestrel report: monthly-revenue (shop), 2026-12-01, read only
revenue fell by 1,156,323.01, -25.9%, from period_a 2025-12-01 to 2025-12-31 to period_b 2026-01-01 to 2026-01-31. [R-E1]
Against its seasonal expected value: gap -240,435.24, -6.8% of expected; outside normal variation (z -5.3).

1. customer = Elmstead Market: contribution -216,798.13, 90.2% of the gap, z -34.0. Confidence: high. [R-E2]
2. volume: contribution -214,524.13, 89.2% of the gap, z -4.5. Confidence: high. [R-E4]
...
```

(A generated test dataset, `lost-customer` seed 1; the numbers are the tool's.)

- The first line is the raw change; the second compares it with the **seasonal** expected value, which is what the
  noise test (z) measures. A December-to-January drop is mostly seasonal; the gap is what's left.
- Each finding is a row of `decompose_change`: numbers as the tool printed them, its confidence label (a fixed rule,
  never an opinion), and the evidence id. **Low is always "needs checking".** Findings from several dimensions
  overlap (a lost customer also shows as lower volume): they are views, not causes that add up.
- At most 5 findings; the rest are in the local copy.
- **Local copy:** `logs/reports/<date>-<name>.json` holds the message and every tool result with its SHA-256 (the
  footer's prefixes). Never sent.
