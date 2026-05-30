---
name: analyze
description: >-
  Run a full data-analysis pipeline on a dataset: cleaning, EDA, optional
  tabular prediction (classification/regression) and time-series forecasting,
  producing a DOCX report plus optional HTML and PPTX. Use whenever the user
  wants to analyze, explore, model, forecast, or build a report from a CSV,
  TSV, Excel, Parquet, or JSON dataset. Triggers on requests like "analyze
  this data", "predict <column>", "forecast <metric>", or "build a report from
  <file>".
---

# Analyze a dataset

This skill wraps a Python CLI (`analyze.py`) that runs a nine-stage analysis
pipeline and writes a DOCX/HTML/PPTX report plus machine-readable JSON.

## Running it

The interpreter is the plugin venv created by the SessionStart hook. Resolve it
once at the top of the task:

```bash
VPY="${CLAUDE_PLUGIN_DATA}/venv/bin/python"
[ -x "$VPY" ] || VPY="${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe"
```

If neither exists, the dependency bootstrap has not completed — tell the user to
start a fresh Claude Code session (the `SessionStart` hook installs deps), or run
`"${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap_env.sh"` manually, and stop.

Invoke the pipeline from the **user's project directory** so outputs land where
they expect:

```bash
cd "${CLAUDE_PROJECT_DIR}"
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" <args>
```

## Building the argument string

Translate the user's intent into flags. Ask only for what you genuinely cannot
infer; otherwise proceed and state your assumptions.

| Flag | When to use |
| --- | --- |
| `--data <path>` | Always. Path to the dataset (CSV/TSV/Excel/Parquet/JSON). |
| `--target <col>` | When the user wants prediction. Enables tabular modeling + SHAP drivers. |
| `--task auto\|classification\|regression` | Default `auto`. Set explicitly only if the user is specific or auto-inference looks wrong. |
| `--date-col <col>` `--value-col <col>` | Both required to enable forecasting. |
| `--horizon <n>` | Forecast periods ahead (default 12). |
| `--filter "col==val"` | Keep only rows matching the expression before any stage. Operators: `==`, `!=`, `>`, `>=`, `<`, `<=`. Repeatable — multiple `--filter` flags are ANDed. Recorded in `run_status.json`; the report's run-notes appendix labels the output as a subset. Exits cleanly with `status=skipped` when the filtered slice has fewer than 10 rows. |
| `--segment <col>` | Run the full analysis once per distinct value of `<col>` (top 12 by frequency). Writes each into `outdir/<value>/` and emits `outdir/segments.json` indexing them. Combine with `--filter` to segment within a slice. |
| `--dashboard` | Generate a self-contained multi-panel `dashboard.html` (KPI tiles, embedded figures, findings table). Independent of `--no-html`; a user may want both or either. Panels for skipped stages are omitted. |
| `--pptx` | When the user wants a slide deck too. |
| `--no-html` | When the user explicitly does not want the interactive HTML report. |
| `--outdir <dir>` | Default `outputs/`. Honor any directory the user names. |
| `--title "<text>"` | When the user gives a report title. |

Examples:

```bash
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" --data sales.csv --target churned
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" --data sales.csv --date-col month --value-col revenue --horizon 12
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/analyze.py" --data data.xlsx --target price --task regression --pptx
```

## Reading the results — do not trust the exit code alone

The tabular and forecast stages **swallow exceptions**: on failure they print
`skipped` to stderr and the run still exits 0. So a zero exit code does NOT mean
every requested stage ran. After every run:

1. Scan **stderr** for `skipped` or tracebacks. If a stage the user asked for was
   skipped, say so plainly and report the reason.
2. Read `<outdir>/run_status.json` — per-stage `{status: ok|skipped|error,
   reason, duration_sec}`. This is the deterministic signal; prefer it over
   grepping stderr.
3. Read `<outdir>/summary.json` for the deliverable content:
   - `executive_summary` — a 4–6 sentence narrative; lead your reply with it.
   - `trust_score` / `trust_label` — data trustworthiness (0–10). Surface this.
   - `ranked_findings` — severity-sorted; each has `title`, `detail`, `level`,
     `headline_metric`, `related_figure`.
   - `recommended_actions` — actionable next steps.
   - `metrics`, `forecast`, `quality`, `drivers`, `backtest` — stage payloads.
4. Confirm the report files exist and are non-empty (`report.docx`, and
   `report.html` / `summary.pptx` if requested) plus `figures/*.png`.

## Reporting back to the user

Summarize in prose: the trust score and what drove it, the top findings, model
metrics or forecast headline, and the recommended actions — then point them to
the generated files by path (e.g. `outputs/report.docx`, `outputs/report.html`).
Do not paste the whole JSON. If any requested stage was skipped or errored, that
is the first thing to mention, with the reason from `run_status.json`.
