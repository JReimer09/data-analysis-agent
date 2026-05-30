"""Dtype-aware association between two columns.

The EDA stage only computes a *numeric-only* Pearson correlation matrix and
reports the single strongest pair. That is the wrong tool for a targeted
question like "what's the relationship between customer location and monthly
spend", because ``location`` is categorical and ``spend`` is numeric -- Pearson
is undefined there.

This module picks the right measure from the dtype pair and returns a small,
structured result plus one figure. It deliberately reuses the plotting house
style and adds no new third-party dependency (effect sizes are computed from
numpy/pandas directly rather than pulling in scipy):

  numeric  x numeric     -> Pearson r and Spearman rho
  categorical x numeric  -> one-way ANOVA F, eta-squared effect size, group means
  categorical x categorical -> Cramer's V (bias-corrected) from a chi-square stat

It is intentionally standalone (it does not touch ``analyze.py`` or the report
builders) so it can back a focused-question CLI without disturbing the full
report pipeline.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import seaborn as sns

from .plotting import label_axes, new_fig, save_fig, set_style


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in str(name))[:40]


def _is_numeric(s: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(s)


def _kind(s: pd.Series) -> str:
    return "numeric" if _is_numeric(s) else "categorical"


def _strength(value: float, thresholds: tuple[float, float, float]) -> str:
    """Map an effect-size magnitude to a plain-English label using the three
    supplied breakpoints (weak/moderate/strong cutoffs)."""
    a, b, c = thresholds
    v = abs(value)
    if v < a:
        return "negligible"
    if v < b:
        return "weak"
    if v < c:
        return "moderate"
    return "strong"


# --- the three measures ---------------------------------------------------

def _numeric_numeric(x: pd.Series, y: pd.Series) -> dict:
    pair = pd.concat([x, y], axis=1).dropna()
    pair.columns = ["x", "y"]
    n = len(pair)
    if n < 3 or pair["x"].nunique() < 2 or pair["y"].nunique() < 2:
        return {"measure": "pearson", "value": None, "n": n,
                "note": "too few distinct points for a correlation"}
    pearson = float(pair["x"].corr(pair["y"], method="pearson"))
    # Spearman = Pearson on ranks. Computed this way (rather than method=
    # "spearman") to avoid pandas' scipy dependency, which the pipeline does
    # not otherwise require.
    spearman = float(pair["x"].rank().corr(pair["y"].rank(), method="pearson"))
    return {
        "measure": "pearson",
        "value": round(pearson, 4),
        "spearman": round(spearman, 4),
        "n": int(n),
        "strength": _strength(pearson, (0.1, 0.3, 0.5)),
        "direction": "positive" if pearson >= 0 else "negative",
    }


def _eta_squared(groups: list[np.ndarray], grand_mean: float) -> float:
    """eta^2 = SS_between / SS_total for a one-way layout."""
    ss_between = sum(len(g) * (g.mean() - grand_mean) ** 2 for g in groups)
    ss_total = sum(float(((g - grand_mean) ** 2).sum()) for g in groups)
    return float(ss_between / ss_total) if ss_total > 0 else 0.0


def _anova_f(groups: list[np.ndarray], grand_mean: float) -> float:
    """One-way ANOVA F statistic, computed directly (no scipy)."""
    k = len(groups)
    n = sum(len(g) for g in groups)
    if k < 2 or n - k < 1:
        return float("nan")
    ss_between = sum(len(g) * (g.mean() - grand_mean) ** 2 for g in groups)
    ss_within = sum(float(((g - g.mean()) ** 2).sum()) for g in groups)
    df_b, df_w = k - 1, n - k
    ms_between = ss_between / df_b
    ms_within = ss_within / df_w if df_w else float("nan")
    return float(ms_between / ms_within) if ms_within else float("nan")


def _categorical_numeric(cat: pd.Series, num: pd.Series,
                         cat_name: str, num_name: str) -> dict:
    pair = pd.DataFrame({"cat": cat.astype("object"), "num": num}).dropna()
    # Cap the number of categories so a high-cardinality column (an ID that
    # slipped through) doesn't produce a meaningless 1000-group ANOVA.
    top = pair["cat"].value_counts().head(20).index
    pair = pair[pair["cat"].isin(top)]
    groups = [g["num"].to_numpy(dtype=float)
              for _, g in pair.groupby("cat") if len(g) >= 2]
    if len(groups) < 2:
        return {"measure": "eta_squared", "value": None, "n": int(len(pair)),
                "note": "need >=2 groups with >=2 observations each"}
    grand_mean = float(pair["num"].mean())
    eta2 = _eta_squared(groups, grand_mean)
    f_stat = _anova_f(groups, grand_mean)
    means = (pair.groupby("cat")["num"].mean().sort_values(ascending=False)
             .round(4))
    return {
        "measure": "eta_squared",
        "value": round(eta2, 4),
        "anova_f": (round(f_stat, 4) if np.isfinite(f_stat) else None),
        "n": int(len(pair)),
        "n_groups": int(len(groups)),
        "strength": _strength(eta2, (0.01, 0.06, 0.14)),  # Cohen's conventions
        "group_means": {str(k): float(v) for k, v in means.items()},
        "highest": [str(means.index[0]), float(means.iloc[0])],
        "lowest": [str(means.index[-1]), float(means.iloc[-1])],
        "explained_pct": round(eta2 * 100, 1),
    }


def _cramers_v(a: pd.Series, b: pd.Series) -> dict:
    pair = pd.DataFrame({"a": a.astype("object"), "b": b.astype("object")}).dropna()
    table = pd.crosstab(pair["a"], pair["b"])
    if table.size == 0 or table.shape[0] < 2 or table.shape[1] < 2:
        return {"measure": "cramers_v", "value": None, "n": int(len(pair)),
                "note": "need a 2x2 or larger contingency table"}
    obs = table.to_numpy(dtype=float)
    n = obs.sum()
    expected = np.outer(obs.sum(axis=1), obs.sum(axis=0)) / n
    chi2 = float(np.nansum((obs - expected) ** 2 / np.where(expected == 0, np.nan, expected)))
    r, k = obs.shape
    # Bias-corrected Cramer's V (Bergsma 2013).
    phi2 = chi2 / n
    phi2corr = max(0.0, phi2 - (k - 1) * (r - 1) / (n - 1))
    rcorr = r - (r - 1) ** 2 / (n - 1)
    kcorr = k - (k - 1) ** 2 / (n - 1)
    denom = min(kcorr - 1, rcorr - 1)
    v = float(np.sqrt(phi2corr / denom)) if denom > 0 else 0.0
    return {
        "measure": "cramers_v",
        "value": round(v, 4),
        "chi2": round(chi2, 4),
        "n": int(n),
        "strength": _strength(v, (0.1, 0.3, 0.5)),
    }


# --- public entry point ----------------------------------------------------

def associate(df: pd.DataFrame, col_a: str, col_b: str,
              figdir: Path | None = None) -> dict:
    """Measure the association between two columns, choosing the statistic that
    matches their dtypes, and (optionally) save one explanatory figure.

    Returns a JSON-friendly dict: ``{a, b, a_kind, b_kind, measure, value,
    strength, summary, figure, ...}``.
    """
    for c in (col_a, col_b):
        if c not in df.columns:
            raise ValueError(f"Column '{c}' not in dataset (have: "
                             f"{', '.join(map(str, df.columns))}).")
    a, b = df[col_a], df[col_b]
    a_kind, b_kind = _kind(a), _kind(b)

    if a_kind == "numeric" and b_kind == "numeric":
        result = _numeric_numeric(a, b)
        kind_pair = "numeric_numeric"
    elif a_kind == "categorical" and b_kind == "categorical":
        result = _cramers_v(a, b)
        kind_pair = "categorical_categorical"
    else:
        # exactly one categorical, one numeric -> ANOVA / eta^2
        if a_kind == "categorical":
            cat_name, num_name = col_a, col_b
            result = _categorical_numeric(a, b, col_a, col_b)
        else:
            cat_name, num_name = col_b, col_a
            result = _categorical_numeric(b, a, col_b, col_a)
        kind_pair = "categorical_numeric"

    figure = None
    if figdir is not None and result.get("value") is not None:
        figure = _plot(df, col_a, col_b, kind_pair, figdir)

    out = {
        "a": col_a, "b": col_b,
        "a_kind": a_kind, "b_kind": b_kind,
        "kind_pair": kind_pair,
        "figure": figure,
        **result,
    }
    out["summary"] = _summarize(out)
    return out


def _summarize(out: dict) -> str:
    a, b = out["a"], out["b"]
    if out.get("value") is None:
        return f"Could not measure the association between '{a}' and '{b}': {out.get('note', 'insufficient data')}."
    strength = out.get("strength", "")
    if out["kind_pair"] == "numeric_numeric":
        return (f"'{a}' and '{b}' show a {strength} {out['direction']} linear "
                f"relationship (Pearson r = {out['value']:.2f}, Spearman "
                f"rho = {out['spearman']:.2f}, n = {out['n']}).")
    if out["kind_pair"] == "categorical_numeric":
        hi, lo = out["highest"], out["lowest"]
        return (f"'{a}'/'{b}' association is {strength}: the category explains "
                f"{out['explained_pct']:.1f}% of the variance in the numeric "
                f"value (eta^2 = {out['value']:.3f}, ANOVA F = {out['anova_f']}). "
                f"Highest mean: '{hi[0]}' ({hi[1]:.4g}); lowest: '{lo[0]}' "
                f"({lo[1]:.4g}).")
    return (f"'{a}' and '{b}' show a {strength} association "
            f"(Cramer's V = {out['value']:.2f}, n = {out['n']}).")


def _plot(df: pd.DataFrame, col_a: str, col_b: str, kind_pair: str,
          figdir: Path) -> str:
    set_style()
    figdir.mkdir(parents=True, exist_ok=True)
    fig, ax = new_fig(width_in=6.0, aspect=0.6)
    if kind_pair == "numeric_numeric":
        sns.scatterplot(x=df[col_a], y=df[col_b], ax=ax, alpha=0.6)
        label_axes(ax, x=str(col_a), y=str(col_b),
                   title=f"{col_a} vs {col_b}")
    elif kind_pair == "categorical_numeric":
        cat, num = (col_a, col_b) if not _is_numeric(df[col_a]) else (col_b, col_a)
        order = (df.groupby(cat)[num].mean().sort_values(ascending=False)
                 .head(20).index)
        sns.boxplot(x=df[cat], y=df[num], order=order, ax=ax)
        ax.tick_params(axis="x", rotation=45)
        label_axes(ax, x=str(cat), y=str(num), title=f"{num} by {cat}")
    else:  # categorical_categorical
        table = pd.crosstab(df[col_a], df[col_b])
        sns.heatmap(table, annot=True, fmt="d", cmap="Blues", ax=ax)
        label_axes(ax, x=str(col_b), y=str(col_a),
                   title=f"{col_a} vs {col_b} (counts)")
    return save_fig(fig, figdir / f"assoc_{_safe(col_a)}_{_safe(col_b)}.png")
