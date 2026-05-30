"""Exploratory data analysis: summary stats, distributions, correlations."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import seaborn as sns

from .findings import Finding, insights_from
from .plotting import label_axes, new_fig, save_fig, set_style
from .dtypes import CATEGORICAL_DTYPES


def _id_like_cols(df: pd.DataFrame) -> set:
    """Return names of columns that carry no analytical signal.

    Detects three kinds of uninformative columns:
    * Integer columns where every value is unique (classic auto-increment PK).
    * String/object columns where every value is unique AND the most-common value
      appears only once, i.e. the column is effectively a unique identifier
      (e.g. ``customerID``, ``order_id``).  Such columns produce misleading
      categorical breakdowns and meaningless insights.
    * Constant columns (only one distinct non-null value across all rows) of any
      dtype.  A column like ``schema_version`` that always equals ``"v3"`` carries
      zero variance and zero analytical signal; plotting it produces a trivial
      single-bar chart and its EDA insight is always tautological.
    """
    id_cols: set = set()
    n = len(df)
    # Constant columns first (any dtype) -- zero variance, zero signal.
    for c in df.columns:
        if df[c].nunique(dropna=True) <= 1:
            id_cols.add(c)
    for c in df.select_dtypes(include=[np.number]).columns:
        if pd.api.types.is_integer_dtype(df[c]) and df[c].nunique() == n:
            id_cols.add(c)
    for c in df.select_dtypes(include=CATEGORICAL_DTYPES).columns:
        if df[c].nunique() == n and df[c].value_counts().iloc[0] == 1:
            id_cols.add(c)
    return id_cols


def run(df: pd.DataFrame, figdir: Path) -> dict:
    set_style()
    figdir.mkdir(parents=True, exist_ok=True)

    # Exclude ID-like columns (unique-integer row identifiers) from all analytics
    # to avoid meaningless distributions and spurious correlation insights.
    id_cols = _id_like_cols(df)
    df_ana = df.drop(columns=list(id_cols)) if id_cols else df

    numeric = df_ana.select_dtypes(include=[np.number])
    categorical = df_ana.select_dtypes(include=CATEGORICAL_DTYPES)

    figures: list[tuple[str, str]] = []
    findings: list[Finding] = []
    corr_fig: str | None = None

    # Distributions of numeric columns
    for col in numeric.columns[:8]:
        fig, ax = new_fig(width_in=6.0, aspect=0.6)
        sns.histplot(df_ana[col].dropna(), kde=True, ax=ax)
        label_axes(ax, x=str(col), y="count", title=f"Distribution of {col}")
        figures.append(("Distribution: " + col,
                        save_fig(fig, figdir / f"dist_{_safe(col)}.png")))

    # Correlation heatmap
    if numeric.shape[1] >= 2:
        corr = numeric.corr(numeric_only=True)
        fig, ax = new_fig(width_in=6.0, aspect=0.72)
        sns.heatmap(corr, annot=True, fmt=".2f", cmap="coolwarm", center=0, ax=ax)
        label_axes(ax, x=None, y=None, title="Correlation matrix")
        corr_fig = save_fig(fig, figdir / "correlation.png")
        figures.append(("Correlation matrix", corr_fig))

        # Strongest correlation finding
        corr_abs = corr.abs().where(~np.eye(len(corr), dtype=bool))
        if corr_abs.notna().any().any():
            stacked = corr_abs.stack()
            a, b = stacked.idxmax()
            r = float(corr.loc[a, b])
            findings.append(Finding(
                id="eda.strongest_correlation",
                title="Strongest correlation",
                detail=f"Strongest correlation: '{a}' and '{b}' (r = {r:.2f}).",
                level="informational", source_section="eda",
                evidence={"a": str(a), "b": str(b), "r": round(r, 3)},
                headline_metric=(f"r = {r:.2f}", f"{a} vs {b}"),
                related_figure=corr_fig,
            ))

    # Top categorical breakdowns
    for col in categorical.columns[:4]:
        vc = df_ana[col].value_counts().head(10)
        if vc.empty:
            continue
        fig, ax = new_fig(width_in=6.0, aspect=0.6)
        sns.barplot(x=vc.values, y=vc.index.astype(str), ax=ax)
        label_axes(ax, x="count", y=None, title=f"Top categories: {col}")
        cat_fig = save_fig(fig, figdir / f"cat_{_safe(col)}.png")
        figures.append(("Categories: " + col, cat_fig))
        findings.append(Finding(
            id=f"eda.category.{_safe(col)}",
            title=f"Categories of {col}",
            detail=(f"'{col}' has {df[col].nunique()} unique values; most common is "
                    f"'{vc.index[0]}' ({vc.iloc[0]} rows)."),
            level="informational", source_section="eda",
            evidence={"column": str(col), "n_unique": int(df[col].nunique()),
                      "top_value": str(vc.index[0]), "top_count": int(vc.iloc[0])},
            related_figure=cat_fig,
        ))

    excluded = (f" ({len(id_cols)} uninformative column(s) excluded from analysis"
                f" (ID-like or constant): {', '.join(sorted(id_cols))})."
                if id_cols else ".")
    findings.insert(0, Finding(
        id="eda.shape",
        title="Dataset overview",
        detail=f"Dataset has {df.shape[0]} rows and {df.shape[1]} columns" + excluded,
        level="informational", source_section="eda",
        evidence={"n_rows": int(df.shape[0]), "n_cols": int(df.shape[1]),
                  "excluded_columns": sorted(id_cols)},
    ))

    return {
        "shape": df.shape,
        "columns": {c: str(df[c].dtype) for c in df.columns},
        "describe": df.describe(include="all").to_dict(),
        "figures": figures,
        "findings": findings,
        "insights": insights_from(findings),
    }


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in str(name))[:40]
