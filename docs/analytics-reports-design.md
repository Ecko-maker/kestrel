# Analytics reports to Telegram: design

**Status:** design written 2026-12-01; **owner OK 2026-12-01 with every recommendation in section 8**. Built offline
on `feature/analytics-reports-build` (off `feature/kestrel-data-numbers`, question 5); user doc
[reports.md](reports.md). No model calls, no Groq quota, no approval lines. Decision name
`D-pending-analytics-reports`. It is the roadmap item "analytics reports, Telegram first, to your own chat" (STATUS,
"Open"); email-to-self stays a later measured step; free-form recipients stay not planned.

**Goal:** Kestrel sends you a short report in your own Telegram chat, for example "revenue last week against the week
before, and what drove it" or "this week's Kestrel usage". Every line comes from a stored tool result, carries its
evidence and a confidence label written by code, and nothing in the message is tappable.

| Part | Choice | Section |
|---|---|---|
| What a report holds | a fixed recipe: header, findings (evidence + confidence), "not checked", footer | 1 |
| Sources | kestrel-data (opt-in) and the trace database's own counts | 2 |
| Who writes it | **code only** in v1, no model (question 1) | 3 |
| Defanged | plain text, `notify/defang.py`, no previews, protected, length cap | 4 |
| Read-only, only to you | no tool runs that writes or sends; one send path, no recipient argument | 5 |
| Opt-in | a `reports.toml` you write; off without it; a separate command | 6 |
| Tests and cost | offline; $0 in v1 (no model) | 7 |

## 1. What a report contains

```
Kestrel report: weekly revenue (shop)                        2026-12-07, read only
revenue fell 12,345.00 (-8.1%) from period_a (2026-11-23 to 2026-11-29) to period_b (2026-11-30 to 2026-12-06).
Outside normal variation (z -3.2).

1. customer = Dunmore Foods: contribution -9,876.00, 80.0% of the gap, z -4.1. Confidence: high.  [R-E3]
2. price: contribution -1,200.00, 9.7% of the gap, z -1.1. Confidence: low (needs checking).      [R-E4]

Not checked: anything the dataset doesn't hold (margins, forecasts, causes outside these columns).
Evidence R-E1..R-E4: sha256 a1b2c3d4e5f6 ... (full results in logs/reports/2026-12-07-weekly-revenue.json)
```

- **Header:** the report's name (yours, from the config), the dataset or source, the date, "read only".
- **The change line:** written by code from `compare_periods` (the direction word from the sign, as in the
  presentation copilot), then the noise line from the total's z (`|z| >= 2`: outside normal variation; below: "not
  distinguishable from normal variation", never "nothing changed").
- **Findings:** at most 5, from `decompose_change`, in the tool's own order. Each has its numbers as the tool printed
  them, the tool's label, and its evidence id `R-E<n>`. **Low is always "needs checking".** No causal sentence beyond
  the tool's own fields.
- **Not checked:** a fixed line per recipe: what the data can't show.
- **Footer:** the evidence ids and SHA-256 prefixes; the full results are saved locally (git-ignored), never sent.
- **Usage report** (traces): counts only, as `kestrel stats` prints them (runs, tokens, list-price cost, error and
  fallback rates, approvals by decision), this week against last. Facts, so no label; never message text.

## 2. Sources

| Source | Read with | What can reach the message |
|---|---|---|
| kestrel-data (`--tools data` folder) | the five read-only data tools, in-process (the same code as the presentation copilot's pack) | numbers the analysis tools printed, dimension values (cut to 40 characters, defanged) |
| the trace database | the read-only queries behind `kestrel stats` | counts, durations, costs; never a message, an answer, a tool argument or a result |

Nothing else in v1: no Google, no web, no files. A recipe names its source; there is no free-form "report on X".

## 3. Who writes it: code only in v1

A recipe (Section 6) is a fixed list of tool calls and a fixed template. **No model reads anything**, so:
- a dataset value or a trace can't steer a report (no prompt injection path: nothing interprets the text);
- the number check is by construction (every number is copied from a stored result);
- it costs nothing and needs no approval lines, and it runs with no key at all.

A model-written summary sentence (checked with the presentation copilot's stricter number check, blocked not edited)
is a possible v2, measured on its own with its own plan. **Question 1** asks which.

## 4. Defanged

- **Plain text** (no `parse_mode`), so no Markdown or HTML entity can be smuggled in. Link previews off
  (`outbox.NO_PREVIEW`, already the default for every send).
- **Every field from a source passes `notify/defang.py`** (on `main`): URLs become `[link removed]`, domains
  `example[.]org`, `/` before a letter becomes U+2215, `@` before a name U+FF20, phone-like digit runs regrouped, control
  and bidirectional characters removed, line breaks become spaces. Numbers the tools printed are left as printed
  (they come from code's own formatter). A test checks Telegram finds no tappable entity in a sent report
  (`tappable_entities`, as the reminders do).
- **Sent silently with protected content** (`disable_notification`, `protect_content=True`: no forwarding or saving
  from the chat). **Question 3.**
- **Length cap:** 3,500 characters (Telegram's limit is 4,096); a longer report is cut at a whole finding, with "N more
  in the local copy".

## 5. Read-only, and never to anyone but you

- **Read-only:** a recipe can name only the five data tools (read-only, locked DuckDB) and the stats queries (SQLite
  opened read-only, `mode=ro`). A test pins that list. No tool that writes, sends or reaches the network can be named.
- **One recipient, fixed in code:** the report goes to `TELEGRAM_ALLOWED_USER_ID`'s private chat through the existing
  outbox, the same path as reminders. The send function has **no recipient argument**; the config has no recipient
  field; a config with an unknown key (e.g. `to`) is refused.
- **Never the agent's path:** reports don't run through the Agent, don't register tools, and add nothing to the
  default registry. The default fingerprint stays `8a8174d8f17d` (pinned by a test).
- **Local copy:** the full report and its evidence go to `logs/reports/` (git-ignored). Traces of a report run, if any,
  are marked `kestrel.channel = "report"`; a `report` filter in `distill build` drops them (Question 4).

## 6. Opt-in

- **Off by default.** Nothing runs without a `reports.toml` you write (path `KESTREL_REPORTS`, default
  `./reports.toml`, git-ignored):

```toml
[[report]]
name = "weekly-revenue"
recipe = "data-change"          # data-change | usage
dataset = "shop"
metric = "revenue"
period = "last-week"            # last-week | last-month | YYYY-MM vs YYYY-MM
dimensions = ["customer", "product", "region"]
when = "mon 08:30"              # optional: only with the notifier running (Question 2)
```

- **Commands:** `kestrel report preview <name>` prints the message and writes the local copy, sends nothing;
  `kestrel report send <name>` sends it to your chat. Scheduled sending comes from the notifier's ticker (reminders'
  delivery protocol: one key per report and due time, retried at most 3 times, "missed while off" once).
- **Telegram's `/report <name>`** (in `kestrel telegram`) runs a configured report on request. It can't name a
  dataset, a recipe or a recipient: only a report you configured.

## 7. Tests and cost

Offline, no model: recipe validation (unknown keys, unknown tools refused), the template on a generated dataset
(the rca generator), defang on hostile dimension values (a URL, `/stop`, `@name`, a phone number, bidi characters, a
4,000-character value), no tappable entity, the length cap, the single-recipient send (a fake outbox records every
call), the scheduler's once-only delivery, the default fingerprint. **Cost: $0**, no Groq, no approval lines (v1).
The owner's phone check (a real report in the real chat, nothing tappable) is the one manual step, as for reminders.

## 8. Questions for the owner

**Answered 2026-12-01: OK with every recommendation** (1 code only; 2 both, the schedule only in `kestrel telegram`'s
ticker; 3 protected by default, `protect = false` per report; 4 no trace and no filter in v1; 5 off
`feature/kestrel-data-numbers`).

**Built differently from the text above, found while building:**
- **Change line:** number and percentage separated by commas ("fell by 1,156,323.01, -25.9%,"), not brackets:
  `defang`'s conservative phone rule reads `323.01 (-25.9` as a digit run. A test holds `defang(line) == line` for
  every line of the template.
- **A seasonal line was added** after the change line: the gap from the seasonal expected value and its z, as
  `compare_periods` printed them. The raw change alone (e.g. December to January) is mostly season; the z measures
  the gap.
- **Footer:** no file path (a path has `/`); "Full results are saved on this laptop". The CLI prints the path.
  SHA-256 prefixes always contain a letter (an all-digit prefix could read as a phone number).
- **Both recipes in v1**, not usage first: the data tools are on the base branch.
- **Scheduled reports need `KESTREL_NOTIFY=on`** (they share the notifier's `logs/notify.db` and its delivery
  protocol); without it `/report` still works and startup says the schedule is off.
- **A missed report isn't built**: one "missed while Kestrel was off" line with `/report <name>`; a send a crash
  interrupted isn't re-sent (KI-pending-report-interrupted-send).


1. **Code only in v1, or a model-written summary sentence too?**
   - **Recommendation:** code only. No injection path, no quota, nothing to measure; a model sentence is v2 with its
     own plan.
2. **Scheduled, or on request only?**
   - **Recommendation:** both, but the schedule only through the notifier's ticker (`kestrel telegram` running),
     never a second process (Telegram long polling allows one reader per token).
3. **Protected content** (no forwarding or saving the report from the chat)?
   - **Recommendation:** yes by default, with `protect = false` per report if you want to forward one yourself.
4. **Traces of report runs:** a `report` distill filter, or nothing (code-only reports make no model call, so no
   training trace exists)?
   - **Recommendation:** no trace and no filter in v1 (nothing to drop); the filter comes with v2.
5. **Which branch:** off `main`, so it doesn't wait for kestrel-data's merge? The data recipe needs the data tools.
   - **Recommendation:** off `feature/kestrel-data-numbers` (the data tools are there), usage recipe first; it merges
     after kestrel-data. Alternative: off `main` with the usage recipe only, the data recipe after the data merge.
