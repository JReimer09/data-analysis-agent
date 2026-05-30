"""Shared pytest fixtures for the regression suite.

These build the "tricky" datasets the unit and end-to-end tests assert against.
Each fixture is shaped to exercise a specific hardening the pipeline encodes:

* ``tricky_tabular_df``  - carries both an integer and a string ID column (which
  EDA and tabular must exclude from analytics), a genuine categorical, real
  numeric features, and an imbalanced classification target with a singleton
  class (which forces the stratified-split fallback in ``tabular.run``).
* ``irregular_ts_df``    - monthly revenue on jittered, mid-month timestamps so
  ``pd.infer_freq`` returns ``None`` and the median-spacing fallback in
  ``forecast._infer_freq`` must kick in; values stay positive so MAPE is defined.
* ``daily_seasonal_df``  - three years of daily temperature with an annual cycle,
  enough points (>= 2*365) to trigger seasonal Holt-Winters at a daily frequency.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


@pytest.fixture
def tricky_tabular_df() -> pd.DataFrame:
    n = 130
    rng = np.random.default_rng(20240528)

    # Two ID columns that must be excluded from analytics/features:
    customer_id = np.arange(n)                              # unique integer PK
    account_ref = [f"ACC{i:05d}" for i in range(n)]         # unique string ID

    # A genuine low-cardinality categorical and two real numeric features.
    region = rng.choice(["East", "West", "North", "South"], size=n)
    usage_gb = rng.gamma(shape=2.0, scale=20.0, size=n).round(2)
    monthly_spend = (30 + 0.8 * usage_gb + rng.normal(0, 8, n)).round(2)

    # Imbalanced target with a singleton class. The singleton ("Platinum")
    # drives can_stratify -> False, exercising the random-split fallback; the
    # ordering below keeps the class counts: Bronze 70, Silver 50, Gold 9,
    # Platinum 1 (== n).
    tier = (["Bronze"] * 70) + (["Silver"] * 50) + (["Gold"] * 9) + (["Platinum"] * 1)
    rng.shuffle(tier)

    return pd.DataFrame({
        "customer_id": customer_id,
        "account_ref": account_ref,
        "region": region,
        "usage_gb": usage_gb,
        "monthly_spend": monthly_spend,
        "tier": tier,
    })


@pytest.fixture
def irregular_ts_df() -> pd.DataFrame:
    """36 monthly revenue points on irregular (mid-month, jittered) dates."""
    rng = np.random.default_rng(7)
    n_months = 36
    first_of_month = pd.date_range("2021-01-01", periods=n_months, freq="MS")
    # Jitter each timestamp by a random in-month day offset so the index is NOT
    # a clean monthly frequency -> pd.infer_freq returns None.
    jittered = [d + pd.Timedelta(days=int(rng.integers(0, 27))) for d in first_of_month]

    t = np.arange(n_months)
    trend = 120 + 2.5 * t
    seasonal = 18 * np.sin(2 * np.pi * (t % 12) / 12)
    noise = rng.normal(0, 6, n_months)
    revenue = (trend + seasonal + noise).round(2)
    revenue = np.clip(revenue, 1.0, None)  # keep strictly positive for MAPE

    return pd.DataFrame({"month": jittered, "revenue": revenue})


@pytest.fixture
def daily_seasonal_df() -> pd.DataFrame:
    """Three years of daily temperature with a clear annual cycle."""
    rng = np.random.default_rng(11)
    dates = pd.date_range("2021-01-01", periods=3 * 365, freq="D")
    day_of_year = dates.dayofyear.to_numpy()
    seasonal = 15 * np.sin(2 * np.pi * (day_of_year - 80) / 365)  # peak ~summer
    temp = (18 + seasonal + rng.normal(0, 2.0, len(dates))).round(2)
    temp = np.clip(temp, 0.1, None)  # strictly positive

    return pd.DataFrame({"Date": dates, "Temp": temp})
