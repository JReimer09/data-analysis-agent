"""Regression tests for --filter, --segment, and --dashboard flags.

Adds to (but does not modify) the bundled 22-test suite.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent   # scripts/
SAMPLE = ROOT / "sample_tabular.csv"


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "analyze.py", *args],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )


# ── Task 1: --filter ──────────────────────────────────────────────────────── #

def test_filter_selects_known_subset(tmp_path):
    """--filter region==South keeps exactly the South rows (verified against
    pandas directly so the test is self-documenting and data-independent)."""
    df_full = pd.read_csv(SAMPLE)
    expected_n = int((df_full["region"] == "South").sum())
    assert expected_n > 0, "sample_tabular.csv must have at least one South row"

    proc = _run([
        "--data", str(SAMPLE),
        "--filter", "region==South",
        "--no-html", "--outdir", str(tmp_path),
    ])
    assert proc.returncode == 0, proc.stderr

    status = json.loads((tmp_path / "run_status.json").read_text())
    assert "filter" in status, "run_status.json must record a 'filter' entry"
    assert status["filter"]["status"] == "ok"
    # The reason string embeds the post-filter row count, e.g. "region==South -> 98 rows"
    assert str(expected_n) in status["filter"]["reason"], (
        f"Expected row count {expected_n} in filter reason: {status['filter']['reason']!r}")


def test_filter_too_small_records_skipped_not_traceback(tmp_path):
    """A filter that leaves < 10 rows must record status='skipped', not crash."""
    proc = _run([
        "--data", str(SAMPLE),
        "--filter", "tenure_months==9999",   # no rows will match
        "--no-html", "--outdir", str(tmp_path),
    ])
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr, "must not raise an exception"

    status = json.loads((tmp_path / "run_status.json").read_text())
    assert "filter" in status
    assert status["filter"]["status"] == "skipped", (
        "too-small filter must record status='skipped'")


# ── Task 1: --segment ─────────────────────────────────────────────────────── #

def test_segment_region_produces_subdirs_and_index(tmp_path):
    """--segment region writes one outdir/<value>/ per region with report.docx,
    plus a top-level segments.json indexing them all."""
    df_full = pd.read_csv(SAMPLE)
    expected_vals = df_full["region"].value_counts().head(12).index.tolist()

    proc = _run([
        "--data", str(SAMPLE),
        "--segment", "region",
        "--no-html", "--outdir", str(tmp_path),
    ])
    assert proc.returncode == 0, proc.stderr

    seg_index_path = tmp_path / "segments.json"
    assert seg_index_path.exists(), "segments.json must be written"
    seg_index = json.loads(seg_index_path.read_text())

    seg_vals = [s["value"] for s in seg_index]
    for val in expected_vals:
        assert str(val) in seg_vals, f"Segment {val!r} missing from segments.json"

    for seg in seg_index:
        seg_dir = Path(seg["outdir"])
        assert seg_dir.is_dir(), f"Segment output directory missing: {seg_dir}"
        assert (seg_dir / "report.docx").exists(), (
            f"report.docx missing in segment dir {seg_dir}")


# ── Task 2: --dashboard ───────────────────────────────────────────────────── #

def test_dashboard_tabular_run_produces_nonempty_file(tmp_path):
    """--dashboard on a tabular run writes a non-empty dashboard.html and records
    status='ok' in run_status.json."""
    proc = _run([
        "--data", str(SAMPLE),
        "--target", "churned",
        "--dashboard", "--no-html",
        "--outdir", str(tmp_path),
    ])
    assert proc.returncode == 0, proc.stderr

    dash = tmp_path / "dashboard.html"
    assert dash.exists(), "dashboard.html must be created"
    assert dash.stat().st_size > 0, "dashboard.html must not be empty"

    status = json.loads((tmp_path / "run_status.json").read_text())
    assert "dashboard" in status
    assert status["dashboard"]["status"] == "ok"


def test_dashboard_eda_only_still_renders(tmp_path):
    """--dashboard with no --target and no --date-col (EDA-only) still produces
    a valid HTML file with at least the document skeleton."""
    proc = _run([
        "--data", str(SAMPLE),
        "--dashboard", "--no-html",
        "--outdir", str(tmp_path),
    ])
    assert proc.returncode == 0, proc.stderr

    dash = tmp_path / "dashboard.html"
    assert dash.exists(), "dashboard.html must exist even for EDA-only runs"
    content = dash.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in content
    assert dash.stat().st_size > 0
