"""Data analysis agent CLI.

Ingests a dataset, cleans it, runs EDA, optional tabular prediction and/or
time-series forecasting, and produces a DOCX report (+ optional PPTX deck).

Examples:
  python analyze.py --data sales.csv --target churned
  python analyze.py --data sales.csv --date-col month --value-col revenue --horizon 12
  python analyze.py --data data.xlsx --target price --task regression --pptx
  python analyze.py --data sales.csv --target churned --no-html  # skip HTML artifact

summary.json schema
-------------------
Each analytical stage now emits structured findings (see pipeline/findings.py)
rather than bare strings, and summary.json reflects that:

  {
    "trust_score": float, "trust_label": str,
    "executive_summary": str,                # synthesised 4-6 sentence narrative
    "ranked_findings": [                      # severity-sorted Finding dicts
      {"id", "title", "detail", "level", "source_section",
       "evidence": {...}, "headline_metric": [value, label] | null,
       "related_figure": str | null, "text": <alias of detail>}
    ],
    "recommended_actions": [str],             # dispatched on finding.id
    "insights": [str],                        # legacy flat list (= finding.detail)
    "metrics", "forecast", "quality", "drivers", "backtest": <stage payloads>
  }
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

import pandas as pd

from pipeline import (
    clean,
    drivers,
    eda,
    forecast,
    html_report,
    ingest,
    quality,
    report,
    synthesis,
    tabular,
)


_MIN_FILTER_ROWS = 10
_MAX_SEGMENTS = 12
# Longer operators first so ">=" is found before ">" etc.
_FILTER_OPS = ["==", "!=", ">=", "<=", ">", "<"]


def _parse_filter(expr: str) -> tuple[str, str, str]:
    """Parse 'col op value' into (col, op, value_str). No eval."""
    for op in _FILTER_OPS:
        if op in expr:
            idx = expr.find(op)
            col = expr[:idx].strip()
            val = expr[idx + len(op):].strip()
            if col:
                return col, op, val
    raise ValueError(
        f"No supported operator (==, !=, >, >=, <, <=) in filter: {expr!r}")


def _apply_filter_expr(df: "pd.DataFrame", expr: str) -> "pd.DataFrame":
    """Apply one filter expression to df; returns filtered df (no eval)."""
    col, op, val_str = _parse_filter(expr)
    if col not in df.columns:
        raise ValueError(
            f"Filter column {col!r} not found in dataset columns: {list(df.columns)}")
    series = df[col]
    if pd.api.types.is_numeric_dtype(series):
        try:
            val: object = float(val_str)
        except ValueError:
            raise ValueError(
                f"Cannot coerce {val_str!r} to numeric for column {col!r}")
    elif pd.api.types.is_datetime64_any_dtype(series):
        val = pd.Timestamp(val_str)
    else:
        val = val_str
    _ops = {
        "==": lambda s, v: s == v, "!=": lambda s, v: s != v,
        ">":  lambda s, v: s > v,  ">=": lambda s, v: s >= v,
        "<":  lambda s, v: s < v,  "<=": lambda s, v: s <= v,
    }
    return df[_ops[op](series, val)].reset_index(drop=True)


def _build_seg_argv(argv: list[str], seg_col: str, seg_val: object,
                    seg_outdir: Path) -> list[str]:
    """Build argv for a segment sub-run: remove --segment, set --outdir, add --filter."""
    result: list[str] = []
    i = 0
    has_outdir = False
    while i < len(argv):
        tok = argv[i]
        if tok == "--segment":
            i += 2  # skip --segment and its value
        elif tok == "--outdir":
            result.extend(["--outdir", str(seg_outdir)])
            has_outdir = True
            i += 2
        else:
            result.append(tok)
            i += 1
    if not has_outdir:
        result.extend(["--outdir", str(seg_outdir)])
    result.extend(["--filter", f"{seg_col}=={seg_val}"])
    return result


def main(argv: list[str] | None = None) -> int:
    effective_argv = list(argv) if argv is not None else sys.argv[1:]
    ap = argparse.ArgumentParser(description="Data analysis agent")
    ap.add_argument("--data", required=True, help="Path to CSV/TSV/Excel/Parquet/JSON dataset")
    ap.add_argument("--target", help="Target column for tabular prediction")
    ap.add_argument("--task", default="auto",
                    choices=["auto", "classification", "regression"])
    ap.add_argument("--date-col", help="Datetime column for forecasting")
    ap.add_argument("--value-col", help="Value column for forecasting")
    ap.add_argument("--horizon", type=int, default=12, help="Forecast periods ahead")
    ap.add_argument("--outdir", default="outputs", help="Output directory")
    ap.add_argument("--pptx", action="store_true", help="Also generate a PPTX summary deck")
    ap.add_argument("--no-html", action="store_true",
                    help="Skip the interactive HTML report (on by default)")
    ap.add_argument("--title", default=None, help="Report title")
    ap.add_argument("--filter", action="append", dest="filters", default=[],
                    metavar="EXPR",
                    help="Keep only rows matching EXPR (e.g. 'region==South'). "
                         "Repeatable; multiple filters are ANDed.")
    ap.add_argument("--segment", metavar="COL",
                    help=f"Run the full analysis once per distinct value of COL "
                         f"(top {_MAX_SEGMENTS} by frequency). Writes each into "
                         "outdir/<value>/ and emits outdir/segments.json.")
    ap.add_argument("--dashboard", action="store_true",
                    help="Also generate a multi-panel HTML dashboard (dashboard.html), "
                         "independent of --no-html.")
    args = ap.parse_args(effective_argv)

    outdir = Path(args.outdir)
    figdir = outdir / "figures"
    title = args.title or f"Analysis of {Path(args.data).name}"

    # Start each run from a clean figures directory so stale PNGs from a previous
    # run don't linger alongside (and misrepresent) the current outputs.
    if figdir.exists():
        shutil.rmtree(figdir, ignore_errors=True)

    # Per-stage outcome, written to run_status.json so downstream tooling gets a
    # deterministic, machine-readable signal instead of grepping stderr for
    # "skipped". Keys are the eight stage names; values are
    # {"status": ok|skipped|error, "reason": str|None, "duration_sec": float}.
    run_status: dict = {}

    def _run_stage(name: str, fn, *, swallow: bool):
        """Time `fn`, record its outcome in run_status, and return (result, error).

        `swallow` mirrors which stages analyze.py already lets fail soft: on an
        exception we record status 'error' (with type + message) either way, but
        only re-raise for stages that are NOT meant to be optional. This records
        behaviour without changing which stages swallow."""
        start = time.perf_counter()
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001 - record, then honour the stage's policy
            run_status[name] = {
                "status": "error",
                "reason": f"{type(e).__name__}: {e}",
                "duration_sec": round(time.perf_counter() - start, 4),
            }
            if not swallow:
                raise
            return None, e
        run_status[name] = {
            "status": "ok",
            "reason": None,
            "duration_sec": round(time.perf_counter() - start, 4),
        }
        return result, None

    def _skip_stage(name: str, reason: str) -> None:
        run_status[name] = {"status": "skipped", "reason": reason, "duration_sec": 0.0}

    print(f"[1/9] Loading {args.data} ...")
    df, _ = _run_stage("load", lambda: ingest.load(args.data), swallow=False)
    print(f"      loaded {df.shape[0]} rows x {df.shape[1]} columns")

    # Apply --filter(s) right after load, before raw_df is set, so both df and
    # raw_df are the same filtered slice (forecast and quality read raw_df).
    if args.filters:
        for _expr in args.filters:
            df = _apply_filter_expr(df, _expr)
        _filter_desc = " AND ".join(args.filters)
        _filter_note = f"{_filter_desc} -> {len(df)} rows"
        run_status["filter"] = {"status": "ok", "reason": _filter_note, "duration_sec": 0.0}
        print(f"      filter: {_filter_note}")
        if len(df) < _MIN_FILTER_ROWS:
            _reason = (f"filtered slice has only {len(df)} rows "
                       f"(minimum {_MIN_FILTER_ROWS} required to model/forecast)")
            run_status["filter"]["status"] = "skipped"
            run_status["filter"]["reason"] = _reason
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "run_status.json").write_text(
                json.dumps(run_status, indent=2, default=str))
            print(f"      ! {_reason}", file=sys.stderr)
            return 0

    # Handle --segment: loop per distinct value, recurse for each, then return.
    if args.segment:
        seg_col = args.segment
        if seg_col not in df.columns:
            print(f"! Segment column {seg_col!r} not found in dataset", file=sys.stderr)
            return 1
        top_vals = df[seg_col].value_counts().head(_MAX_SEGMENTS).index.tolist()
        outdir.mkdir(parents=True, exist_ok=True)
        run_status["segment"] = {
            "status": "ok",
            "reason": (f"col={seg_col}; {len(top_vals)} segment(s): "
                       + ", ".join(str(v) for v in top_vals)),
            "duration_sec": 0.0,
        }
        segments_index = []
        for _val in top_vals:
            _safe = str(_val).replace("/", "_").replace("\\", "_").replace(" ", "_")
            _seg_outdir = outdir / _safe
            _seg_argv = _build_seg_argv(effective_argv, seg_col, _val, _seg_outdir)
            print(f"\n--- Segment: {seg_col}={_val} ---")
            _rc = main(_seg_argv)
            segments_index.append({
                "column": seg_col, "value": str(_val),
                "outdir": str(_seg_outdir),
                "status": "ok" if _rc == 0 else "error",
            })
        (outdir / "segments.json").write_text(
            json.dumps(segments_index, indent=2, default=str))
        (outdir / "run_status.json").write_text(
            json.dumps(run_status, indent=2, default=str))
        print(f"\nSegments index: {outdir / 'segments.json'}")
        return 0

    # Preserve the raw (pre-clean) DataFrame so that the forecast stage can
    # re-read the original value column before any global imputation was applied.
    # When --filter was active, raw_df is the post-filter, pre-clean copy so
    # every downstream stage (quality, forecast) sees the same filtered slice.
    raw_df = df.copy()

    print("[2/9] Cleaning ...")
    res, _ = _run_stage("clean", lambda: clean.clean(df), swallow=False)
    df, clean_log = res
    for line in clean_log:
        print("      - " + line)

    sections: dict = {}

    # Data quality scorecard runs right after cleaning so the report leads with
    # data-quality context before any modeling.
    print("[3/9] Data quality scorecard ...")
    # Run the quality scorecard on the RAW (pre-clean) DataFrame so that the
    # report reflects the actual state of the data as it arrived: true missing
    # rates, real duplicate counts, and pre-imputation skewness. Running it on
    # the cleaned df would silently hide every data-quality issue that cleaning
    # fixed, giving readers a false impression that the data was pristine.
    res, err = _run_stage("quality", lambda: quality.run(raw_df, figdir), swallow=True)
    if err is None:
        sections["quality"] = res
        print("      " + sections["quality"]["insights"][0])
    else:  # noqa: BLE001 - optional stage, never block the run
        print(f"      ! data quality scorecard skipped: {err}", file=sys.stderr)

    print("[4/9] EDA ...")
    res, _ = _run_stage("eda", lambda: eda.run(df, figdir), swallow=False)
    sections["eda"] = res

    if args.target:
        print(f"[5/9] Tabular modeling (target='{args.target}') ...")
        res, err = _run_stage(
            "tabular", lambda: tabular.run(df, args.target, figdir, args.task,
                                           raw_df=raw_df), swallow=True
        )
        if err is None:
            sections["tabular"] = res
            print("      " + sections["tabular"]["insights"][0])
        else:  # noqa: BLE001 - surface modeling errors, continue report
            print(f"      ! tabular modeling skipped: {err}", file=sys.stderr)
    else:
        print("[5/9] Tabular modeling skipped (no --target)")
        _skip_stage("tabular", "no --target supplied")

    # SHAP driver analysis explains the model trained above; only runs when the
    # tabular stage succeeded and handed back a fitted model.
    tab = sections.get("tabular")
    if tab and tab.get("_model") is not None:
        print("[6/9] SHAP driver analysis ...")
        res, err = _run_stage(
            "drivers",
            lambda: drivers.run(tab["_model"], tab["_X_holdout"], tab["task"], figdir),
            swallow=True,
        )
        if err is None:
            sections["drivers"] = res
            print("      " + sections["drivers"]["insights"][0])
        else:  # noqa: BLE001
            print(f"      ! SHAP driver analysis skipped: {err}", file=sys.stderr)
    else:
        print("[6/9] SHAP driver analysis skipped (no tabular model)")
        _skip_stage("drivers", "no fitted model")

    if args.date_col and args.value_col:
        print(f"[7/9] Forecasting ('{args.value_col}' over {args.horizon}) ...")
        res, err = _run_stage(
            "forecast",
            lambda: forecast.run(df, args.date_col, args.value_col, args.horizon, figdir,
                                 raw_df=raw_df),
            swallow=True,
        )
        if err is None:
            sections["forecast"] = res
            print("      " + sections["forecast"]["insights"][0])
        else:  # noqa: BLE001
            print(f"      ! forecasting skipped: {err}", file=sys.stderr)
    else:
        print("[7/9] Forecasting skipped (need --date-col and --value-col)")
        _skip_stage("forecast", "no --date-col/--value-col")

    # Synthesis layer: severity-tag every insight, score data trustworthiness,
    # and write the executive summary + recommended actions that all three report
    # formats lead with. Runs after every analytical stage, before any report.
    dataset_name = Path(args.data).name
    print("[synthesis] Scoring trustworthiness & building executive summary ...")
    synth, err = _run_stage(
        "synthesis", lambda: synthesis.run(sections, dataset_name), swallow=True
    )
    if err is None and synth is not None:
        print(f"      trustworthiness {synth['trust']['score']}/10 "
              f"({synth['trust']['label']})")
    else:  # noqa: BLE001 - report degrades gracefully without synthesis
        print(f"      ! synthesis skipped: {err}", file=sys.stderr)
        synth = None

    # Interactive HTML artifact (on by default; --no-html opts out). Built before
    # the DOCX so the DOCX run-notes appendix can list it and reference its path.
    # swallow=True: a rendering failure here must not kill the run.
    html_path: str | None = None
    if args.no_html:
        print("[8/9] HTML report skipped (--no-html)")
        _skip_stage("html", "--no-html supplied")
    else:
        print("[8/9] Building interactive HTML report ...")
        res, err = _run_stage(
            "html",
            lambda: html_report.build(sections, clean_log, outdir / "report.html",
                                      title, synth=synth, run_status=run_status,
                                      dataset_name=dataset_name),
            swallow=True,
        )
        if err is None:
            html_path = str(res)
            print(f"      HTML: {html_path}")
        else:  # noqa: BLE001
            print(f"      ! HTML report skipped: {err}", file=sys.stderr)

    # Dashboard (independent of --no-html; a user may want both or either).
    if args.dashboard:
        print("[dashboard] Building HTML dashboard ...")
        res, err = _run_stage(
            "dashboard",
            lambda: html_report.build_dashboard(
                sections, synth, run_status,
                outdir / "dashboard.html", title, dataset_name,
            ),
            swallow=True,
        )
        if err is None:
            print(f"      Dashboard: {res}")
        else:
            print(f"      ! Dashboard skipped: {err}", file=sys.stderr)
    else:
        _skip_stage("dashboard", "--dashboard not supplied")

    print("[9/9] Building report ...")

    def _build_report() -> None:
        docx_path = report.build_docx(
            sections, clean_log, outdir / "report.docx", title,
            synth=synth, run_status=run_status, dataset_name=dataset_name,
            html_path=html_path,
        )
        print(f"      DOCX: {docx_path}")
        if args.pptx:
            pptx_path = report.build_pptx(
                sections, outdir / "summary.pptx", title,
                synth=synth, run_status=run_status, dataset_name=dataset_name,
            )
            print(f"      PPTX: {pptx_path}")

    _run_stage("report", _build_report, swallow=False)

    # Machine-readable summary
    summary = {
        "trust_score": (synth or {}).get("trust", {}).get("score"),
        "trust_label": (synth or {}).get("trust", {}).get("label"),
        "executive_summary": (synth or {}).get("executive_summary"),
        "ranked_findings": (synth or {}).get("ranked_findings", []),
        "recommended_actions": (synth or {}).get("recommended_actions", []),
        "insights": report._all_insights(sections),
        "metrics": sections.get("tabular", {}).get("metrics", {}),
        "forecast": sections.get("forecast", {}).get("forecast", {}),
        "quality": sections.get("quality", {}).get("metrics", {}),
        "drivers": sections.get("drivers", {}).get("ranked", []),
        "backtest": sections.get("forecast", {}).get("backtest", {}),
    }
    (outdir / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    print(f"      JSON: {outdir / 'summary.json'}")
    (outdir / "run_status.json").write_text(json.dumps(run_status, indent=2, default=str))
    print(f"      JSON: {outdir / 'run_status.json'}")
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
