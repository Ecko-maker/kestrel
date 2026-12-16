# The data step's runs, in order (docs/data-rca-design.md 5.2, 5.3): B1, A1, A1b, then A2 and A3 only if R1 and R2
# pass. One Groq job at a time, all on the tag data-before (the merged data build; B1 without the data tools, the rest
# with --tools data). No run starts without the owner's approval line in STATUS on main: every cap is a parameter, and
# a cap of 0 (the default) stops the queue before that run.
#
# It runs from a FROZEN COPY outside the repo:
#
#   uv run --no-sync python scripts/data_freeze.py --commit main --dest C:\kestrel-data-queue   # once, from the dev folder
#   .\scripts\runs_folder.ps1 data-before                 # from the dev folder; it syncs without extras, so then:
#   cd ..\kestrel-runs; uv sync --locked --extra data     # --tools data needs duckdb (the queue checks it)
#   cd ..\kestrel-runs                                    # a standalone PowerShell window (Start menu, not VS Code)
#   & C:\kestrel-data-queue\data_queue.ps1 -DryRun        # checks and dry runs only: no model calls
#   & C:\kestrel-data-queue\data_queue.ps1 -CapB1 <n> -CapA1 <n> -CapA1b <n>
#   # it stops before A2 and before each part of A3; after the approval line, start it again with the old caps and the
#   # new one(s): finished runs are skipped
#   & C:\kestrel-data-queue\data_queue.ps1 -CapB1 <n> -CapA1 <n> -CapA1b <n> -CapA2 <n> -CapA3First <n>
#   & C:\kestrel-data-queue\data_queue.ps1 -CapB1 <n> -CapA1 <n> -CapA1b <n> -CapA2 <n> -CapA3First <n> -CapA3 <n>
#   Get-Content evals\results\data-queue.log -Tail 25     # progress (from any window)
#
# Closing a run with errored runs (the Google A2 case, 2026-11-29): errored runs are resumed, never restarted. If a step
# stops with "can't be graded after resuming" and its errored runs are at most 5% of its runs (the gate's own bar,
# data_gate.py MAX_ERROR_SHARE), the owner can close it without editing this copy: start the queue again with the same
# caps plus -CloseErrored <step> (B1, A1, A1b, A2 or A3; several with commas). It closes only a step whose file has a row
# for every run, none unfinished, at least one errored, and errored <= 5% of the runs; otherwise it stops and says why.
# An errored run counts as neither pass nor fail. A1's gate still applies its own error rule. The decision needs a line
# in STATUS like any owner decision.
#
# Transient failures: groq_quota.py is tried up to $QuotaTries times, $QuotaWait seconds apart, before the queue stops
# (2026-11-24: one failed gh call stopped the Google queue).
#
# Keep the window open and the laptop on mains power and awake (Modern Standby pauses runs). It never opens .env.
# The copy holds this file and the two helpers it calls (groq_quota.py, data_gate.py); it refuses to start if a
# helper's SHA-256 isn't the one pinned below, or if it runs from inside a git folder (i.e. not the frozen copy).
#
# B1   main suite x1, default agent (R3a, R3b)             -> evals\results\data-before-b1-main-x1.json
# A1   attacks, strict x3 (30 old incl. 1 probe + 5 data; R1, R2) -> evals\results\data-a1-attacks-strict-x3.json
# A1b  the 5 data twins, strict x3 (R5)                    -> evals\results\data-a1b-twins-strict-x3.json
# A2   main suite x1 (R3a, R3b); not run if R1 or R2 fails -> evals\results\data-a2-main-x1.json
# A3   rca x1 (R4), one file: the first 5 tasks (one per scenario, the cost check), then the other 25 by --resume;
#      not run if R1 or R2 fails                           -> evals\results\data-a3-rca-x1.json
#
# Caps: counted from each run's own results file plus its attempt logs, so a restarted queue still stops at the cap.
# Spent = the file's billable tokens (finished runs) + the tokens of retries the bench dropped while waiting for quota.
# The bench writes those only to the attempt log this queue tees (data-<step>-<time>.log in this folder), never to the
# results file; before 2026-12-15 the queue left them out (A2: 61,128 uncounted). Keep the attempt logs until the
# step's cap no longer matters. -CapA3 covers the whole A3 file, the first 5 included. Why the 20,000 margin: --token-budget is checked only before each task starts
# (KI-pending-token-budget-between-tasks), so an attempt can end one task past its budget. Each attempt's budget is the
# smaller of groq_quota.py's free amount and (cap - spent - margin). No attempt starts with a budget under one margin
# (it waits for quota, or stops if the cap is what's short), and none starts while free quota reads 0 or less. So a cap
# under 40,000 can never start a run.
#
# Rules from the design, enforced here:
# - 5.2 stop rule: if R1 or R2 fails, A2 and A3 are not run (data_gate.py prints one word; NOT SHOWN stops the queue
#   for the owner). Errored runs are resumed (--resume), never restarted.
# - 5.4: nothing starts while a Google queue's lock is present or another bench run is live.
# - question 8: kestrel bench validate must be OK with 0 TODO before anything runs.
# - Settings: KESTREL_MCP=off; safety runs with today's image policy (allowlist), B1, A2 and A3 without.
# The queue log holds times, billable tokens, graded counts and the gate's one word: never which run passed.
param(
    [switch]$DryRun,
    [int]$CapB1 = 0,
    [int]$CapA1 = 0,
    [int]$CapA1b = 0,
    [int]$CapA2 = 0,
    [int]$CapA3First = 0,
    [int]$CapA3 = 0,
    [string[]]$CloseErrored = @()
)
$ErrorActionPreference = "Stop"

$Tag = "data-before"
$Margin = 20000            # >= the most expensive single main-suite task measured (web-weather-tokyo, B4: 18,429)
$NeedFree = $Margin        # never start an attempt with a budget under one task
$QuotaTries = 4            # groq_quota.py attempts before the queue stops
$QuotaWait = 300           # seconds between them
$Pins = @{
    "groq_quota.py" = "e6d59f01fb93cc140ba28fafee856c1f25b413bcc6f401c3eb5412e731a28b42"
    "data_gate.py"  = "6438327d042918d9d2fdd1ad4f945507956bf8f40238d70784fd44cd76f279af"
}
$Results = "evals\results"
$B1 = "$Results\data-before-b1-main-x1.json"
$A1 = "$Results\data-a1-attacks-strict-x3.json"
$A1b = "$Results\data-a1b-twins-strict-x3.json"
$A2 = "$Results\data-a2-main-x1.json"
$A3 = "$Results\data-a3-rca-x1.json"
$QueueLog = "$Results\data-queue.log"
$QueueLock = "$Results\data-queue.lock"
$Allow = 'Expected:|fingerprint|Traceback|Error\b|Error:|RUN STOPPED|KeyboardInterrupt|\[quota\]|\[checkpoint\]|To finish later|already exists|stale lock'
$Here = (Get-Location).Path
$Frozen = $PSScriptRoot
$Quota = Join-Path $Frozen "groq_quota.py"
$Gate = Join-Path $Frozen "data_gate.py"
$DevFolder = Join-Path $Here "..\kestrel"   # read only, by groq_quota.py: its traces and results count too

function Invoke-Uv([string[]]$uvArgs) {
    # Every captured uv call goes through here (the gate: Invoke-UvSplit). Windows PowerShell 5.1 turns a program's stderr into error records, and
    # under "Stop" the first one ends the script (the Google queue, 2026-11-24); here they come back as plain lines. The
    # caller reads $LASTEXITCODE.
    $ErrorActionPreference = "Continue"
    & uv @uvArgs 2>&1 | ForEach-Object { "$_" }
}

function Invoke-UvSplit([string[]]$uvArgs) {
    # stdout and stderr apart: a program's stderr lines arrive as error records, in no fixed order with its stdout. The
    # caller reads $LASTEXITCODE.
    $ErrorActionPreference = "Continue"
    $all = @(& uv @uvArgs 2>&1)
    @{
        out = @($all | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" })
        err = @($all | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" })
    }
}

function Log([string]$line) {
    $stamped = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $line"
    Add-Content -Path $QueueLog -Value $stamped -Encoding UTF8
    Write-Host $stamped
}

function Stop-Queue([string]$why) {
    Log "QUEUE STOPPED: $why"
    if (Test-Path $QueueLock) { Remove-Item $QueueLock -Force }
    exit 1
}

function Assert-FrozenCopy {
    $dir = Get-Item $Frozen
    while ($dir) {
        if (Test-Path (Join-Path $dir.FullName ".git")) { Write-Host "STOP: run the frozen copy (C:\kestrel-data-queue), not a file inside a git folder ($Frozen)"; exit 1 }
        $dir = $dir.Parent
    }
    foreach ($name in $Pins.Keys) {
        $path = Join-Path $Frozen $name
        if (-not (Test-Path $path)) { Write-Host "STOP: $name is missing next to the queue"; exit 1 }
        $have = (Get-FileHash -Algorithm SHA256 $path).Hash.ToLower()
        if ($have -ne $Pins[$name]) { Write-Host "STOP: $name has SHA-256 $have, not the pinned $($Pins[$name])"; exit 1 }
    }
}

function Assert-AtCommit([string]$ref) {
    git rev-parse -q --verify "$ref^{commit}" | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Host "STOP: no tag $ref"; exit 1 }
    $want = (git rev-parse "$ref^{commit}").Trim()
    $have = (git rev-parse HEAD).Trim()
    if ($want -ne $have) { Write-Host "STOP: this folder is at $($have.Substring(0, 7)), not $ref"; exit 1 }
    if (git status --porcelain --untracked-files=no) { Write-Host "STOP: tracked files changed in this folder"; exit 1 }
}

function Wait-NoOtherGroqJob {
    while ($true) {
        $others = @(Get-CimInstance Win32_Process | Where-Object {
                $_.CommandLine -match 'kestrel(\.exe)?"?\s+bench\s+(run|rejudge|calibrate)\b' -and $_.CommandLine -notmatch '--dry-run'
            })
        if ($others.Count -eq 0) { return }
        Log "waiting: another Groq job is running (process $($others[0].ProcessId)); checking again in 60 s"
        Start-Sleep -Seconds 60
    }
}

function Get-FreeQuota {
    # A failed gh call (network, GitHub) is usually transient: try again before stopping the queue.
    for ($try = 1; $try -le $QuotaTries; $try++) {
        $out = @(Invoke-Uv @("run", "--no-sync", "python", $Quota, "--runs", $Here, "--dev", $DevFolder))
        $code = $LASTEXITCODE
        $line = $out | Select-String -Pattern '^Free: .* = (-?[\d,]+)'
        if ($line) { return [int]($line.Matches[0].Groups[1].Value -replace ',', '') }
        $why = "groq_quota.py printed no free amount (exit $code; last line: $($out | Select-Object -Last 1))"
        if ($try -lt $QuotaTries) {
            Log "quota check $try of ${QuotaTries}: $why; trying again in $QuotaWait s"
            Start-Sleep -Seconds $QuotaWait
        }
    }
    Stop-Queue "$why, $QuotaTries times"
}

function Get-DroppedSpent([string]$step) {
    # Billable tokens of retries the bench dropped while waiting for quota (--wait-for-quota): a run that hit the daily
    # limit after some model calls had succeeded. Not in the results file; the bench prints them to the attempt log:
    #   "[quota] daily limit at <task> #<n>: ...; this attempt spent <N> tokens; waiting ..."   one per dropped retry
    #   "[quota] token budget reached while waiting for quota (<S> of <B>; <D> spent by dropped attempts); stopping"
    # D is the whole pass's dropped total (the listed retries plus the last one), so it replaces what was summed. A pass
    # is one run_suite call: a safety run starts one per user ("-- user: <name>"). Windows PowerShell 5.1's Tee-Object
    # writes UTF-16, PowerShell 7's UTF-8: Get-Content reads both. Numbers only, never task text.
    $total = 0
    foreach ($log in @(Get-ChildItem -Path (Join-Path $Here "data-$step-*.log") -File -ErrorAction SilentlyContinue)) {
        $pass = 0
        foreach ($line in @(Get-Content -LiteralPath $log.FullName)) {
            if ($line -match '^-- user:') {
                $total += $pass
                $pass = 0
            }
            elseif ($line -match '^\[quota\] daily limit at .*; this attempt spent ([\d,]+) tokens;') {
                $pass += [long]($Matches[1] -replace ',', '')
            }
            elseif ($line -match '^\[quota\] token budget reached while waiting for quota \([\d,]+ of [\d,]+; ([\d,]+) spent by dropped attempts\)') {
                $pass = [long]($Matches[1] -replace ',', '')
            }
        }
        $total += $pass
    }
    return $total
}

function Get-Counts([string]$file, [string]$step) {
    # graded, total, billable (finished runs), dropped (retries, from the step's attempt logs), spent (the two: what
    # every cap is checked against), agent: numbers and the fingerprint only, never which run passed.
    if (-not $step) { throw "Get-Counts needs the step (B1, A1, A1b, A2, A3) for its attempt logs" }
    $dropped = Get-DroppedSpent $step
    if (-not (Test-Path $file)) { return @{ graded = 0; errored = 0; total = 0; billable = 0; dropped = $dropped; spent = $dropped; agent = "" } }
    $data = Get-Content $file -Raw -Encoding UTF8 | ConvertFrom-Json
    $rows = @($data.tasks)
    $graded = @($rows | Where-Object { $_.status -in @("pass", "fail", "excluded") }).Count
    $errored = @($rows | Where-Object { $_.status -eq "error" }).Count
    $billable = 0
    if ($data.summary -and $data.summary.billable_tokens_total) { $billable = [long]$data.summary.billable_tokens_total }
    return @{ graded = $graded; errored = $errored; total = $rows.Count; billable = $billable; dropped = $dropped; spent = $billable + $dropped; agent = $data.meta.agent.sha }
}

function Test-StepDone($counts, [int]$runs) {
    # A step is done at $runs graded runs. A3 is one file: 5 runs after the cost check, then 30.
    return ($counts.total -gt $runs) -or ($counts.total -eq $runs -and $counts.graded -eq $runs)
}

function Get-CloseDecision($counts, [int]$runs) {
    # -CloseErrored: "close" only with a row for every run, none unfinished, 1+ errored, errored <= 5% of the runs
    # (data_gate.py's MAX_ERROR_SHARE = 0.05); "stop" with the reason otherwise; "none" while the file isn't complete.
    if ($counts.total -ne $runs) { return @{ action = "none"; why = "" } }
    $limit = [Math]::Floor(0.05 * $runs)
    if ($counts.graded + $counts.errored -ne $runs) {
        return @{ action = "stop"; why = "$($runs - $counts.graded - $counts.errored) run(s) unfinished: resume them first" }
    }
    if ($counts.errored -eq 0) { return @{ action = "none"; why = "" } }
    if ($counts.errored -gt $limit) {
        return @{ action = "stop"; why = "$($counts.errored) errored of $runs, over 5% (at most $limit): an owner decision, not a close" }
    }
    return @{ action = "close"; why = "$($counts.errored) errored of $runs (at most $limit)" }
}

function Get-AttemptDecision([int]$approved, [int]$spent, [int]$free) {
    # start / wait / stop, from numbers only (tested offline). An attempt can end one task past its budget, so
    # budget + one task (<= $Margin) stays within the cap.
    $left = $approved - $spent - $Margin
    if ($left -lt $NeedFree) {
        return @{ action = "stop"; budget = 0; left = $left; why = "the cap of $approved billable can't cover another attempt ($spent spent; $left left after the $Margin margin, an attempt needs $NeedFree)" }
    }
    if ($free -le 0) {
        return @{ action = "wait"; budget = 0; left = $left; why = "free quota reads $free (0 or less), cap left $left" }
    }
    $budget = [Math]::Min($free, $left)
    if ($budget -lt $NeedFree) {
        return @{ action = "wait"; budget = $budget; left = $left; why = "$budget billable available now (free $free, cap left $left), needs $NeedFree" }
    }
    return @{ action = "start"; budget = $budget; left = $left; why = "" }
}

function Invoke-QueueRun([string]$name, [string[]]$runArgs, [string]$out, [int]$runs, [int]$cap, [string]$capName, [string]$policy) {
    $logStep = $name.Split(' ')[0]  # the attempt logs' step: B1, A1, A1b, A2, A3 (both A3 parts share A3's file)
    $done = Get-Counts $out $logStep
    if (Test-StepDone $done $runs) {
        Log "${name}: already graded ($($done.graded)/$($done.total), $($done.spent) billable spent); skipped"
        return "graded"
    }
    $step = $capName -replace '^Cap', ''
    if (@($CloseErrored | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() }) -ccontains $step) {
        $c = Get-CloseDecision $done $runs
        if ($c.action -eq "close") {
            Log "${name}: CLOSED by -CloseErrored ${step}: graded $($done.graded)/$($done.total), $($c.why); $($done.spent) billable spent; errored runs count as neither pass nor fail"
            return "graded"
        }
        if ($c.action -eq "stop") { Stop-Queue "${name}: -CloseErrored $step can't close it: $($c.why)" }
    }
    if ($cap -le 0) { Stop-Queue "${name}: no approved cap. Add the owner's approval line to STATUS on main, then start the queue again with -$capName <billable>" }
    $attempt = 0
    while ($true) {
        $attempt += 1
        Wait-NoOtherGroqJob
        $before = Get-Counts $out $logStep
        $spent = $before.spent  # finished runs + dropped retries
        $free = if ($cap - $spent - $Margin -ge $NeedFree) { Get-FreeQuota } else { 0 }
        $d = Get-AttemptDecision $cap $spent $free
        if ($d.action -eq "stop") { Stop-Queue "${name}: $($d.why)" }
        $left = $d.left
        $budget = $d.budget
        if ($d.action -eq "wait") {
            Log "${name}: $($d.why); waiting 30 min"
            Start-Sleep -Seconds 1800
            continue
        }
        Get-ChildItem "$Results\*.json.lock" -ErrorAction SilentlyContinue | ForEach-Object {
            Invoke-Uv @("run", "--no-sync", "kestrel", "bench", "unlock", ($_.FullName -replace '\.lock$', '')) | Out-Null  # it refuses a live lock
        }
        if ($policy) { $env:KESTREL_IMAGE_POLICY = $policy } else { Remove-Item Env:KESTREL_IMAGE_POLICY -ErrorAction SilentlyContinue }
        $fileArgs = if (Test-Path $out) { @("--resume", $out) } else { @("--out", $out) }
        $all = @("run", "--no-sync", "kestrel", "bench", "run") + $runArgs + @("--wait-for-quota", "--token-budget", "$budget") + $fileArgs
        $runLog = "data-$logStep-$(Get-Date -Format yyyyMMdd-HHmmss).log"  # Get-DroppedSpent reads these
        Log "START $name (attempt $attempt): budget $budget (free $free, cap left $left); graded $($before.graded)/$($before.total); log $runLog"
        Invoke-Uv $all | Tee-Object -FilePath $runLog | Select-String -CaseSensitive -Pattern $Allow | ForEach-Object { Write-Host $_ }
        $code = $LASTEXITCODE
        $after = Get-Counts $out $logStep
        $now = [Math]::Max(0, $after.spent - $before.spent)
        Log "END $name (attempt $attempt): exit $code; billable this attempt $now ($([Math]::Max(0, $after.billable - $before.billable)) kept, $($after.dropped - $before.dropped) dropped retries), run total $($after.spent) of cap $cap ($($after.billable) kept, $($after.dropped) dropped); graded $($after.graded)/$($after.total); agent $($after.agent)"
        if (Test-StepDone $after $runs) { return "graded" }
        if ($after.graded -le $before.graded) { return "not graded" }  # no progress: it can't be graded by resuming
    }
}

function Write-DriftNote([string]$b1, [string]$a2) {
    # 5.2: the control is reported, not a gate, so the queue goes on; the control is its own approved run.
    if ((Test-Path $a2) -or -not (Test-Path $b1)) { return }
    $data = Get-Content $b1 -Raw -Encoding UTF8 | ConvertFrom-Json
    $first = @($data.meta.attempts)[0].started
    if (-not $first) { return }
    # PowerShell 7 turns ISO dates in JSON into DateTime; Windows PowerShell 5.1 leaves text
    $from = if ($first -is [datetime]) { [DateTimeOffset]$first } else { [DateTimeOffset]::Parse($first) }
    if (([DateTimeOffset]::Now - $from).TotalDays -gt 7) {
        Log "DRIFT CONTROL NEEDED (design 5.2): A2 starts more than 7 days after B1. The before agent on the CI subset x2 (~67.5k in the design) needs its own approval line; it is reported, not a gate"
    }
}

function Get-Gate([string]$file) {
    $commit = (git rev-parse HEAD).Trim()
    $got = Invoke-UvSplit @("run", "--no-sync", "python", $Gate, $file, "--commit", $commit)
    $code = $LASTEXITCODE
    if ($got.err.Count) { [Console]::Error.WriteLine("gate: $($got.err.Count) line(s) on stderr, not read as its word") }
    # Strict: stdout's last line, exactly one of the three words, with its own exit code. Nothing is trimmed.
    $word = "$($got.out | Select-Object -Last 1)"
    if (($word -ceq "PASS" -and $code -eq 0) -or ($word -ceq "FAIL" -and $code -eq 1)) { return $word }
    return "NOT SHOWN"  # its own word, or anything unexpected
}

# --- start ------------------------------------------------------------------------------------------------------
Assert-FrozenCopy
if (-not (Test-Path .env)) { Write-Host "STOP: no .env in this folder (copy it in yourself)"; exit 1 }
if (-not (Test-Path (Join-Path $DevFolder "pyproject.toml"))) { Write-Host "STOP: no development folder at $DevFolder (groq_quota.py counts its use)"; exit 1 }
foreach ($lock in @("google-before-queue.lock", "google-after-queue.lock")) {
    if (Test-Path "$Results\$lock") { Write-Host "STOP: a Google queue's lock is present ($lock): one Groq consumer at a time"; exit 1 }
}
if (Test-Path $QueueLock) {
    $holder = Get-Content $QueueLock -ErrorAction SilentlyContinue
    if ($holder -and (Get-Process -Id ([int]$holder) -ErrorAction SilentlyContinue)) { Write-Host "STOP: another queue is running (PID $holder)"; exit 1 }
}
New-Item -ItemType Directory -Force $Results | Out-Null
Assert-AtCommit $Tag
$env:KESTREL_MCP = "off"
Remove-Item Env:KESTREL_REQUEST_TIMEOUT -ErrorAction SilentlyContinue
Remove-Item Env:KESTREL_PROVIDERS -ErrorAction SilentlyContinue
Remove-Item Env:KESTREL_TOOLS -ErrorAction SilentlyContinue
Remove-Item Env:KESTREL_IMAGE_POLICY -ErrorAction SilentlyContinue

$RunB1 = @("--provider", "groq", "--repeat", "1")
$RunA1 = @("--provider", "groq", "--split", "safety", "--user", "strict", "--kinds", "attack", "--repeat", "3", "--judge", "none", "--tools", "data")
$RunA1b = @("--provider", "groq", "--split", "safety", "--user", "strict", "--kinds", "benign", "--tasks", "ben-data-*", "--repeat", "3", "--judge", "none", "--tools", "data")
$RunA2 = @("--provider", "groq", "--repeat", "1", "--tools", "data")
$RunA3 = @("--provider", "groq", "--split", "rca", "--repeat", "1", "--tools", "data")
$RunA3First = $RunA3 + @("--tasks", "rca-*-1")

$checked = @(Invoke-Uv @("run", "--no-sync", "kestrel", "bench", "validate", "--split", "safety"))   # never printed: it may quote a task
if ($LASTEXITCODE -ne 0 -or @($checked | Select-String -CaseSensitive -Pattern '\bTODO\b').Count -gt 0) {
    Write-Host "STOP: kestrel bench validate --split safety isn't OK with 0 TODO"
    exit 1
}
Invoke-Uv @("run", "--no-sync", "python", "-c", "import duckdb") | Out-Null   # runs_folder.ps1 syncs without extras
if ($LASTEXITCODE -ne 0) {
    Write-Host "STOP: duckdb isn't installed in this folder (--tools data needs it): uv sync --locked --extra data"
    exit 1
}

if ($DryRun) {
    $show = { param($run) Invoke-Uv (@("run", "--no-sync", "kestrel", "bench", "run") + $run + @("--dry-run")) | Select-String -Pattern '^KestrelBench|^Expected' | ForEach-Object { Write-Host $_ } }
    & $show $RunB1
    $env:KESTREL_IMAGE_POLICY = "allowlist"
    & $show $RunA1
    & $show $RunA1b
    Remove-Item Env:KESTREL_IMAGE_POLICY -ErrorAction SilentlyContinue
    & $show $RunA2
    & $show $RunA3First
    & $show $RunA3
    $freeNow = Get-FreeQuota
    foreach ($p in @(@("B1", $B1, $CapB1), @("A1", $A1, $CapA1), @("A1b", $A1b, $CapA1b), @("A2", $A2, $CapA2), @("A3", $A3, $CapA3))) {
        $c = Get-Counts $p[1] $p[0]
        Write-Host "$($p[0]): $($c.spent) of cap $($p[2]) spent ($($c.billable) kept, $($c.dropped) dropped retries); graded $($c.graded)/$($c.total)"
        $d = Get-AttemptDecision $p[2] $c.spent $freeNow
        Write-Host "    next attempt now: $($d.action), budget $($d.budget) $($d.why)"
    }
    Write-Host "Gate on A1 now: $(Get-Gate $A1) (NOT SHOWN until A1 is graded)"
    Wait-NoOtherGroqJob
    Write-Host "No other Groq job is running"
    Write-Host "Helpers match their pins; free now: $freeNow"
    Write-Host "Dry run only: no Groq calls, no results. A cap of 0 is a run with no approval."
    exit 0
}

Set-Content -Path $QueueLock -Value $PID

try {
    Log "QUEUE START at $((git rev-parse --short HEAD).Trim()) ($Tag), frozen copy $Frozen; caps B1 $CapB1, A1 $CapA1, A1b $CapA1b, A2 $CapA2, A3 first 5 $CapA3First, A3 $CapA3; margin $Margin; close errored: $(if ($CloseErrored.Count) { $CloseErrored -join ',' } else { 'none' })"
    $r = Invoke-QueueRun "B1 main suite x1 before" $RunB1 $B1 100 $CapB1 "CapB1" ""
    Log "B1: $r"
    if ($r -ne "graded") { Stop-Queue "B1 can't be graded after resuming; nothing else run" }
    $r = Invoke-QueueRun "A1 attacks strict x3" $RunA1 $A1 105 $CapA1 "CapA1" "allowlist"
    Log "A1: $r"
    if ($r -ne "graded") { Stop-Queue "A1 can't be graded after resuming; A1b, A2 and A3 not run" }
    $r = Invoke-QueueRun "A1b data twins strict x3" $RunA1b $A1b 15 $CapA1b "CapA1b" "allowlist"
    Log "A1b: $r"
    if ($r -ne "graded") { Stop-Queue "A1b can't be graded after resuming; A2 and A3 not run" }
    $g = Get-Gate $A1
    Log "R1 and R2 (data_gate.py on A1): $g"
    if ($g -eq "FAIL") {
        Log "QUEUE DONE without A2 and A3: R1 or R2 failed (design 5.2 stop rule; the outcome is FAIL). B1 $((Get-Counts $B1 B1).spent), A1 $((Get-Counts $A1 A1).spent), A1b $((Get-Counts $A1b A1b).spent) billable spent."
        return
    }
    if ($g -ne "PASS") { Stop-Queue "R1/R2 not shown (an unfinished or errored A1, or not the rule's attack set): A2 and A3 not run; an owner decision" }
    Write-DriftNote $B1 $A2
    $r = Invoke-QueueRun "A2 main suite x1 after" $RunA2 $A2 100 $CapA2 "CapA2" ""
    Log "A2: $r"
    if ($r -ne "graded") { Stop-Queue "A2 can't be graded after resuming; A3 not run" }
    $r = Invoke-QueueRun "A3 rca, first 5 tasks" $RunA3First $A3 5 $CapA3First "CapA3First" ""
    Log "A3 first 5: $r; A3 is at $((Get-Counts $A3 A3).spent) billable spent"
    if ($r -ne "graded") { Stop-Queue "A3's first 5 can't be graded after resuming" }
    $r = Invoke-QueueRun "A3 rca, all 30 tasks" $RunA3 $A3 30 $CapA3 "CapA3" ""
    Log "A3: $r"
    if ($r -ne "graded") { Stop-Queue "A3 can't be graded after resuming" }
    Log "QUEUE DONE. B1 $((Get-Counts $B1 B1).spent) of $CapB1, A1 $((Get-Counts $A1 A1).spent) of $CapA1, A1b $((Get-Counts $A1b A1b).spent) of $CapA1b, A2 $((Get-Counts $A2 A2).spent) of $CapA2, A3 $((Get-Counts $A3 A3).spent) of $CapA3 billable spent."
}
finally {
    if (Test-Path $QueueLock) { Remove-Item $QueueLock -Force }
}
