"""Time-series forecasting via Holt-Winters exponential smoothing (statsmodels)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing

from .findings import Finding, insights_from
from .plotting import ACCENT, WARN, label_axes, new_fig, save_fig, set_style
from .dtypes import is_text_dtype


def _mape(actual: np.ndarray, pred: np.ndarray) -> float:
    # Mean absolute percentage error.  We exclude any point where the actual
    # value is zero (division blow-up) OR negative (sign flip makes the ratio
    # meaningless -- e.g. actual=-12 yields thousands-of-percent errors even for
    # a near-perfect prediction).  Returns NaN when no usable points remain.
    a, p = np.asarray(actual, float), np.asarray(pred, float)
    mask = a > 0
    if not mask.any():
        return float("nan")
    return float(np.mean(np.abs((a[mask] - p[mask]) / a[mask])) * 100)


def _rmse(actual: np.ndarray, pred: np.ndarray) -> float:
    a, p = np.asarray(actual, float), np.asarray(pred, float)
    return float(np.sqrt(np.mean((a - p) ** 2)))


def _mae(actual: np.ndarray, pred: np.ndarray) -> float:
    a, p = np.asarray(actual, float), np.asarray(pred, float)
    return float(np.mean(np.abs(a - p)))


def _agg(errors: list[dict]) -> dict:
    """Mean & median of each error metric across folds (NaN-safe)."""
    out: dict = {}
    for key in ("mape", "rmse", "mae"):
        vals = np.array([e[key] for e in errors], dtype=float)
        vals = vals[np.isfinite(vals)]
        out[f"mean_{key}"] = round(float(np.mean(vals)), 4) if vals.size else float("nan")
        out[f"median_{key}"] = round(float(np.median(vals)), 4) if vals.size else float("nan")
    return out


def _backtest(ts: pd.Series, horizon: int, use_seasonal: bool,
              seasonal_periods: int | None, figdir: Path) -> dict | None:
    """Expanding-window walk-forward backtest of the Holt-Winters model against
    a seasonal-naive benchmark.

    Each fold trains on an expanding history prefix and forecasts the next
    ``fold_h`` steps. We score the one-step-ahead point and the full multi-step
    horizon, then aggregate across folds. Returns ``None`` when the series is too
    short to carve out any valid fold.
    """
    n = len(ts)
    m = seasonal_periods if (use_seasonal and seasonal_periods) else 1
    fold_h = max(1, min(horizon, n // 6))
    n_folds = min(5, (n - max(2 * m, 10)) // fold_h) if fold_h else 0
    if n_folds < 1:
        return None

    values = ts.to_numpy(dtype=float)
    model_one, model_multi, naive_one, naive_multi = [], [], [], []
    last_fold = None

    for i in range(n_folds):
        cutoff = n - (n_folds - i) * fold_h
        if cutoff < max(2 * m, 10):
            continue
        train = ts.iloc[:cutoff]
        test = ts.iloc[cutoff:cutoff + fold_h]
        if test.empty:
            continue

        try:
            fold_seasonal = use_seasonal and len(train) >= 2 * (seasonal_periods or 0)
            fit = ExponentialSmoothing(
                train,
                trend="add",
                seasonal="add" if fold_seasonal else None,
                seasonal_periods=seasonal_periods if fold_seasonal else None,
                initialization_method="estimated",
            ).fit()
            pred = np.asarray(fit.forecast(len(test)), dtype=float)
        except Exception:  # noqa: BLE001 - skip a fold the model can't fit
            continue

        actual = test.to_numpy(dtype=float)
        # Seasonal-naive benchmark: repeat the value from ``m`` steps earlier.
        naive = np.array([
            values[cutoff + j - m] if cutoff + j - m >= 0 else values[cutoff - 1]
            for j in range(len(test))
        ], dtype=float)

        model_one.append({"mape": _mape(actual[:1], pred[:1]),
                          "rmse": _rmse(actual[:1], pred[:1]),
                          "mae": _mae(actual[:1], pred[:1])})
        model_multi.append({"mape": _mape(actual, pred),
                            "rmse": _rmse(actual, pred),
                            "mae": _mae(actual, pred)})
        naive_one.append({"mape": _mape(actual[:1], naive[:1]),
                         "rmse": _rmse(actual[:1], naive[:1]),
                         "mae": _mae(actual[:1], naive[:1])})
        naive_multi.append({"mape": _mape(actual, naive),
                          "rmse": _rmse(actual, naive),
                          "mae": _mae(actual, naive)})
        last_fold = (test.index, actual, pred)

    if not model_multi:
        return None

    figure = None
    if last_fold is not None:
        idx, actual, pred = last_fold
        fig, ax = new_fig(width_in=6.0, aspect=0.5)
        ax.plot(idx, actual, marker="o", label="actual", color=ACCENT)
        ax.plot(idx, pred, marker="x", linestyle="--", label="predicted", color=WARN)
        label_axes(ax, x="period", y="value",
                   title="Walk-forward backtest: most recent fold")
        ax.legend()
        path = save_fig(fig, figdir / "forecast_backtest.png")
        figure = ("Backtest: actual vs predicted (latest fold)", path)

    return {
        "n_folds": len(model_multi),
        "fold_horizon": fold_h,
        "model_one_step": _agg(model_one),
        "model_multi_step": _agg(model_multi),
        "naive_one_step": _agg(naive_one),
        "naive_multi_step": _agg(naive_multi),
        "figure": figure,
    }


def _infer_freq(idx: pd.DatetimeIndex) -> str | None:
    freq = pd.infer_freq(idx)
    if freq:
        return freq
    # fall back to median spacing
    deltas = idx.to_series().diff().dropna()
    if deltas.empty:
        return None
    days = deltas.dt.days.median()
    if days >= 360:
        return "YE"
    if days >= 28:
        return "ME"
    if days >= 6:
        return "W"
    return "D"


def run(df: pd.DataFrame, date_col: str, value_col: str, horizon: int, figdir: Path,
        raw_df: pd.DataFrame | None = None) -> dict:
    for c in (date_col, value_col):
        if c not in df.columns:
            raise ValueError(f"Column '{c}' not in dataset.")
    set_style()
    figdir.mkdir(parents=True, exist_ok=True)

    # Work from the raw value column before any global imputation has been applied.
    # If the caller supplies the original pre-clean DataFrame (raw_df), use it so
    # that entries the clean stage filled with a context-free global median (e.g.
    # "pending" -> 150.0) are recovered as NaN and filled by time-linear
    # interpolation instead, which is far more appropriate for a time series.
    # When raw_df is not available, fall back to the cleaned df.
    source_df = raw_df if raw_df is not None else df
    ts = source_df[[date_col, value_col]].copy()
    ts[date_col] = pd.to_datetime(ts[date_col], errors="coerce", format="mixed", dayfirst=False)
    ts = ts.dropna(subset=[date_col]).sort_values(date_col)
    # Coerce the value column to numeric. For text/object columns first strip
    # common currency/percent symbols so raw values like "$291.16" parse correctly
    # (non-parseable strings such as "pending"/"N/A" become NaN and are filled by
    # time-linear interpolation below). Already-numeric (or datetime-coerced)
    # columns are passed straight to to_numeric -- stringifying them first would
    # mangle the representation (e.g. a datetime rendered as text fails to parse).
    col = ts[value_col]
    if is_text_dtype(col):
        col = col.astype(str).str.replace(r"[$€£¥%,\s]", "", regex=True)
    ts[value_col] = pd.to_numeric(col, errors="coerce")

    # Detect negative values before aggregation.  A negative entry (e.g. a
    # credit note or data-entry error) will be silently averaged in with any
    # legitimate positive reading for the same date bucket, producing a
    # spuriously low aggregated value whose distortion is invisible once the
    # groupby collapses the rows.  We surface a targeted warning so the analyst
    # can decide whether to cap, remove, or recode the offending entries.
    _neg_mask = ts[value_col] < 0
    _neg_rows = ts[_neg_mask]
    _neg_warning: str | None = None
    if not _neg_rows.empty:
        _neg_detail = ", ".join(
            f"{str(r[date_col].date()) if hasattr(r[date_col], 'date') else str(r[date_col])}"
            f"={r[value_col]:.4g}"
            for _, r in _neg_rows.iterrows()
        )
        _neg_warning = (
            f"WARNING: {len(_neg_rows)} negative value(s) detected in '{value_col}' "
            f"before date aggregation ({_neg_detail}). Negative entries (e.g. credits "
            "or refunds) are averaged in with any positive readings for the same date "
            "bucket, producing a spuriously low aggregated value that can distort the "
            "forecast trend and seasonal component. Consider reviewing or removing "
            "these rows before forecasting."
        )

    ts = ts.groupby(date_col, as_index=True)[value_col].mean()

    freq = _infer_freq(ts.index)
    if freq:
        # Use resample() rather than asfreq() so that irregular timestamps
        # (e.g. mid-month dates) are bucketed into the target frequency bins
        # rather than silently dropped, which would leave mostly-NaN series.
        # Use time-linear interpolation so empty/NaN bins are filled by their
        # temporal neighbours rather than a global statistic.
        ts = ts.resample(freq).mean().interpolate(method="time")

    seasonal_periods = _seasonal_periods(freq)
    use_seasonal = seasonal_periods and len(ts) >= 2 * seasonal_periods

    # Detect IQR outlier data-points in the (possibly resampled) training series.
    # When seasonal smoothing is active, an outlier in a particular calendar-period
    # slot (e.g. June, October) inflates that slot's seasonal component, causing
    # the corresponding future forecast periods to be systematically over-estimated.
    # We identify which months/periods are affected so we can warn the user.
    _outlier_periods: list[str] = []
    if use_seasonal:
        ts_vals = ts.to_numpy(dtype=float)
        ts_q1, ts_q3 = float(np.percentile(ts_vals, 25)), float(np.percentile(ts_vals, 75))
        ts_iqr = ts_q3 - ts_q1
        if ts_iqr > 0:
            ts_lo, ts_hi = ts_q1 - 1.5 * ts_iqr, ts_q3 + 1.5 * ts_iqr
            for dt, val in ts.items():
                if float(val) < ts_lo or float(val) > ts_hi:
                    _outlier_periods.append(
                        str(dt.date()) if hasattr(dt, "date") else str(dt)
                    )

    # Walk-forward backtest before the final fit. Wrapped so a backtest failure
    # never blocks the headline forecast that follows.
    backtest = None
    try:
        backtest = _backtest(ts, horizon, bool(use_seasonal), seasonal_periods, figdir)
    except Exception:  # noqa: BLE001
        backtest = None

    model = ExponentialSmoothing(
        ts,
        trend="add",
        seasonal="add" if use_seasonal else None,
        seasonal_periods=seasonal_periods if use_seasonal else None,
        initialization_method="estimated",
    )
    fit = model.fit()
    fc = fit.forecast(horizon)

    fig, ax = new_fig(width_in=6.0, aspect=0.5)
    ts.plot(ax=ax, label="history", color=ACCENT)
    fc.plot(ax=ax, label="forecast", style="--", color=WARN)
    label_axes(ax, x="date", y=value_col,
               title=f"Forecast of {value_col} (next {horizon} periods)")
    ax.legend()
    fc_path = save_fig(fig, figdir / "forecast.png")

    last, first_fc = ts.iloc[-1], fc.iloc[0]
    change = (fc.iloc[-1] - last) / last * 100 if last else float("nan")
    findings: list[Finding] = [
        Finding(
            id="forecast.summary",
            title="Forecast summary",
            detail=(f"Forecasting '{value_col}' over {horizon} periods "
                    f"({'seasonal' if use_seasonal else 'trend-only'} Holt-Winters, "
                    f"freq={freq})."),
            level="informational", source_section="forecast",
            evidence={"value_col": value_col, "horizon": horizon, "freq": freq,
                      "seasonal": bool(use_seasonal)},
            related_figure=fc_path,
        ),
        Finding(
            id="forecast.last_vs_end",
            title="End-of-horizon projection",
            detail=(f"Last observed value: {last:.4g}; forecast end: {fc.iloc[-1]:.4g} "
                    f"({change:+.1f}% vs. last observed)."),
            level="informational", source_section="forecast",
            evidence={"last_observed": float(last), "forecast_end": float(fc.iloc[-1]),
                      "pct_change": (round(float(change), 1)
                                     if np.isfinite(change) else None)},
            headline_metric=((f"{change:+.0f}%", f"projected change in {value_col}")
                             if np.isfinite(change) else None),
            related_figure=fc_path,
        ),
    ]
    # Warn when the optimizer did not converge -- forecasts are still finite but
    # smoothing parameters may be suboptimal (e.g. seasonal weight collapsed to 0).
    mle = getattr(fit, "mle_retvals", None)
    if mle is not None and not getattr(mle, "success", True):
        findings.append(Finding(
            id="forecast.nonconvergence",
            title="Optimiser did not converge",
            detail=("Note: Holt-Winters optimisation did not fully converge "
                    "(seasonal smoothing may be underweighted); treat forecast as "
                    "indicative only."),
            level="notable", source_section="forecast", evidence={},
        ))

    if _neg_warning:
        findings.append(Finding(
            id="forecast.negative_values",
            title="Negative values before aggregation",
            detail=_neg_warning,
            level="notable", source_section="forecast",
            evidence={"value_col": value_col, "n_negative": int(len(_neg_rows))},
        ))

    if _outlier_periods and use_seasonal:
        findings.append(Finding(
            id="forecast.seasonal_outliers",
            title="Outliers may distort seasonality",
            detail=(f"WARNING: {len(_outlier_periods)} outlier data point(s) detected in "
                    f"the training series ({', '.join(_outlier_periods)}) that may distort "
                    "the seasonal component of the Holt-Winters model. Forecast values for "
                    "the corresponding future calendar period(s) may be systematically "
                    "over- or under-estimated. Consider reviewing or capping these data "
                    "points before treating the seasonal forecast as reliable."),
            level="notable", source_section="forecast",
            evidence={"periods": list(_outlier_periods)},
        ))

    figures = [("Forecast", fc_path)]

    # Surface backtest results: headline metric is model vs. naive multi-step MAPE.
    if backtest:
        model_mape = backtest["model_multi_step"]["mean_mape"]
        naive_mape = backtest["naive_multi_step"]["mean_mape"]
        if np.isfinite(model_mape) and np.isfinite(naive_mape):
            beats = model_mape < naive_mape
            verdict = "beats" if beats else "does NOT beat"
            findings.insert(0, Finding(
                id="forecast.backtest",
                title="Backtest vs. naive floor",
                detail=(f"Backtest ({backtest['n_folds']} folds): model mean MAPE = "
                        f"{model_mape:.1f}% vs. seasonal-naive {naive_mape:.1f}% - "
                        f"the model {verdict} the naive floor."),
                # A model that fails to beat the naive benchmark is a serious
                # caveat the reader must weigh; notable when it beats, critical-ish
                # when it doesn't (kept notable to match existing trust math).
                level="notable" if beats else "critical",
                source_section="forecast",
                evidence={"model_mape": round(float(model_mape), 1),
                          "naive_mape": round(float(naive_mape), 1),
                          "beats_naive": bool(beats), "n_folds": backtest["n_folds"]},
                headline_metric=(f"{model_mape:.0f}%", "model backtest MAPE"),
                related_figure=(backtest.get("figure") or (None, None))[1],
            ))
        if backtest.get("figure"):
            figures.append(backtest["figure"])

    return {
        "value_col": value_col,
        "horizon": horizon,
        "freq": freq,
        "seasonal": bool(use_seasonal),
        # The resampled/interpolated training series, emitted so report formats
        # (notably the HTML inline SVG chart) can plot history alongside the
        # forecast. This is the same series the model was fit on -- no new math.
        "history": {str(k.date()) if hasattr(k, "date") else str(k): float(v)
                    for k, v in ts.items()},
        "forecast": {str(k.date()) if hasattr(k, "date") else str(k): float(v)
                     for k, v in fc.items()},
        "backtest": backtest or {},
        "figures": figures,
        "findings": findings,
        "insights": insights_from(findings),
    }


def _seasonal_periods(freq: str | None) -> int | None:
    if not freq:
        return None
    f = freq.upper()
    if f.startswith("M"):
        return 12
    if f.startswith("W"):
        return 52
    if f.startswith("D"):
        # Daily data has an *annual* seasonal cycle (365 days), not a weekly one (7).
        # A period of 7 would only capture a day-of-week pattern, which is meaningless
        # for most daily time series that span multiple years (e.g. temperature, energy,
        # daily sales with calendar effects). Holt-Winters handles 365 seasonal params
        # with estimated initialisation; convergence warnings may appear but the fit
        # still produces valid forecasts.
        return 365
    if f.startswith("Q"):
        return 4
    return None
