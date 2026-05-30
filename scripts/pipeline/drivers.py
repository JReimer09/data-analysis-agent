"""SHAP-based driver analysis for a trained tabular model.

Consumes the fitted sklearn Pipeline produced by :mod:`pipeline.tabular`
(``pre`` ColumnTransformer + tree ``model``) and explains which features push
predictions, by how much, and in which direction.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.base import is_classifier

from .findings import Finding, insights_from
from .plotting import ACCENT, label_axes, new_fig, save_fig, set_style

# SHAP is an optional dependency; if it is unavailable the stage skips cleanly.
try:
    import shap

    _HAS_SHAP = True
except Exception:  # noqa: BLE001 - any import failure means "skip gracefully"
    _HAS_SHAP = False


_TREE_HINTS = ("Forest", "GradientBoosting", "DecisionTree", "ExtraTrees",
               "XGB", "LGBM", "CatBoost", "HistGradientBoosting")


def _is_tree_model(model) -> bool:
    # Tree ensembles expose feature_importances_; the class-name hints catch the
    # common gradient-boosting libraries that TreeExplainer also supports.
    if hasattr(model, "feature_importances_"):
        return True
    return any(h in type(model).__name__ for h in _TREE_HINTS)


def _mean_abs_and_2d(values: np.ndarray):
    """Collapse raw SHAP values to (mean_abs_per_feature, 2d_slice_for_beeswarm).

    Handles regression / binary (n, f) and multiclass (n, f, k) shapes. For the
    2d beeswarm slice we use the last class so binary problems show the positive
    class; mean-abs importance averages over all classes.
    """
    values = np.asarray(values)
    if values.ndim == 3:  # (n_samples, n_features, n_classes)
        mean_abs = np.abs(values).mean(axis=(0, 2))
        sv_2d = values[:, :, -1]
    else:  # (n_samples, n_features)
        mean_abs = np.abs(values).mean(axis=0)
        sv_2d = values
    return mean_abs, sv_2d


def run(model, X: pd.DataFrame, task: str, figdir: Path, top_n: int = 15) -> dict:
    """Compute SHAP driver analysis. ``model`` is the fitted full Pipeline.

    Raises on failure so the caller's try/except can log a skip message — this
    mirrors how the tabular/forecast stages surface errors in analyze.py.
    """
    if not _HAS_SHAP:
        raise RuntimeError("shap is not installed (pip install shap)")

    set_style()
    figdir.mkdir(parents=True, exist_ok=True)

    pre = model.named_steps["pre"]
    estimator = model.named_steps["model"]
    feat_names = list(pre.get_feature_names_out())

    # Explain on the transformed feature space the estimator actually sees.
    # Cap the sample size so SHAP stays fast on large held-out sets.
    X_sample = X.sample(min(len(X), 500), random_state=42) if len(X) else X
    X_trans = pre.transform(X_sample)
    if hasattr(X_trans, "toarray"):  # sparse -> dense for SHAP
        X_trans = X_trans.toarray()
    X_trans = np.asarray(X_trans, dtype=float)

    if _is_tree_model(estimator):
        explainer = shap.TreeExplainer(estimator)
        explanation = explainer(X_trans, check_additivity=False)
        kind = "TreeExplainer"
    else:
        # Generic fallback: a model-agnostic explainer with a small background.
        bg = shap.utils.sample(X_trans, min(100, len(X_trans)))
        f = estimator.predict_proba if (is_classifier(estimator)
                                        and hasattr(estimator, "predict_proba")) else estimator.predict
        explainer = shap.Explainer(f, bg)
        explanation = explainer(X_trans)
        kind = "Explainer"

    mean_abs, sv_2d = _mean_abs_and_2d(explanation.values)

    # Direction of effect: sign of correlation between a feature's value and its
    # SHAP contribution. Positive => higher feature value pushes prediction up.
    directions = []
    for j in range(len(feat_names)):
        fv = X_trans[:, j]
        sj = sv_2d[:, j] if sv_2d.shape[1] > j else np.zeros_like(fv)
        if np.std(fv) < 1e-12 or np.std(sj) < 1e-12:
            directions.append("neutral")
            continue
        r = np.corrcoef(fv, sj)[0, 1]
        directions.append("increases" if r >= 0 else "decreases")

    order = np.argsort(mean_abs)[::-1][:top_n]
    ranked = [
        {
            "feature": feat_names[i].split("__", 1)[-1],
            "mean_abs_shap": round(float(mean_abs[i]), 6),
            "direction": directions[i],
        }
        for i in order
    ]

    figures: list[tuple[str, str]] = []

    # 1) Summary bar plot of mean |SHAP| by feature.
    bar = pd.Series(
        [r["mean_abs_shap"] for r in ranked],
        index=[r["feature"] for r in ranked],
    )
    fig, ax = new_fig(width_in=6.0, aspect=0.66)
    bar.iloc[::-1].plot.barh(ax=ax, color=ACCENT)
    label_axes(ax, x="mean |SHAP value| (absolute impact on prediction)", y=None,
               title=f"Mean |SHAP| by feature ({task})")
    bar_path = save_fig(fig, figdir / "shap_summary_bar.png")
    figures.append(("SHAP feature importance", bar_path))

    # 2) Beeswarm showing directional impact (best-effort; bar plot already
    #    covers the headline ranking if the beeswarm renderer balks).
    try:
        short_names = [n.split("__", 1)[-1] for n in feat_names]
        plt.figure()
        shap.summary_plot(
            sv_2d, X_trans, feature_names=short_names,
            max_display=top_n, show=False, plot_type="dot",
        )
        path = figdir / "shap_beeswarm.png"
        plt.tight_layout()
        plt.savefig(path, dpi=120, bbox_inches="tight")
        plt.close("all")
        figures.append(("SHAP beeswarm (directional impact)", str(path)))
    except Exception:  # noqa: BLE001 - beeswarm is a nice-to-have
        plt.close("all")

    top = ranked[0]
    findings = [
        Finding(
            id="drivers.top_driver",
            title="Top driver",
            detail=(f"SHAP driver analysis ({kind}, {task}): top driver is "
                    f"'{top['feature']}' (mean |SHAP| = {top['mean_abs_shap']:.4g}, "
                    f"higher values {top['direction']} the prediction)."),
            level="informational", source_section="drivers",
            evidence={"feature": top["feature"], "mean_abs_shap": top["mean_abs_shap"],
                      "direction": top["direction"], "explainer": kind},
            related_figure=bar_path,
        ),
        Finding(
            id="drivers.top_drivers_list",
            title="Top drivers",
            detail=("Top drivers: "
                    + ", ".join(f"{r['feature']} ({r['direction']})" for r in ranked[:5])
                    + "."),
            level="informational", source_section="drivers",
            evidence={"top": [{"feature": r["feature"], "direction": r["direction"]}
                              for r in ranked[:5]]},
            related_figure=bar_path,
        ),
    ]

    return {
        "task": task,
        "explainer": kind,
        "ranked": ranked,
        "figures": figures,
        "findings": findings,
        "insights": insights_from(findings),
    }
