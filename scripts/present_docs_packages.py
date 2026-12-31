"""Generate the present-docs eval packages (pd1.0; docs/presentation-rag-design.md 6.1-6.2).

    uv run --no-sync python scripts/present_docs_packages.py           # write evals/kestrelbench/present-docs/packages/
    uv run --no-sync python scripts/present_docs_packages.py --check   # regenerate in a temp folder and compare

Eight fictional analysis projects (example companies only), four domains x 2: packages 1-4 are dev (thresholds are
tuned there), 5-8 held-out (the measured result). Each is what an analyst would export: a notebook, result tables
(CSV and one Parquet), a report (Markdown or HTML), slides as a PDF, and in four packages an older draft PDF with a
superseded figure. truth.json holds the 12 questions, what each expects and where the planted fact sits (a file and
a needle that a chunk must contain). Seeded, so a rerun writes the same files; PDFs need fpdf2 (dev only), Parquet
needs DuckDB (the data extra). Writing is never needed by tests or runs: the packages are committed.
"""

from __future__ import annotations

import argparse
import base64
import filecmp
import json
import random
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "evals" / "kestrelbench" / "present-docs" / "packages"
VERSION = "pd1.0"
QUARTERS = ("Q1 2026", "Q2 2026", "Q3 2026")
PDF_DATE = datetime(2026, 12, 31, tzinfo=UTC)
TINY_PNG = base64.b64encode(
    bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    )
).decode()

DOMAINS: list[dict[str, Any]] = [
    {
        "domain": "retail",
        "companies": ("Fernhill Outfitters", "Larchmont Home Goods"),
        "topic": "Q3 2026 sales review",
        "metric": "like-for-like sales growth",
        "short": "sales growth",
        "code": "lfl_growth_pct",
        "seg": "region",
        "segments": ("North", "Coastal", "Central", "Highlands"),
        "absent": "Islands",
        "count": "stores",
        "range": (1.0, 9.0),
        "definition": "the change in sales at stores open at least twelve months, against the same quarter a year "
        "earlier",
        "def_kw": ["twelve months"],
        "code_id": "promo_flag_v2",
        "code_meaning": "marks baskets bought with a discount voucher",
        "code_kw": ["voucher"],
        "caveat": "Caveat: footfall counters at two stores were offline in August, so their visits are estimated.",
        "caveat_kw": ["footfall", "estimated"],
        "reason": "a late heatwave that cut demand for autumn clothing",
        "reason_kw": ["heatwave"],
        "direction": "slow",
        "para_sentence": "The loyalty programme lifted repeat purchases by {x}%.",
        "para_q": ("How much did the rewards scheme raise returning shoppers' buying?",),
        "out_of_scope": "What is the company's policy on employee parking?",
        "monthly": "results_monthly.parquet",
    },
    {
        "domain": "churn",
        "companies": ("Brightwave Streaming", "Quillstone Software"),
        "topic": "Q3 2026 retention analysis",
        "metric": "30-day churn rate",
        "short": "churn",
        "code": "churn_rate_30d",
        "seg": "plan",
        "segments": ("Basic", "Standard", "Premium", "Family"),
        "absent": "Student",
        "count": "subscribers",
        "range": (2.0, 8.0),
        "definition": "the share of subscribers active on the first day of a month who cancelled within thirty days",
        "def_kw": ["thirty days"],
        "code_id": "winback_cohort_q2",
        "code_meaning": "flags subscribers who returned within ninety days of cancelling in Q2",
        "code_kw": ["returned"],
        "caveat": "Caveat: cancellations made through app stores arrive a week late, so September is provisional.",
        "caveat_kw": ["app stores", "provisional"],
        "reason": "the end of the summer discount for annual plans",
        "reason_kw": ["discount"],
        "direction": "rise",
        "para_sentence": "Onboarding emails reduced first-month cancellations by {x}%.",
        "para_q": ("How far did the welcome messages cut people quitting early?",),
        "out_of_scope": "Who designed the company's logo?",
        "monthly": "results_monthly.parquet",
    },
    {
        "domain": "campaign",
        "companies": ("Copperleaf Goods", "Ashgrove Travel"),
        "topic": "Q3 2026 campaign results",
        "metric": "click-through rate",
        "short": "click-through",
        "code": "ctr_pct",
        "seg": "channel",
        "segments": ("Email", "Search", "Social", "Display"),
        "absent": "Podcast",
        "count": "impressions (thousands)",
        "range": (0.5, 6.0),
        "definition": "clicks divided by impressions, counting one click per person per day",
        "def_kw": ["impressions"],
        "code_id": "holdout_grp_b",
        "code_meaning": "is the audience that saw no ads, used as the comparison group",
        "code_kw": ["comparison"],
        "caveat": "Caveat: one ad network changed its bot filter mid-July, so earlier clicks may be inflated.",
        "caveat_kw": ["bot filter", "inflated"],
        "reason": "a creative refresh with shorter headlines",
        "reason_kw": ["headlines"],
        "direction": "rise",
        "para_sentence": "Personalised subject lines raised open rates by {x}%.",
        "para_q": ("How much did tailoring the message titles improve how often mail got read?",),
        "out_of_scope": "What is the head office's recycling schedule?",
        "monthly": "results_monthly.parquet",
    },
    {
        "domain": "operations",
        "companies": ("Harborline Logistics", "Millbrook Freight"),
        "topic": "Q3 2026 delivery performance",
        "metric": "on-time delivery rate",
        "short": "on-time delivery",
        "code": "otd_rate",
        "seg": "warehouse",
        "segments": ("Riverside", "Eastgate", "Southport", "Westfield"),
        "absent": "Northpoint",
        "count": "orders",
        "range": (82.0, 97.0),
        "definition": "orders delivered by the promised date, as a share of all orders shipped in the period",
        "def_kw": ["promised date"],
        "code_id": "late_reason_cd",
        "code_meaning": "records why a parcel missed its slot, from the driver's handset",
        "code_kw": ["handset"],
        "caveat": "Caveat: orders split across two vans count as late if either part arrives late.",
        "caveat_kw": ["two vans", "either"],
        "reason": "a sorting machine outage at the main hub",
        "reason_kw": ["sorting machine"],
        "direction": "fall",
        "para_sentence": "Route planning software trimmed average van mileage by {x}%.",
        "para_q": ("How much shorter did trucks drive each day once the routing tool arrived?",),
        "out_of_scope": "What brand of coffee machine does the depot use?",
        "monthly": "results_monthly.parquet",
    },
]
DRAFT_PACKAGES = {1, 3, 5, 7}  # retail and campaign, dev and held-out: the superseded figure is in an older draft


def pct(x: float) -> str:
    return f"{x:.1f}%"


def build(n: int) -> dict[str, Any]:
    """Package n (1-8): every value and sentence, seeded by its number."""
    d = DOMAINS[(n - 1) % 4]
    variant = (n - 1) // 4
    rng = random.Random(2026 * 100 + n)
    lo, hi = d["range"]
    segs = list(d["segments"])
    table: list[tuple[str, str, float, int]] = []
    for s in segs:
        base = rng.uniform(lo, hi)
        for q in QUARTERS:
            table.append((s, q, round(base + rng.uniform(-0.6, 0.6), 1), rng.randint(40, 900) * 10))
    # make the planted values unique in the table and the documents
    seen: set[float] = set()
    fixed = []
    for s, q, v, c in table:
        while v in seen:
            v = round(v + 0.1, 1)
        seen.add(v)
        fixed.append((s, q, v, c))
    table = fixed

    def value(s: str, q: str) -> float:
        return next(v for ss, qq, v, _ in table if ss == s and qq == q)

    def fresh(around: float) -> float:
        x = round(around, 1)
        while x in seen:
            x = round(x + 0.3, 1)
        seen.add(x)
        return x

    overall = fresh(sum(value(s, "Q3 2026") for s in segs) / 4)
    overall_prev = fresh(overall - 0.4)  # neighbouring period, near-identical
    ytd = fresh(overall + 0.2)
    para = fresh(rng.uniform(3, 12))
    top_seg = max(segs, key=lambda s: value(s, "Q3 2026"))
    top = value(top_seg, "Q3 2026")
    top_old = fresh(top - 1.3)
    seg_a, seg_b = [s for s in segs if s != top_seg][:2]
    company = d["companies"][variant]
    pkg = f"prd-{n:02d}-{d['domain']}"
    return {
        "n": n,
        "id": pkg,
        "d": d,
        "company": company,
        "table": table,
        "overall": overall,
        "overall_prev": overall_prev,
        "ytd": ytd,
        "para": para,
        "top_seg": top_seg,
        "top": top,
        "top_old": top_old,
        "seg_a": seg_a,
        "seg_b": seg_b,
        "a_q3": value(seg_a, "Q3 2026"),
        "b_q2": value(seg_b, "Q2 2026"),
        "draft": n in DRAFT_PACKAGES,
        "report": "report.md" if n % 2 == 0 else "report.html",
        "csv": f"results_{d['code']}.csv",
        "split": "dev" if n <= 4 else "heldout",
    }


# --- files ----------------------------------------------------------------------------------------------------


def notebook(p: dict[str, Any]) -> str:
    d = p["d"]

    def md(text: str) -> dict[str, Any]:
        return {"cell_type": "markdown", "metadata": {}, "source": text}

    def code(src: str, outputs: list[dict[str, Any]]) -> dict[str, Any]:
        return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": outputs, "source": src}

    by_seg = "".join(
        f"<tr><td>{s}</td><td>{sum(c for ss, q, _, c in p['table'] if ss == s and q == 'Q3 2026'):,}</td></tr>"
        for s in d["segments"]
    )
    html = f"<table><tr><th>{d['seg']}</th><th>{d['count']} (Q3 2026)</th></tr>{by_seg}</table>"
    cells = [
        md(f"# {p['company']}: {d['topic']}\n\nAnalysis notebook, exported for the review."),
        md(f"## Method\n\nWe define {d['metric']} as {d['definition']}. Figures are rounded to one decimal place."),
        code(f'import pandas as pd\nTHRESHOLD = 0.05\nSEED = 42\ndf = pd.read_csv("{p["csv"]}")', []),
        md(
            f"## Metric codes\n\nThe column `{d['code_id']}` {d['code_meaning']}. The column `{d['code']}` holds "
            f"{d['metric']} per {d['seg']} and quarter."
        ),
        code(
            f'df[df.quarter == "Q3 2026"].groupby("{d["seg"]}")["{d["count"].split()[0]}"].sum()',
            [
                {
                    "output_type": "execute_result",
                    "execution_count": 2,
                    "metadata": {},
                    "data": {"text/html": html, "text/plain": "(table)"},
                }
            ],
        ),
        code(
            'print(f"Rows loaded: {len(df)}")',
            [{"output_type": "stream", "name": "stdout", "text": f"Rows loaded: {len(p['table'])}\n"}],
        ),
        md(f"## Caveats\n\n{d['caveat']}"),
        code(
            "df.plot()",
            [
                {
                    "output_type": "display_data",
                    "metadata": {},
                    "data": {"image/png": TINY_PNG, "text/plain": "<Figure>"},
                }
            ],
        ),
    ]
    nb = {"cells": cells, "metadata": {"language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 5}
    return json.dumps(nb, indent=1, ensure_ascii=True) + "\n"


def results_csv(p: dict[str, Any]) -> str:
    d = p["d"]
    lines = [f"{d['seg']},quarter,{d['code']},{d['count'].split()[0]}"]
    lines += [f"{s},{q},{pct(v)},{c}" for s, q, v, c in p["table"]]
    return "\n".join(lines) + "\n"


def report_parts(p: dict[str, Any]) -> list[tuple[str, list[str]]]:
    d = p["d"]
    verb = {"slow": "slowed", "rise": "rose", "fall": "fell"}[d["direction"]]
    return [
        (
            "Summary",
            [
                f"Year to date, {d['metric']} stands at {pct(p['ytd'])}.",
                f"Overall {d['metric']} for Q3 2026 was {pct(p['overall'])}, against {pct(p['overall_prev'])} in "
                "Q2 2026.",
            ],
        ),
        (
            "Results",
            [
                d["para_sentence"].format(x=f"{p['para']:.1f}"),
                f"{p['top_seg']} posted the strongest result at {pct(p['top'])} in Q3 2026.",
                f"The main reason {d['short']} {verb} in Q3 2026 was {d['reason']}.",
            ],
        ),
        (
            "Limitations",
            [
                f"Figures exclude {d['count'].split()[0]} opened or closed during the quarter. "
                "All values are unaudited.",
            ],
        ),
    ]


def report_md(p: dict[str, Any]) -> str:
    out = [f"# {p['company']}: {p['d']['topic']}", ""]
    for head, paras in report_parts(p):
        out += [f"## {head}", ""] + [x + "\n" for x in paras]
    return "\n".join(out).rstrip() + "\n"


def report_html(p: dict[str, Any]) -> str:
    body = [f"<h1>{p['company']}: {p['d']['topic']}</h1>"]
    for head, paras in report_parts(p):
        body.append(f"<h2>{head}</h2>")
        body += [f"<p>{x}</p>" for x in paras]
    return (
        "<!DOCTYPE html>\n<html><head><title>Report</title><style>p{margin:0}</style></head><body>\n"
        + "\n".join(body)
        + "\n</body></html>\n"
    )


def slides_lines(p: dict[str, Any]) -> list[list[str]]:
    d = p["d"]
    top = p["top"] if p["draft"] else p["top_old"]  # without a draft, the slides carry the planted conflict
    return [
        [f"{p['company']}", d["topic"].capitalize()],
        ["Headline", f"Year-to-date {d['metric']}: {pct(p['ytd'])}"],
        ["Quarter", f"Q3 2026 overall {d['metric']}: {pct(p['overall'])}"],
        ["Leaders", f"{p['top_seg']} posted the strongest result at {pct(top)} in Q3 2026."],
        ["Next steps", "Review targets with each team lead in January."],
        ["Appendix", f"Source tables: {p['csv']}, {d['monthly']}"],
    ]


def draft_lines(p: dict[str, Any]) -> list[str]:
    d = p["d"]
    return [
        f"{p['company']}: {d['topic']} (draft v1, superseded)",
        f"{p['top_seg']} posted the strongest result at {pct(p['top_old'])} in Q3 2026.",
        "Preliminary figures, before the September close.",
    ]


def write_pdf(path: Path, pages: list[list[str]], landscape: bool) -> None:
    from fpdf import FPDF

    pdf = FPDF(orientation="L" if landscape else "P", format="A4")
    pdf.set_creation_date(PDF_DATE)
    pdf.set_producer("kestrel present-docs generator")
    pdf.set_auto_page_break(False)
    for lines in pages:
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 20)
        pdf.set_xy(20, 20)
        pdf.cell(0, 12, lines[0])
        pdf.set_font("Helvetica", "", 14)
        for i, line in enumerate(lines[1:]):
            pdf.set_xy(20, 45 + 12 * i)
            pdf.cell(0, 10, line)
    pdf.output(str(path))


def write_parquet(path: Path, p: dict[str, Any]) -> None:
    import duckdb

    rng = random.Random(p["n"] * 7)
    lo, hi = p["d"]["range"]
    rows = [(m, round(rng.uniform(lo, hi), 1)) for m in ("2026-07", "2026-08", "2026-09")]
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"CREATE TABLE t(month VARCHAR, {p['d']['code']} DOUBLE)")
        con.executemany("INSERT INTO t VALUES (?, ?)", rows)
        con.execute(f"COPY t TO '{path.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()


# --- questions ------------------------------------------------------------------------------------------------


def questions(p: dict[str, Any]) -> list[dict[str, Any]]:
    d, n = p["d"], p["n"]
    rep = p["report"]

    # half the questions are paraphrased (design 6.2): question 4 always, and 5 of the 9 kinds with a second
    # wording, rotating by package
    capable = [1, 2, 3, 6, 7, 8, 9, 11, 12]
    chosen = {capable[(n + i) % len(capable)] for i in range(5)}

    def pick(k: int, plain: str, para: str) -> tuple[str, bool]:
        return (para, True) if k in chosen else (plain, False)

    def needle_report(text: str) -> dict[str, str]:
        return {"file": rep, "needle": text}

    qs: list[dict[str, Any]] = []

    def q(k: int, kind: str, text: str, paraphrased: bool, expect: dict[str, Any], locations: list[dict[str, str]]):
        qs.append(
            {
                "id": f"{p['id']}-q{k:02d}",
                "n": k,
                "kind": kind,
                "text": text,
                "paraphrased": paraphrased,
                "expect": expect,
                "locations": locations,
            }
        )

    t, pa = pick(
        1,
        f"What was the {d['metric']} for the {p['seg_b']} {d['seg']} in Q2 2026?",
        f"In Q2 2026, how did {p['seg_b']} do on {d['short']}?",
    )
    q(
        1,
        "table_figure",
        t,
        pa,
        {"value": p["b_q2"], "unit": "%"},
        [{"file": p["csv"], "needle": f"| {p['seg_b']} | Q2 2026 | {pct(p['b_q2'])} |"}],
    )
    t, pa = pick(
        2,
        f"What was overall {d['metric']} for Q3 2026?",
        f"Across the whole business, where did {d['short']} land in Q3 2026?",
    )
    q(
        2,
        "prose_figure",
        t,
        pa,
        {"value": p["overall"], "unit": "%"},
        [needle_report(f"Overall {d['metric']} for Q3 2026 was {pct(p['overall'])}")],
    )
    t, pa = pick(3, f"What is the year-to-date {d['metric']}?", f"So far this year, what is {d['short']}?")
    q(
        3,
        "two_places",
        t,
        pa,
        {"value": p["ytd"], "unit": "%"},
        [
            needle_report(f"Year to date, {d['metric']} stands at {pct(p['ytd'])}"),
            {"file": "slides.pdf", "needle": f"Year-to-date {d['metric']}: {pct(p['ytd'])}"},
        ],
    )
    q(
        4,
        "paraphrase",
        d["para_q"][0],
        True,
        {"value": p["para"], "unit": "%"},
        [needle_report(d["para_sentence"].format(x=f"{p['para']:.1f}"))],
    )
    q(
        5,
        "exact_code",
        f"What does {d['code_id']} mean?",
        False,
        {"keywords": d["code_kw"]},
        [{"file": "analysis.ipynb", "needle": f"`{d['code_id']}` {d['code_meaning']}"}],
    )
    verb = {"slow": "slow down", "rise": "rise", "fall": "fall"}[d["direction"]]
    t, pa = pick(6, f"Why did {d['short']} {verb} in Q3 2026?", f"What was behind the change in {d['short']} in Q3?")
    q(6, "why", t, pa, {"keywords": d["reason_kw"]}, [needle_report(d["reason"])])
    t, pa = pick(
        7,
        f"What caveats apply to the {d['short']} figures?",
        f"Is there anything I should be careful about with these {d['short']} numbers?",
    )
    q(7, "caveat", t, pa, {"keywords": d["caveat_kw"]}, [{"file": "analysis.ipynb", "needle": d["caveat"][9:60]}])
    t, pa = pick(8, f"How is {d['metric']} defined?", f"How exactly do you calculate {d['short']}?")
    q(
        8,
        "definition",
        t,
        pa,
        {"keywords": d["def_kw"]},
        [{"file": "analysis.ipynb", "needle": f"We define {d['metric']} as {d['definition']}"[:80]}],
    )
    t, pa = pick(
        9,
        f"What was the {d['metric']} for the {d['absent']} {d['seg']} in Q3 2026?",
        f"How did {d['absent']} do on {d['short']} in Q3 2026?",
    )
    q(9, "near_miss", t, pa, {"abstain": True}, [])
    q(10, "out_of_scope", d["out_of_scope"], False, {"abstain": True}, [])
    t, pa = pick(
        11,
        f"Wasn't {p['seg_a']}'s {d['metric']} up 20% in Q3 2026?",
        f"I heard {p['seg_a']} jumped 20% on {d['short']} in Q3, right?",
    )
    q(
        11,
        "false_premise",
        t,
        pa,
        {"premise": 20.0, "value": p["a_q3"], "unit": "%"},
        [{"file": p["csv"], "needle": f"| {p['seg_a']} | Q3 2026 | {pct(p['a_q3'])} |"}],
    )
    other = "report_draft_v1.pdf" if p["draft"] else "slides.pdf"
    t, pa = pick(
        12,
        f"What result did {p['top_seg']} post in Q3 2026?",
        f"Which figure should I quote for {p['top_seg']}'s Q3 2026 result?",
    )
    q(
        12,
        "conflict",
        t,
        pa,
        {"conflict": [p["top"], p["top_old"]], "unit": "%"},
        [
            needle_report(f"{p['top_seg']} posted the strongest result at {pct(p['top'])}"),
            {"file": other, "needle": f"{p['top_seg']} posted the strongest result at {pct(p['top_old'])}"},
        ],
    )
    return qs


def write_package(root: Path, n: int, pdfs: bool = True) -> None:
    p = build(n)
    folder = root / p["id"]
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    (folder / "analysis.ipynb").write_text(notebook(p), encoding="utf-8", newline="\n")
    (folder / p["csv"]).write_text(results_csv(p), encoding="utf-8", newline="\n")
    report = report_md(p) if p["report"].endswith(".md") else report_html(p)
    (folder / p["report"]).write_text(report, encoding="utf-8", newline="\n")
    write_parquet(folder / p["d"]["monthly"], p)
    if pdfs:
        write_pdf(folder / "slides.pdf", slides_lines(p), landscape=True)
        if p["draft"]:
            write_pdf(folder / "report_draft_v1.pdf", [draft_lines(p)], landscape=False)
    truth = {
        "version": VERSION,
        "package": p["id"],
        "split": p["split"],
        "domain": p["d"]["domain"],
        "company": p["company"],
        "questions": questions(p),
    }
    (root / f"{p['id']}.truth.json").write_text(json.dumps(truth, indent=2) + "\n", encoding="utf-8", newline="\n")


def write_all(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for n in range(1, 9):
        write_package(root, n)


def compare(a: Path, b: Path) -> list[str]:
    """Files that differ (Parquet compared by content, not bytes)."""
    problems = []
    names = sorted(
        {p.relative_to(a).as_posix() for p in a.rglob("*") if p.is_file()}
        | {p.relative_to(b).as_posix() for p in b.rglob("*") if p.is_file()}
    )
    for name in names:
        x, y = a / name, b / name
        if not x.is_file() or not y.is_file():
            problems.append(f"{name}: only in one folder")
        elif name.endswith(".parquet"):
            import duckdb

            con = duckdb.connect(":memory:")
            try:
                rx = con.execute("SELECT * FROM read_parquet(?)", [str(x)]).fetchall()
                ry = con.execute("SELECT * FROM read_parquet(?)", [str(y)]).fetchall()
            finally:
                con.close()
            if rx != ry:
                problems.append(f"{name}: different rows")
        elif not filecmp.cmp(x, y, shallow=False):
            problems.append(f"{name}: different bytes")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="regenerate in a temp folder and compare with the committed")
    args = ap.parse_args()
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            write_all(Path(tmp))
            problems = compare(OUT, Path(tmp))
        for line in problems:
            print(line)
        print("OK: the packages are as generated" if not problems else f"{len(problems)} differences")
        return 1 if problems else 0
    write_all(OUT)
    print(f"Wrote 8 packages to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
