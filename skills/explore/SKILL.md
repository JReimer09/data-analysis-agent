---
name: explore
description: >-
  Turn a natural-language analytics request into a plan and execute it. Reads
  the request, inspects the dataset's schema, decides whether it needs a full
  report, a focused single-question answer, a forecast, or a segmented view,
  states its assumptions, and dispatches to the right tool (analyze.py or
  ask.py). Use this as the DEFAULT entry point when the user describes what
  they want in plain English rather than naming flags — e.g. "build a dashboard
  of past performance and sales projections for Product X", "find the
  correlation between customer location and monthly spend", "what drives
  churn?", "summarise this data". For a known full-pipeline run with explicit
  intent, the `analyze` skill is still fine to use directly.
---

# Explore: plan and execute an analytics request

This skill is the planning layer over the analysis engine. The engine exposes
two CLIs that share the same ingest + clean front-end:

- **`analyze.py`** — the full nine-stage pipeline → DOCX/HTML/PPTX report
  (cleaning, quality, EDA, optional prediction, SHAP drivers, forecasting,
  synthesis). Use for "analyze / explore / report / predict / forecast".
- **`ask.py`** — a focused-question CLI that runs exactly one primitive and
  prints a short answer + one figure. Use for a single targeted question that a
  whole report would bury.

Your job: read the request, look at the data, pick the route, state your
assumptions, run it, and report back in prose.

## 0 — Resolve the interpreter and project dir

```bash
VPY="${CLAUDE_PLUGIN_DATA}/venv/bin/python"
[ -x "$VPY" ] || VPY="${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe"
cd "${CLAUDE_PROJECT_DIR}"
```

If `$VPY` does not exist, the dependency bootstrap has not finished — tell the
user to start a fresh Claude Code session (the `SessionStart` hook installs
deps) or run `"${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap_env.sh"` manually, and
stop.

## 1 — Look at the data before deciding (always do this first)

You cannot route well without knowing the columns and their types. Peek once
(this uses the engine's own loader, so it works for CSV/TSV/Excel/Parquet/JSON):

```bash
"$VPY" - "<path-to-data>" <<'PY'
import sys; sys.path.insert(0, "${CLAUDE_PLUGIN_ROOT}/scripts")
from pipeline import ingest
df = ingest.load(sys.argv[1])
print("rows,cols:", df.shape)
for c in df.columns:
    kind = "numeric" if str(df[c].dtype).startswith(("int","float")) else "categorical/other"
    print(f"  {c}\t{df[c].dtype}\t{kind}\tnunique={df[c].nunique(dropna=True)}")
print(df.head(3).to_string())
PY
```

Use the schema to map the user's words to real column names (e.g. "monthly
spend" → `monthly_charges`, "customer location" → `region`). If a referenced
concept has no plausible column, say so and ask — don't guess a column that
isn't there.

## 2 — Classify the request into a route

Decide which ONE of these the request most needs. When it spans several
(e.g. "past performance **and** projections"), that's the full report or a
dashboard, not a single question.

| Route | Signals | Tool |
| --- | --- | --- |
| **Focused question** | One specific relationship or stat: "correlation between X and Y", "is A related to B", "summarise column C", "average X by Y" | `ask.py` |
| **Prediction** | "what predicts / drives X", "classify", "model X" | `analyze.py --target X` |
| **Forecast** | "project / forecast / next N months of a metric over time" | `analyze.py --date-col … --value-col … --horizon N` |
| **Full report / dashboard** | "analyze this", "give me a report", "dashboard", "overview", multiple asks at once | `analyze.py` (+ `--pptx`, HTML on by default) |
| **Segmented** ("for Product X") | a filter to one slice before any of the above | see §4 |

State the route and your assumptions in one or two sentences before running,
e.g.: *"'Customer location' is categorical (`region`) and 'monthly spend' is
numeric (`monthly_charges`), so I'll measure their association with η²/ANOVA
rather than a Pearson correlation, which only applies to two numeric columns."*

## 3 — Execute

**Focused question** — association picks the right statistic from the dtype
pair automatically (Pearson/Spearman for numeric×numeric, η²+ANOVA for
categorical×numeric, Cramér's V for categorical×categorical):

```bash
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/ask.py" --data <path> --associate <colA> <colB>
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/ask.py" --data <path> --describe <col>
```

Read `outputs/answer.json` (`summary`, `measure`, `value`, `strength`, and the
`figure` path) and answer in prose. Lead with the plain-English `summary`.

**Prediction / forecast / full report** — hand off to the `analyze` skill's
flag-building table; the same flags apply:

```bash
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" --data <path> --target <col>
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" --data <path> --date-col <d> --value-col <v> --horizon <n>
```

After an `analyze.py` run, follow the `analyze` skill's "reading the results"
guidance: check `run_status.json` for skipped/errored stages, then summarise
`summary.json` (trust score, top findings, recommended actions) and point to
`outputs/report.docx` / `report.html`.

## 4 — Segmenting to one slice ("for Product X")

A request like *"…for Product X"* means: restrict the data to rows where some
column equals `Product X`, then run the route above on that slice.

Until the engine grows a native `--filter` flag (see the note below), do this
**without editing the engine**: write the filtered slice to a temp CSV with the
loader, then point the normal CLI at it.

```bash
"$VPY" - "<path>" "<column>" "<value>" "${CLAUDE_PROJECT_DIR}/.slice.csv" <<'PY'
import sys; sys.path.insert(0, "${CLAUDE_PLUGIN_ROOT}/scripts")
from pipeline import ingest
df = ingest.load(sys.argv[1])
col, val, out = sys.argv[2], sys.argv[3], sys.argv[4]
sub = df[df[col].astype(str) == val]
print(f"filtered {len(df)} -> {len(sub)} rows where {col} == {val}")
sub.to_csv(out, index=False)
PY
# then, e.g. forecast that product's sales over time:
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" --data "${CLAUDE_PROJECT_DIR}/.slice.csv" \
    --date-col <date> --value-col <sales> --title "Product X analysis"
```

If the filtered slice is empty or tiny, say so and stop — don't forecast a
handful of rows.

## 4 — Filtering / segmenting ("for Product X")

A request like *"…for Product X"* means: restrict the data to rows where some
column equals `Product X`, then run the route above on that slice.

Use the engine's native `--filter` flag — no temp-CSV workaround needed:

```bash
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" \
    --data <path> --filter "region==South" --title "South region analysis"
```

Multiple `--filter` flags are ANDed together. Supported operators: `==`, `!=`,
`>`, `>=`, `<`, `<=`. The comparison value is coerced to the column's dtype
automatically.

For **running the analysis once per distinct value** of a column (e.g. one
report per product, one per region), use `--segment`:

```bash
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" \
    --data <path> --segment region
```

This writes `outputs/<value>/report.docx` (etc.) for each of the top 12 values
by frequency, plus a top-level `outputs/segments.json` indexing all of them.
Filter and segment can be combined.

If the filtered slice is too small (< 10 rows), the engine records
`status=skipped` in `run_status.json` and exits cleanly — it does not crash.

## 5 — Dashboard output

For a "dashboard" request, use `--dashboard`. It produces a self-contained
multi-panel `outputs/dashboard.html` (KPI tiles, embedded figures, findings
table) independent of the narrative `report.html`:

```bash
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" \
    --data <path> --dashboard
```

`--dashboard` and `--no-html` are independent; a user may want both or either.
Panels for skipped stages (no `--target`, no forecast) are omitted gracefully.
The dashboard reads only from the same in-memory payloads as `report.html`, so
it cannot disagree with the DOCX or HTML report.
