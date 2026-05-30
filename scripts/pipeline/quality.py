"""Data quality scorecard: completeness, duplicates, cardinality, skew, dates."""
from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import seaborn as sns

from .findings import Finding, insights_from
from .plotting import WARN, label_axes, new_fig, save_fig, set_style
from .dtypes import CATEGORICAL_DTYPES, TEXT_DTYPES, is_text_dtype


def _would_be_coerced(series: pd.Series, threshold: float = 0.9) -> bool:
    """Return True if clean.py would coerce this object-dtype column to datetime
    or numeric (i.e. >``threshold`` of its non-null values parse successfully).

    Mirrors the two coercion checks in ``clean._coerce_types`` so the quality
    scorecard can exclude columns that aren't truly categorical from the
    cardinality analysis. Without this guard, columns such as a date-formatted
    'period' or a currency-formatted 'amount' are misclassified as categorical
    in the raw DataFrame and generate a misleading "Highest-cardinality
    categorical: 'period'" insight.
    """
    if not is_text_dtype(series):
        return False
    # --- datetime check (mirrors clean._coerce_types) ---
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        parsed_dt = pd.to_datetime(series, errors="coerce",
                                   format="mixed", dayfirst=False)
    if parsed_dt.notna().mean() > threshold:
        return True
    # --- numeric check (mirrors clean._coerce_types / _try_numeric) ---
    stripped = series.astype(str).str.replace(r"[$€£¥%\s]", "", regex=True)
    eu_count = int(stripped.str.match(r"^-?\d+,\d{1,2}$").sum())
    th_count = int(stripped.str.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$").sum())
    if eu_count > th_count:
        fixed = stripped.str.replace(",", ".", regex=False)
    else:
        fixed = stripped.str.replace(",", "", regex=False)
    if pd.to_numeric(fixed, errors="coerce").notna().mean() > threshold:
        return True
    return False


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in str(name))[:40]


def run(df: pd.DataFrame, figdir: Path) -> dict:
    """Produce a single-section data-quality scorecard.

    Returns a dict with ``findings`` (list[Finding]), ``metrics`` (JSON-friendly
    dict), ``figures`` (list of (caption, path)), and a derived ``insights``.
    """
    set_style()
    figdir.mkdir(parents=True, exist_ok=True)

    n_rows, n_cols = int(df.shape[0]), int(df.shape[1])

    # --- Missingness -------------------------------------------------------- #
    miss_count = df.isna().sum()
    miss_pct = (miss_count / n_rows * 100) if n_rows else miss_count * 0.0
    missing_by_column = {c: round(float(miss_pct[c]), 2) for c in df.columns}
    overall_cells = n_rows * n_cols
    missing_pct_overall = (
        round(float(miss_count.sum()) / overall_cells * 100, 2) if overall_cells else 0.0
    )

    # --- Duplicates --------------------------------------------------------- #
    duplicate_rows = int(df.duplicated().sum())

    # --- Cardinality of categorical columns --------------------------------- #
    # Exclude columns that clean.py would coerce to datetime or numeric -- they
    # are not truly categorical, and naming them in the "highest-cardinality
    # categorical" insight produces misleading output (e.g. a date-formatted
    # 'period' column with 52 unique strings would otherwise claim the top spot
    # over genuinely categorical columns like 'region').
    cat_cols = [
        c for c in df.select_dtypes(include=CATEGORICAL_DTYPES).columns
        if not _would_be_coerced(df[c])
    ]
    cardinality = {c: int(df[c].nunique(dropna=True)) for c in cat_cols}

    # --- Skewness of numeric columns ---------------------------------------- #
    # Include already-numeric columns AND object columns that clean.py would
    # coerce to numeric (e.g. "$1,213" / "61.9%" / European-decimal "1,33").
    # Running only select_dtypes(include=[np.number]) on the *raw* DataFrame
    # silently misses these columns, hiding strongly-skewed distributions like
    # those driven by currency or percentage columns with outliers.
    num_cols = list(df.select_dtypes(include=[np.number]).columns)
    skewness = {}
    for c in num_cols:
        s = df[c].dropna()
        skewness[c] = round(float(s.skew()), 3) if len(s) > 2 else 0.0
    # Extend with object columns that would be coerced to numeric by clean.py.
    # We reuse the same stripping/comma-disambiguation logic used in
    # quality._would_be_coerced so the two code paths stay in sync.
    for c in df.select_dtypes(include=TEXT_DTYPES).columns:
        if c in skewness:
            continue  # already handled
        stripped = df[c].astype(str).str.replace(r"[$€£¥%\s]", "", regex=True)
        eu_count = int(stripped.str.match(r"^-?\d+,\d{1,2}$").sum())
        th_count = int(stripped.str.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$").sum())
        fixed = (stripped.str.replace(",", ".", regex=False) if eu_count > th_count
                 else stripped.str.replace(",", "", regex=False))
        coerced = pd.to_numeric(fixed, errors="coerce")
        if coerced.notna().mean() > 0.9:
            s = coerced.dropna()
            skewness[c] = round(float(s.skew()), 3) if len(s) > 2 else 0.0

    # --- Date-range coverage for datetime columns --------------------------- #
    date_cols = df.select_dtypes(include=["datetime", "datetimetz"]).columns
    date_coverage = {}
    for c in date_cols:
        s = df[c].dropna()
        if s.empty:
            continue
        start, end = s.min(), s.max()
        date_coverage[c] = {
            "start": str(start),
            "end": str(end),
            "span_days": int((end - start).days),
        }

    metrics: dict = {
        "n_rows": n_rows,
        "n_cols": n_cols,
        "duplicate_rows": duplicate_rows,
        "missing_pct_overall": missing_pct_overall,
        "missing_by_column": missing_by_column,
        "cardinality": cardinality,
        "skewness": skewness,
        "date_coverage": date_coverage,
    }

    figures: list[tuple[str, str]] = []
    missingness_fig: str | None = None

    # Bar chart of the worst missingness offenders (only if any are missing).
    worst = miss_pct[miss_pct > 0].sort_values(ascending=False).head(15)
    if not worst.empty:
        fig, ax = new_fig(width_in=6.0, aspect=0.66)
        sns.barplot(x=worst.values, y=worst.index.astype(str), ax=ax, color=WARN)
        label_axes(ax, x="% missing", y=None,
                   title="Missingness by column (worst offenders)")
        missingness_fig = save_fig(fig, figdir / "quality_missingness.png")
        figures.append(("Missingness by column", missingness_fig))

    # --- Findings ----------------------------------------------------------- #
    findings: list[Finding] = [
        Finding(
            id="quality.shape",
            title="Dataset size",
            detail=(f"Dataset has {n_rows} rows x {n_cols} columns; "
                    f"{missing_pct_overall:.1f}% of all cells are missing."),
            level="informational",
            source_section="quality",
            evidence={"n_rows": n_rows, "n_cols": n_cols,
                      "missing_pct_overall": missing_pct_overall},
            headline_metric=(f"{n_rows:,}", "rows analysed"),
            related_figure=missingness_fig,
        )
    ]
    if worst.empty:
        findings.append(Finding(
            id="quality.no_missing", title="No missing values",
            detail="No missing values detected in any column.",
            level="informational", source_section="quality",
            evidence={"missing_pct_overall": 0.0},
        ))
    else:
        top_col = str(worst.index[0])
        top_pct = float(worst.iloc[0])
        n_missing_cols = int((miss_pct > 0).sum())
        # Severity at the source: heavy missingness in a single column is a real
        # data-quality concern the reader must see, not buried as informational.
        level = "notable" if top_pct >= 20.0 else "informational"
        findings.append(Finding(
            id="quality.most_incomplete_column",
            title="Most-incomplete column",
            detail=(f"Most-incomplete column: '{top_col}' ({top_pct:.1f}% missing); "
                    f"{n_missing_cols} column(s) have missing data."),
            level=level,
            source_section="quality",
            evidence={"column": top_col, "missing_pct": round(top_pct, 1),
                      "n_columns_with_missing": n_missing_cols},
            headline_metric=(f"{top_pct:.0f}%", f"of {top_col} is missing"),
            related_figure=missingness_fig,
        ))
    findings.append(Finding(
        id="quality.duplicates",
        title="Duplicate rows",
        detail=(f"{duplicate_rows} duplicate row(s) detected"
                + (" (none)." if duplicate_rows == 0 else ".")),
        level="notable" if (n_rows and duplicate_rows / n_rows >= 0.05) else "informational",
        source_section="quality",
        evidence={"duplicate_rows": duplicate_rows, "n_rows": n_rows},
        headline_metric=((f"{duplicate_rows}", "duplicate rows")
                         if duplicate_rows else None),
    ))
    if cardinality:
        hi_card = max(cardinality, key=cardinality.get)
        findings.append(Finding(
            id="quality.high_cardinality",
            title="Highest-cardinality categorical",
            detail=(f"Highest-cardinality categorical: '{hi_card}' "
                    f"({cardinality[hi_card]} distinct values)."),
            level="informational", source_section="quality",
            evidence={"column": hi_card, "n_distinct": cardinality[hi_card]},
        ))
    # Flag strongly skewed numeric columns (|skew| > 1 is a common rule of thumb).
    skewed = {c: v for c, v in skewness.items() if abs(v) > 1}
    if skewed:
        worst_skew = max(skewed, key=lambda c: abs(skewed[c]))
        findings.append(Finding(
            id="quality.skew",
            title="Strongly skewed columns",
            detail=(f"{len(skewed)} numeric column(s) are strongly skewed; "
                    f"most extreme is '{worst_skew}' (skew = {skewed[worst_skew]:+.2f})."),
            level="notable", source_section="quality",
            evidence={"column": worst_skew, "skew": skewed[worst_skew],
                      "n_skewed": len(skewed)},
        ))
    if date_coverage:
        c = next(iter(date_coverage))
        cov = date_coverage[c]
        findings.append(Finding(
            id="quality.date_coverage",
            title="Datetime coverage",
            detail=(f"Datetime column '{c}' spans {cov['span_days']} days "
                    f"({cov['start']} to {cov['end']})."),
            level="informational", source_section="quality",
            evidence={"column": c, **cov},
        ))

    return {
        "metrics": metrics,
        "figures": figures,
        "findings": findings,
        "insights": insights_from(findings),
    }
