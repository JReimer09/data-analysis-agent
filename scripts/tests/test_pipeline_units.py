"""Unit-level regression tests: each locks in a specific fix the monitoring
agent made to the pipeline. If any of these fails, a previously-fixed bug has
regressed.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from pipeline import clean, eda, forecast, report, tabular


# --------------------------------------------------------------------------- #
# clean.py -- currency/symbol text must parse to numeric
# --------------------------------------------------------------------------- #
def test_clean_strips_currency_to_numeric():
    df = pd.DataFrame({"spend": ["$1,200.00", "$2,500.50", "$95.10", "$3,000.00", "$42.00"]})
    out, _ = clean.clean(df)
    assert pd.api.types.is_numeric_dtype(out["spend"]), "currency text should become numeric"
    assert out["spend"].iloc[1] == pytest.approx(2500.50)


def test_clean_leaves_true_categorical_as_text():
    df = pd.DataFrame({"region": ["North", "South", "North", "East", "West"]})
    out, _ = clean.clean(df)
    # The behavioural contract is that genuine categorical text is NOT coerced to
    # numeric/datetime -- it stays textual. We assert that directly rather than
    # checking ``dtype == object``: on pandas 2 a text column is object dtype, but
    # on pandas 3 the default text dtype is ``str`` (a StringDtype), so an
    # ``== object`` check is itself the pandas-2-ism this pipeline no longer relies
    # on. ``clean.is_text_dtype`` is the version-agnostic check used by the engine.
    assert not pd.api.types.is_numeric_dtype(out["region"]), \
        "genuine categorical text must not be coerced to numeric"
    assert clean.is_text_dtype(out["region"]), \
        "genuine categorical text must remain a text column"


def test_clean_normalises_dirty_categories():
    """Whitespace/case variants of the same category (e.g. ' EAST', 'east ', 'East')
    must collapse to one value so they don't inflate into spurious one-hot features."""
    df = pd.DataFrame({"region": ["east ", " EAST", "East", "west", "West"]})
    out, log = clean.clean(df)
    assert out["region"].nunique() == 2, "case/whitespace variants must collapse (East, West)"
    assert any("Normalised" in line for line in log), "normalisation must be logged"


# --------------------------------------------------------------------------- #
# eda.py -- ID-like columns (int AND string) excluded from analytics
# --------------------------------------------------------------------------- #
def test_id_like_cols_detects_int_and_string():
    n = 40
    df = pd.DataFrame({
        "int_id": np.arange(n),                       # unique int
        "str_id": [f"u{i}" for i in range(n)],        # unique string
        "category": (["a", "b"] * (n // 2)),          # genuine category -> NOT an ID
        "value": np.random.default_rng(0).normal(size=n),
    })
    ids = eda._id_like_cols(df)
    assert "int_id" in ids and "str_id" in ids
    assert "category" not in ids and "value" not in ids


def test_eda_excludes_id_columns_from_output(tmp_path, tricky_tabular_df):
    res = eda.run(tricky_tabular_df, tmp_path / "figs")
    captions = " ".join(c for c, _ in res["figures"])
    insights = " ".join(res["insights"])
    # No figure or insight should reference the ID columns
    assert "customer_id" not in captions and "account_ref" not in captions
    assert "ACC00000" not in insights, "unique string ID must not appear as 'most common' category"
    # All real columns are still reported in the column-type table
    assert set(res["columns"]) == set(tricky_tabular_df.columns)


# --------------------------------------------------------------------------- #
# tabular.py -- rare class doesn't crash; unique-int ID dropped from features
# --------------------------------------------------------------------------- #
def test_tabular_rare_class_no_crash(tmp_path, tricky_tabular_df):
    df, _ = clean.clean(tricky_tabular_df)
    res = tabular.run(df, target="tier", figdir=tmp_path / "figs")  # must not raise
    assert "accuracy" in res["metrics"]
    assert 0.0 <= res["metrics"]["accuracy"] <= 1.0


def test_tabular_drops_unique_int_id_from_features(tmp_path):
    n = 50
    rng = np.random.default_rng(3)
    df = pd.DataFrame({
        "row_id": np.arange(n),                       # unique int ID -> must be dropped
        "f1": rng.normal(size=n),
        "f2": rng.normal(size=n),
        "y": rng.integers(0, 2, n),
    })
    res = tabular.run(df, target="y", figdir=tmp_path / "figs")
    assert res["n_features"] == 2, "row_id should be excluded, leaving f1 and f2"


def test_tabular_flags_target_leakage(tmp_path):
    """A feature almost perfectly correlated with the target (e.g. a post-outcome,
    target-derived column) must raise a data-leakage warning -- and that warning
    must come AFTER the headline metric, so insights[0] stays the model result."""
    n = 80
    rng = np.random.default_rng(7)
    y = rng.integers(0, 2, n)
    df = pd.DataFrame({
        "leaky": y * 100.0 + rng.normal(0, 0.5, n),   # target-derived -> leakage
        "noise": rng.normal(size=n),
        "y": y,
    })
    res = tabular.run(df, target="y", figdir=tmp_path / "figs")
    joined = " ".join(res["insights"]).lower()
    assert "leakage" in joined, "a target-derived feature must raise a leakage warning"
    assert "leaky" in joined, "the leakage warning should name the offending feature"
    assert ("accuracy" in res["insights"][0].lower()
            or "random forest" in res["insights"][0].lower()), \
        "the headline model metric must remain the first insight, not a warning"


def test_tabular_warns_on_degenerate_classifier(tmp_path):
    """On a heavily imbalanced target with no informative features, the model
    predicts only the majority class. The high accuracy is a majority-class
    illusion, so a degenerate-classifier warning must be emitted."""
    rng = np.random.default_rng(0)
    df = pd.DataFrame({
        "x": rng.normal(size=200),          # uninformative feature
        "z": rng.normal(size=200),          # uninformative feature
        "y": [1] * 4 + [0] * 196,           # 2% minority class -> model only ever predicts 0
    })
    res = tabular.run(df, target="y", figdir=tmp_path / "figs")
    assert any("degenerate classifier" in ins.lower() for ins in res["insights"]), \
        "a classifier that never predicts the minority class must be flagged"


# --------------------------------------------------------------------------- #
# forecast.py -- irregular dates don't collapse to NaN; daily => annual period
# --------------------------------------------------------------------------- #
def test_seasonal_period_for_daily_is_annual():
    assert forecast._seasonal_periods("D") == 365, "daily data must use an annual cycle"


@pytest.mark.parametrize("freq,expected", [("ME", 12), ("W", 52), ("QE", 4), ("D", 365)])
def test_seasonal_period_mapping(freq, expected):
    assert forecast._seasonal_periods(freq) == expected


def test_forecast_irregular_dates_are_finite(tmp_path, irregular_ts_df):
    df, _ = clean.clean(irregular_ts_df)
    res = forecast.run(df, "month", "revenue", horizon=6, figdir=tmp_path / "figs")
    values = list(res["forecast"].values())
    assert len(values) == 6
    assert all(np.isfinite(v) for v in values), "irregular timestamps must not yield NaN forecasts"


def test_forecast_datetime_coerced_value_col_is_finite(tmp_path):
    """A numeric-looking value column that the clean stage mis-coerced to
    datetime64 (triggered by a stray text contaminant) must still yield finite
    forecasts. The value column is coerced with to_numeric directly; stringifying
    then symbol-stripping it first would mangle the timestamps into all-NaN and
    collapse the series to an empty endog."""
    dates = pd.date_range("2021-01-31", periods=30, freq="ME")
    vals = pd.to_datetime(np.arange(100, 130), unit="ns")  # value col IS datetime64
    df = pd.DataFrame({"month": dates, "revenue": vals})
    assert pd.api.types.is_datetime64_any_dtype(df["revenue"])  # precondition
    res = forecast.run(df, "month", "revenue", horizon=6, figdir=tmp_path / "figs")
    values = list(res["forecast"].values())
    assert len(values) == 6
    assert all(np.isfinite(v) for v in values), \
        "datetime-coerced value column must not collapse to NaN forecasts"


def test_forecast_daily_uses_seasonal(tmp_path, daily_seasonal_df):
    res = forecast.run(daily_seasonal_df, "Date", "Temp", horizon=30, figdir=tmp_path / "figs")
    assert res["freq"] == "D"
    assert res["seasonal"] is True, "3 years of daily data should trigger annual seasonality"


def test_mape_excludes_negative_actuals():
    """A single negative actual (e.g. a refund/credit note) must not blow up MAPE:
    the ratio sign-flips and a near-perfect prediction yields thousands of percent.
    Standard MAPE is only defined over positive actuals."""
    actual = np.array([-12.0, 100.0, 200.0])
    pred = np.array([0.0, 105.0, 195.0])
    # Only the two positive rows count: mean(|5|/100, |5|/200) * 100 = 3.75%
    assert forecast._mape(actual, pred) == pytest.approx(3.75)


def test_forecast_convergence_warning_in_insights(tmp_path, irregular_ts_df, monkeypatch):
    """When the Holt-Winters optimiser does not converge, a caveat must be added
    to the insights so it propagates to summary.json and the report."""
    class _FakeFit:
        mle_retvals = type("R", (), {"success": False})()

        def forecast(self, h):
            idx = pd.date_range("2024-01-31", periods=h, freq="ME")
            return pd.Series(np.linspace(200, 210, h), index=idx)

    class _FakeModel:
        def __init__(self, *a, **k):
            pass

        def fit(self):
            return _FakeFit()

    monkeypatch.setattr(forecast, "ExponentialSmoothing", _FakeModel)
    df, _ = clean.clean(irregular_ts_df)
    res = forecast.run(df, "month", "revenue", horizon=6, figdir=tmp_path / "figs")
    assert any("converge" in i.lower() for i in res["insights"]), \
        "non-convergence must produce a warning insight"


# --------------------------------------------------------------------------- #
# report.py -- per-class classification report is rendered in the DOCX
# --------------------------------------------------------------------------- #
def test_report_renders_classification_report(tmp_path):
    from docx import Document

    marker = "MINORITY_RECALL_0.47"
    sections = {
        "tabular": {
            "task": "classification", "target": "churn", "n_features": 5,
            "metrics": {"accuracy": 0.775, "f1_weighted": 0.77},
            "report_text": f"precision recall f1\nYes 0.60 {marker} 0.52",
            "figures": [], "insights": ["model trained"],
        }
    }
    out = report.build_docx(sections, clean_log=[], out_path=tmp_path / "r.docx", title="T")
    doc = Document(out)
    text = "\n".join(p.text for p in doc.paragraphs)
    assert marker in text, "per-class classification report must be rendered in the DOCX"


# --------------------------------------------------------------------------- #
# dtypes.py -- pandas 2/3 string-dtype agnosticism (kills the pandas<3 pin)
# --------------------------------------------------------------------------- #
def test_is_text_dtype_across_string_representations():
    """is_text_dtype must recognise object, the ``string`` extension dtype, and
    the pandas-3 default ``str`` dtype, while rejecting numeric/datetime."""
    from pipeline import dtypes

    assert dtypes.is_text_dtype(pd.Series(["a", "b"]))                 # default text
    assert dtypes.is_text_dtype(pd.Series(["a", "b"], dtype="string"))  # extension
    assert dtypes.is_text_dtype(pd.Series(["a", "b"], dtype=object))    # explicit object
    assert not dtypes.is_text_dtype(pd.Series([1.0, 2.0]))
    assert not dtypes.is_text_dtype(pd.Series(pd.to_datetime(["2021-01-01"])))


def test_clean_coerces_currency_on_stringdtype_column():
    """The currency->numeric coercion must fire when the input is a StringDtype
    column. On pandas 3 that is the *default* dtype for text; on pandas 2 we
    force it via ``astype('string')``. Either way this locks in the behaviour
    that the old ``dtype == object`` gate silently skipped on pandas 3."""
    df = pd.DataFrame(
        {"spend": pd.Series(["$1,200.00", "$2,500.50", "$95.10"], dtype="string")}
    )
    out, _ = clean.clean(df)
    assert pd.api.types.is_numeric_dtype(out["spend"]), \
        "currency text in a StringDtype column must coerce to numeric"
    assert out["spend"].iloc[1] == pytest.approx(2500.50)


def test_clean_normalises_stringdtype_categories():
    """Whitespace/case normalisation must also run on StringDtype text columns,
    not just legacy object columns."""
    df = pd.DataFrame(
        {"region": pd.Series(["east ", " EAST", "East", "west", "West"], dtype="string")}
    )
    out, log = clean.clean(df)
    assert out["region"].nunique() == 2
    assert any("Normalised" in line for line in log)
