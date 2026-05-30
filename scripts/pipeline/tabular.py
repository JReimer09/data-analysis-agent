"""Tabular predictive modeling: auto classification or regression."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .dtypes import CATEGORICAL_DTYPES
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import (
    RandomForestClassifier,
    RandomForestRegressor,
)
from sklearn.impute import SimpleImputer
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    f1_score,
    mean_absolute_error,
    r2_score,
    root_mean_squared_error,
)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from .findings import Finding, insights_from
from .plotting import ACCENT, label_axes, new_fig, save_fig, set_style


def _infer_task(y: pd.Series, override: str = "auto") -> str:
    if override in {"classification", "regression"}:
        return override
    if not pd.api.types.is_numeric_dtype(y):
        return "classification"
    # Numeric: treat as classification only when there are very few distinct
    # values (e.g. an encoded label), otherwise regression. A fixed small cap
    # avoids misreading a continuous column with many distinct values.
    if y.nunique() <= 15:
        return "classification"
    return "regression"


def run(df: pd.DataFrame, target: str, figdir: Path, task: str = "auto",
        raw_df: pd.DataFrame | None = None) -> dict:
    if target not in df.columns:
        raise ValueError(f"Target column '{target}' not in dataset.")
    set_style()
    figdir.mkdir(parents=True, exist_ok=True)

    data = df.dropna(subset=[target]).copy()
    y = data[target]
    X = data.drop(columns=[target])

    task = _infer_task(y, task)

    # Drop ID-like columns: integer columns where every value is unique have no
    # predictive signal and risk acting as a row-identifier memorised by the model.
    id_cols = [
        c for c in X.select_dtypes(include=[np.number]).columns
        if X[c].nunique() == len(X) and pd.api.types.is_integer_dtype(X[c])
    ]
    if id_cols:
        X = X.drop(columns=id_cols)

    num_cols = X.select_dtypes(include=[np.number]).columns.tolist()
    # Only one-hot true text/categorical columns; drop high-cardinality ones.
    cat_cols = X.select_dtypes(include=CATEGORICAL_DTYPES).columns.tolist()
    cat_cols = [c for c in cat_cols if X[c].nunique() <= 50]
    X = X[num_cols + cat_cols]

    # Detect features that are suspiciously correlated with the target -- a strong
    # signal of data leakage (e.g. a post-outcome column included in the feature set).
    # We check numeric features before transformation so the warning names are
    # readable. Columns whose |r| > 0.95 with the target are DROPPED from the
    # feature set: keeping them would make the model memorise the leaky signal
    # and produce misleading 100% metrics. The warning is surfaced after the
    # headline metric insight so the model result always appears first.
    # IMPORTANT: this must happen BEFORE the train/test split and ColumnTransformer
    # are built, so that leaky columns are excluded from all stages of the pipeline.
    leaky: list[str] = []
    leaky_cols_to_drop: list[str] = []
    y_num = y if pd.api.types.is_numeric_dtype(y) else pd.to_numeric(y, errors="coerce")
    for col in num_cols:
        try:
            r = X[col].corr(y_num)
            if abs(r) > 0.95:
                leaky.append(f"{col} (r={r:.3f})")
                leaky_cols_to_drop.append(col)
        except Exception:  # noqa: BLE001
            pass

    # Additionally, check for MNAR (Missing Not At Random) leakage: columns whose
    # *missingness pattern* in the pre-clean data is strongly correlated with the
    # target. The global median imputation in clean.py will have filled all missing
    # cells with the same value, so a column missing for 100% of class A gets a
    # constant fill that acts as a near-perfect class indicator. Pearson r (above)
    # won't catch this because the continuous feature values have low linear
    # correlation with a binary target even when the step-function is perfect.
    # We detect it via the missingness-indicator correlation using the original
    # (pre-imputation) DataFrame passed as raw_df.
    mnar_leaky: list[str] = []
    mnar_cols_to_drop: list[str] = []
    if raw_df is not None and target in raw_df.columns:
        y_raw = raw_df[target]
        # pd.factorize returns a bare numpy array; wrap it in a Series so that
        # pd.Series.corr() can align on the shared index (numpy arrays are rejected
        # by .corr() and the TypeError would be silently swallowed by the except below).
        if pd.api.types.is_numeric_dtype(y_raw):
            y_raw_num = y_raw.reset_index(drop=True)
        else:
            y_raw_num = pd.Series(pd.factorize(y_raw)[0], index=y_raw.index)
        for col in list(num_cols) + list(cat_cols):
            if col not in raw_df.columns:
                continue
            try:
                miss_ind = raw_df[col].isna().astype(float)
                if miss_ind.sum() == 0:
                    continue  # no missing -> no MNAR
                r_miss = miss_ind.corr(y_raw_num)
                if abs(r_miss) > 0.5:
                    mnar_leaky.append(f"{col} (|r_miss|={abs(r_miss):.3f})")
                    mnar_cols_to_drop.append(col)
            except Exception:  # noqa: BLE001
                pass

    if mnar_cols_to_drop:
        X = X.drop(columns=[c for c in mnar_cols_to_drop if c in X.columns])
        num_cols = [c for c in num_cols if c not in mnar_cols_to_drop]
        cat_cols = [c for c in cat_cols if c not in mnar_cols_to_drop]

    if leaky_cols_to_drop:
        X = X.drop(columns=leaky_cols_to_drop)
        num_cols = [c for c in num_cols if c not in leaky_cols_to_drop]

    pre = ColumnTransformer(
        transformers=[
            ("num", Pipeline([("imp", SimpleImputer(strategy="median")),
                              ("sc", StandardScaler())]), num_cols),
            ("cat", Pipeline([("imp", SimpleImputer(strategy="most_frequent")),
                              ("oh", OneHotEncoder(handle_unknown="ignore"))]), cat_cols),
        ],
        remainder="drop",
    )

    # Use stratified split only when every class has at least 2 members; otherwise
    # fall back to a plain random split to avoid a ValueError on rare classes.
    can_stratify = (
        task == "classification"
        and y.nunique() > 1
        and y.value_counts().min() >= 2
    )
    stratify = y if can_stratify else None
    X_tr, X_te, y_tr, y_te = train_test_split(
        X, y, test_size=0.2, random_state=42, stratify=stratify
    )

    result: dict = {"task": task, "target": target, "n_features": X.shape[1],
                    "metrics": {}, "figures": []}
    findings: list[Finding] = []

    if task == "classification":
        model = RandomForestClassifier(n_estimators=200, random_state=42, n_jobs=-1)
        pipe = Pipeline([("pre", pre), ("model", model)])
        pipe.fit(X_tr, y_tr)
        pred = pipe.predict(X_te)
        acc = accuracy_score(y_te, pred)
        f1 = f1_score(y_te, pred, average="weighted")
        result["metrics"] = {"accuracy": acc, "f1_weighted": f1}
        result["report_text"] = classification_report(y_te, pred, zero_division=0)
        findings.append(Finding(
            id="tabular.model_performance",
            title="Model performance",
            detail=(f"Random forest classifier predicts '{target}' with {acc:.1%} "
                    f"accuracy (weighted F1 = {f1:.2f}) on held-out data."),
            level="informational", source_section="tabular",
            evidence={"task": "classification", "target": target,
                      "accuracy": round(float(acc), 4), "f1_weighted": round(float(f1), 4)},
            headline_metric=(f"{acc:.0%}", f"accuracy predicting {target}"),
        ))
        # Perfect metrics on a held-out test set are almost never legitimate; the
        # stage knows this is critical, so it tags it as such at the source.
        if acc >= 1.0 or f1 >= 1.0:
            findings.append(Finding(
                id="tabular.perfect_metrics",
                title="Suspicious perfect metrics",
                detail=("WARNING: perfect held-out metrics (accuracy=100%, F1=1.00) are "
                        "highly suspicious -- this almost always indicates data leakage "
                        "or a trivially easy task. Check for target-derived features."),
                level="critical", source_section="tabular",
                evidence={"accuracy": round(float(acc), 4), "f1_weighted": round(float(f1), 4)},
            ))
        # Degenerate classifier: a class that exists in the test set is never
        # predicted -> accuracy is a majority-class mirage. Critical at source.
        predicted_classes = set(np.unique(pred))
        actual_classes = set(np.unique(y_te))
        undetected = actual_classes - predicted_classes
        if undetected:
            minority_pct = float(y_te.isin(undetected).mean() * 100)
            undetected_labels = sorted(str(c) for c in undetected)
            findings.append(Finding(
                id="tabular.degenerate_classifier",
                title="Degenerate classifier",
                detail=(f"WARNING: degenerate classifier -- class(es) {undetected_labels} "
                        f"({minority_pct:.1f}% of test rows) were never predicted. "
                        "Accuracy reflects majority-class baseline only; consider class "
                        "weighting or resampling to address class imbalance."),
                level="critical", source_section="tabular",
                evidence={"undetected_classes": undetected_labels,
                          "minority_pct": round(minority_pct, 1)},
            ))
    else:
        model = RandomForestRegressor(n_estimators=200, random_state=42, n_jobs=-1)
        pipe = Pipeline([("pre", pre), ("model", model)])
        pipe.fit(X_tr, y_tr)
        pred = pipe.predict(X_te)
        r2 = r2_score(y_te, pred)
        rmse = root_mean_squared_error(y_te, pred)
        mae = mean_absolute_error(y_te, pred)
        result["metrics"] = {"r2": r2, "rmse": rmse, "mae": mae}
        findings.append(Finding(
            id="tabular.model_performance",
            title="Model performance",
            detail=(f"Random forest regressor explains {r2:.1%} of variance in '{target}' "
                    f"(RMSE = {rmse:.4g}, MAE = {mae:.4g}) on held-out data."),
            level="informational", source_section="tabular",
            evidence={"task": "regression", "target": target,
                      "r2": round(float(r2), 4), "rmse": round(float(rmse), 6),
                      "mae": round(float(mae), 6)},
            headline_metric=(f"{max(r2, 0):.0%}", f"of variance in {target} explained"),
        ))

    # MNAR leakage warning -- critical at source (the imputed constant becomes a
    # near-perfect class indicator).
    if mnar_leaky:
        findings.append(Finding(
            id="tabular.mnar_leakage",
            title="MNAR leakage detected",
            detail=("WARNING: MNAR (Missing Not At Random) leakage detected -- the "
                    "following feature(s) have missingness patterns strongly correlated "
                    f"with the target (|r_miss vs target| > 0.5): {', '.join(mnar_leaky)}. "
                    "After global median imputation the imputed constant acts as a "
                    "near-perfect class indicator. These columns have been EXCLUDED from "
                    "the model to prevent artificially inflated metrics."),
            level="critical", source_section="tabular",
            evidence={"features": list(mnar_leaky)},
            headline_metric=(f"{len(mnar_leaky)}", "MNAR leaky feature(s) excluded from model"),
        ))

    # Pearson-r data-leakage warning -- critical at source.
    if leaky:
        findings.append(Finding(
            id="tabular.pearson_leakage",
            title="Potential data leakage",
            detail=("WARNING: potential data leakage -- the following feature(s) are "
                    "almost perfectly correlated with the target and may be post-outcome "
                    f"or target-derived columns: {', '.join(leaky)}. "
                    "Review whether they would be available at prediction time."),
            level="critical", source_section="tabular",
            evidence={"features": list(leaky)},
        ))

    # Feature importance
    importances = pipe.named_steps["model"].feature_importances_
    feat_names = pipe.named_steps["pre"].get_feature_names_out()
    fi = pd.Series(importances, index=feat_names).sort_values(ascending=False).head(15)
    fig, ax = new_fig(width_in=6.0, aspect=0.66)
    fi.iloc[::-1].plot.barh(ax=ax, color=ACCENT)
    label_axes(ax, x="importance", y=None, title=f"Top feature importances ({task})")
    fi_path = save_fig(fig, figdir / "feature_importance.png")
    result["figures"].append(("Feature importance", fi_path))

    top = fi.index[0].split("__", 1)[-1]
    findings.append(Finding(
        id="tabular.most_predictive_feature",
        title="Most predictive feature",
        detail=f"Most predictive feature: '{top}'.",
        level="informational", source_section="tabular",
        evidence={"feature": str(top), "importance": round(float(fi.iloc[0]), 6)},
        related_figure=fi_path,
    ))

    result["findings"] = findings
    result["insights"] = insights_from(findings)
    # Expose the fitted pipeline and held-out features so the optional SHAP
    # driver stage can explain this exact model. Underscore-prefixed so they are
    # treated as internal and never serialized into summary.json.
    result["_model"] = pipe
    result["_X_holdout"] = X_te
    return result
