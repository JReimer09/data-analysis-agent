"""Tests for the dtype-aware association primitive and the focused-question CLI.

These are additive regression tests for the new ``pipeline/associations.py``
module and ``ask.py`` -- they do not modify the bundled suite.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from pipeline import associations  # noqa: E402


@pytest.fixture
def df():
    rng = np.random.default_rng(0)
    n = 300
    region = rng.choice(["North", "South", "East", "West"], size=n)
    # spend depends strongly on region -> categorical/numeric association
    base = {"North": 50, "South": 90, "East": 60, "West": 70}
    spend = np.array([base[r] for r in region]) + rng.normal(0, 5, n)
    # tenure is linearly related to spend -> numeric/numeric correlation
    tenure = spend * 0.5 + rng.normal(0, 3, n)
    # plan correlated with region -> categorical/categorical association
    plan = np.where(region == "South", "premium", rng.choice(["basic", "premium"], n))
    return pd.DataFrame({"region": region, "spend": spend,
                         "tenure": tenure, "plan": plan})


def test_categorical_numeric_uses_eta_squared(df, tmp_path):
    out = associations.associate(df, "region", "spend", figdir=tmp_path)
    assert out["measure"] == "eta_squared"
    assert out["kind_pair"] == "categorical_numeric"
    assert out["value"] > 0.3  # region explains a lot of spend variance here
    assert out["strength"] == "strong"
    assert out["highest"][0] == "South"  # South has the highest base
    assert out["figure"] and Path(out["figure"]).exists()
    assert "explains" in out["summary"]


def test_argument_order_does_not_matter(df, tmp_path):
    a = associations.associate(df, "region", "spend", figdir=tmp_path)
    b = associations.associate(df, "spend", "region", figdir=tmp_path)
    assert a["measure"] == b["measure"] == "eta_squared"
    assert pytest.approx(a["value"], rel=1e-6) == b["value"]


def test_numeric_numeric_uses_pearson(df, tmp_path):
    out = associations.associate(df, "spend", "tenure", figdir=tmp_path)
    assert out["measure"] == "pearson"
    assert out["value"] > 0.5
    assert out["direction"] == "positive"
    assert "spearman" in out


def test_categorical_categorical_uses_cramers_v(df, tmp_path):
    out = associations.associate(df, "region", "plan", figdir=tmp_path)
    assert out["measure"] == "cramers_v"
    assert 0.0 <= out["value"] <= 1.0


def test_missing_column_raises(df):
    with pytest.raises(ValueError):
        associations.associate(df, "region", "nope")


def test_constant_numeric_is_graceful(tmp_path):
    d = pd.DataFrame({"x": [1, 1, 1, 1], "y": [2.0, 2.0, 2.0, 2.0]})
    out = associations.associate(d, "x", "y", figdir=tmp_path)
    assert out["value"] is None  # no variance -> no correlation, no crash


def test_ask_cli_associate(tmp_path):
    import ask
    data = SCRIPTS / "sample_tabular.csv"
    rc = ask.main(["--data", str(data), "--associate", "region", "monthly_charges",
                   "--outdir", str(tmp_path)])
    assert rc == 0
    answer = json.loads((tmp_path / "answer.json").read_text())
    assert answer["measure"] == "eta_squared"
    assert answer["a_kind"] == "categorical"
    assert answer["b_kind"] == "numeric"


def test_ask_cli_describe(tmp_path):
    import ask
    data = SCRIPTS / "sample_tabular.csv"
    rc = ask.main(["--data", str(data), "--describe", "monthly_charges",
                   "--outdir", str(tmp_path)])
    assert rc == 0
    answer = json.loads((tmp_path / "answer.json").read_text())
    assert answer["column"] == "monthly_charges"
    assert "stats" in answer
