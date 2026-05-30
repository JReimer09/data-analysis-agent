"""End-to-end regression tests: run analyze.py as a subprocess against tricky
datasets and assert the whole pipeline produces valid artifacts without
silently skipping stages.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent


def _run_analyze(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "analyze.py", *args],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )


def test_e2e_tabular_tricky(tmp_path, tricky_tabular_df):
    data = tmp_path / "tab.csv"
    tricky_tabular_df.to_csv(data, index=False)
    outdir = tmp_path / "out"

    proc = _run_analyze(["--data", str(data), "--target", "tier", "--outdir", str(outdir)])

    assert proc.returncode == 0, proc.stderr
    # A zero exit code is not enough -- the tabular stage must not have been skipped.
    assert "tabular modeling skipped" not in proc.stderr, proc.stderr

    assert (outdir / "report.docx").stat().st_size > 0
    summary = json.loads((outdir / "summary.json").read_text())
    assert summary["metrics"].get("accuracy") is not None, "tabular metrics must be present"
    assert summary["insights"], "report should contain insights"


def test_e2e_forecast_irregular(tmp_path, irregular_ts_df):
    data = tmp_path / "ts.csv"
    irregular_ts_df.to_csv(data, index=False)
    outdir = tmp_path / "out"

    proc = _run_analyze([
        "--data", str(data), "--date-col", "month",
        "--value-col", "revenue", "--horizon", "6", "--outdir", str(outdir),
    ])

    assert proc.returncode == 0, proc.stderr
    assert "forecasting skipped" not in proc.stderr, proc.stderr

    summary = json.loads((outdir / "summary.json").read_text())
    fc = summary.get("forecast", {})
    assert len(fc) == 6, "expected 6 forecast points"
    assert all(np.isfinite(float(v)) for v in fc.values()), "forecast values must be finite"
