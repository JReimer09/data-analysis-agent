"""Cross-stage synthesis: score data trustworthiness, rank findings, and write a
plain-English executive summary with recommended actions.

This layer runs after every analytical stage and before any report is built. It
does NOT recompute analytics and it does NOT re-judge severity: every stage now
emits structured :class:`~pipeline.findings.Finding` objects that arrive
*pre-tagged*. Synthesis ranks them, scores trust from the quality metrics plus
the presence of specific critical findings, and composes a narrative that makes
connections between findings (e.g. strong accuracy *despite* a leakage warning).
"""
from __future__ import annotations

from .findings import LEVEL_RANK, Finding

# Major sections, in the order a reader should hear about them.
_SECTION_LABELS = {
    "quality": "Data quality",
    "eda": "Exploratory analysis",
    "tabular": "Predictive model",
    "drivers": "Key drivers",
    "forecast": "Forecast",
}


def _collect_findings(sections: dict) -> list[Finding]:
    """Every finding across all sections, in section order, emission order kept."""
    out: list[Finding] = []
    keys = list(_SECTION_LABELS) + [k for k in sections if k not in _SECTION_LABELS]
    for key in keys:
        sec = sections.get(key)
        if not sec:
            continue
        out.extend(sec.get("findings", []))
    return out


def _has_finding(findings: list[Finding], *ids: str) -> bool:
    return any(f.id in ids for f in findings)


def _find(findings: list[Finding], finding_id: str) -> Finding | None:
    for f in findings:
        if f.id == finding_id:
            return f
    return None


def trust_score(sections: dict, findings: list[Finding] | None = None) -> dict:
    """Compute a 0-10 data-trustworthiness score from the quality scorecard.

    Formula (start at 10.0, subtract independent penalties, clamp to [0, 10]):

      * missingness  - penalty = min(3.0, missing_pct_overall * 0.15)
      * duplicates   - penalty = min(2.0, duplicate_rate_pct * 0.20)
      * skew/outliers- penalty = min(2.0, 2.0 * fraction_of_numeric_cols_|skew|>1)
      * class balance- penalty = 1.5 if a degenerate-classifier finding exists.
      * leakage      - penalty = 1.5 if any leakage finding (Pearson or MNAR) exists.

    The class-balance and leakage penalties are now driven by the *presence of the
    corresponding critical finding* rather than substring matches on prose.

    Returns {"score": float, "label": str, "breakdown": {penalty_name: value}}.
    Qualitative label: >=8.5 Excellent, >=7 Good, >=5 Moderate, else Poor.
    """
    if findings is None:
        findings = _collect_findings(sections)

    q = sections.get("quality") or {}
    m = q.get("metrics", {})
    n_rows = m.get("n_rows") or 0

    missing_pct = float(m.get("missing_pct_overall") or 0.0)
    p_missing = min(3.0, missing_pct * 0.15)

    dup_rows = int(m.get("duplicate_rows") or 0)
    dup_pct = (dup_rows / n_rows * 100) if n_rows else 0.0
    p_dup = min(2.0, dup_pct * 0.20)

    skew = m.get("skewness") or {}
    frac_skewed = (sum(1 for v in skew.values() if abs(v) > 1) / len(skew)) if skew else 0.0
    p_skew = min(2.0, 2.0 * frac_skewed)

    p_balance = 1.5 if _has_finding(findings, "tabular.degenerate_classifier") else 0.0
    p_leak = 1.5 if _has_finding(
        findings, "tabular.pearson_leakage", "tabular.mnar_leakage"
    ) else 0.0

    breakdown = {
        "missingness": round(p_missing, 2),
        "duplicates": round(p_dup, 2),
        "skew_outliers": round(p_skew, 2),
        "class_balance": round(p_balance, 2),
        "leakage": round(p_leak, 2),
    }
    score = max(0.0, min(10.0, 10.0 - sum(breakdown.values())))

    if score >= 8.5:
        label = "Excellent"
    elif score >= 7.0:
        label = "Good"
    elif score >= 5.0:
        label = "Moderate"
    else:
        label = "Poor"

    return {"score": round(score, 1), "label": label, "breakdown": breakdown}


def _rank_findings(findings: list[Finding], limit: int = 5) -> list[Finding]:
    """Most severe first; section/emission order is the stable tie-breaker."""
    return sorted(findings, key=lambda f: LEVEL_RANK[f.level])[:limit]


# ---------------------------------------------------------------------------- #
# Recommended actions: dispatch on finding.id, interpolate from evidence.
# ---------------------------------------------------------------------------- #

_PENALTY_PHRASES = {
    "missingness": "high missingness in the data",
    "duplicates": "duplicate rows",
    "skew_outliers": "strong skew in several numeric columns",
    "class_balance": "class imbalance in the model",
    "leakage": "data leakage among the model features",
}

# id -> template. Templates may reference any key in the finding's evidence dict.
_ACTION_RULES: dict[str, str] = {
    "tabular.pearson_leakage":
        "Review the flagged leaky feature(s) ({features}) and confirm they would be "
        "available at prediction time before trusting the model.",
    "tabular.mnar_leakage":
        "Investigate the missing-not-at-random feature(s) ({features}); their "
        "missingness pattern leaks the target and was excluded from the model.",
    "tabular.degenerate_classifier":
        "Address class imbalance (class weighting or resampling) so the model stops "
        "defaulting to the majority class and ignoring {undetected_classes}.",
    "tabular.perfect_metrics":
        "Treat the perfect held-out metrics with suspicion and audit the feature set "
        "for target-derived columns before relying on this model.",
    "forecast.backtest":
        "Reconsider the forecasting approach: the model did not beat a naive seasonal "
        "benchmark ({model_mape}% vs {naive_mape}% MAPE).",
    "quality.most_incomplete_column":
        "Investigate {column} ({missing_pct}% missing); imputation may be masking a "
        "collection problem.",
    "forecast.seasonal_outliers":
        "Review or cap the {n_periods} outlier period(s) distorting the seasonal "
        "component before treating the seasonal forecast as reliable.",
    "forecast.negative_values":
        "Decide how to handle the {n_negative} negative entr(ies) in {value_col} (cap, "
        "remove, or recode) before relying on the aggregated series.",
    "forecast.nonconvergence":
        "Treat the forecast as indicative only; the smoothing optimiser did not fully "
        "converge.",
    "quality.skew":
        "Consider transforming the strongly-skewed column(s) (e.g. log scale) for more "
        "stable downstream analysis.",
}


def _format_action(finding: Finding) -> str | None:
    template = _ACTION_RULES.get(finding.id)
    if template is None:
        return None
    ev = dict(finding.evidence)
    # Convenience derived keys some templates use.
    if "features" in ev and isinstance(ev["features"], list):
        ev["features"] = ", ".join(str(x) for x in ev["features"])
    if "undetected_classes" in ev and isinstance(ev["undetected_classes"], list):
        ev["undetected_classes"] = ", ".join(str(x) for x in ev["undetected_classes"])
    if "periods" in ev:
        ev.setdefault("n_periods", len(ev.get("periods") or []))
    # For the backtest finding, only generate a corrective action when the model
    # failed to beat the naive benchmark.  When beats_naive is True the result is
    # positive and no remediation is needed; emitting "did not beat" in that case
    # would be factually wrong.
    if finding.id == "forecast.backtest" and ev.get("beats_naive", False):
        return None
    try:
        return template.format(**ev)
    except (KeyError, IndexError):
        return template


def _recommended_actions(findings: list[Finding], limit: int = 4) -> list[str]:
    """Concrete next steps from critical/notable findings, most severe first."""
    actions: list[str] = []
    for f in sorted(findings, key=lambda f: LEVEL_RANK[f.level]):
        if f.level == "informational":
            continue
        action = _format_action(f)
        if action and action not in actions:
            actions.append(action)
        if len(actions) >= limit:
            break
    return actions


# ---------------------------------------------------------------------------- #
# Executive summary: compose a connected narrative, not a concatenation.
# ---------------------------------------------------------------------------- #

def _executive_summary(sections: dict, trust: dict, findings: list[Finding],
                       dataset_name: str) -> str:
    """A 4-6 sentence plain-English narrative that connects findings.

    Opens with the trust verdict (and the dominant penalty if any single penalty
    is >= 1.5), then weaves in model performance vs. any leakage/degeneracy
    tension, the forecast direction vs. its reliability, and closes with the most
    important recommended action. Sections with no findings are silently omitted.
    """
    sentences: list[str] = []

    # 1) Trust verdict + dominant penalty.
    breakdown = trust.get("breakdown", {})
    dominant = max(breakdown, key=breakdown.get) if breakdown else None
    verdict = (f"Overall the data for {dataset_name} looks "
               f"{trust['label'].lower()} (trustworthiness {trust['score']}/10)")
    if dominant and breakdown.get(dominant, 0) >= 1.5:
        verdict += f", though {_PENALTY_PHRASES.get(dominant, dominant)} is the main concern"
    sentences.append(verdict + ".")

    # 2) Quality shape.
    q = sections.get("quality", {}).get("metrics", {})
    if q:
        miss = q.get("missing_pct_overall", 0.0)
        dup = q.get("duplicate_rows", 0)
        dup_clause = f" and {dup} duplicate row(s)" if dup else ""
        sentences.append(
            f"It holds {q.get('n_rows')} rows across {q.get('n_cols')} columns, "
            f"with {miss:.0f}% of values missing{dup_clause}."
        )

    # 3) Model performance, with leakage/degeneracy tension called out.
    perf = _find(findings, "tabular.model_performance")
    if perf:
        ev = perf.evidence
        leak = _has_finding(findings, "tabular.pearson_leakage", "tabular.mnar_leakage")
        degen = _has_finding(findings, "tabular.degenerate_classifier")
        perfect = _has_finding(findings, "tabular.perfect_metrics")
        if ev.get("task") == "classification":
            base = (f"A model predicting '{ev.get('target')}' reached "
                    f"{ev.get('accuracy', 0):.0%} accuracy on unseen data")
        else:
            base = (f"A model for '{ev.get('target')}' explained "
                    f"{max(ev.get('r2', 0), 0):.0%} of the variation on unseen data")
        if perfect or leak:
            sentences.append(
                base + ", but that headline is undercut by a data-leakage warning, "
                "so the true predictive power is likely lower once the leaky signal "
                "is removed.")
        elif degen:
            sentences.append(
                base + ", but it never predicts the minority class, so that accuracy "
                "mostly reflects the majority-class baseline.")
        else:
            sentences.append(base + ".")

    # 4) Forecast direction vs. reliability.
    fc_last = _find(findings, "forecast.last_vs_end")
    if fc_last:
        pct = fc_last.evidence.get("pct_change")
        bt = _find(findings, "forecast.backtest")
        direction = ("rise" if (pct or 0) > 0 else "fall") if pct is not None else "move"
        clause = (f"The forecast points to a {direction} in "
                  f"{sections.get('forecast', {}).get('value_col', 'the series')}")
        if pct is not None:
            clause += f" of about {abs(pct):.0f}% by the end of the horizon"
        if bt and not bt.evidence.get("beats_naive", True):
            clause += (", but because the model does not beat a naive benchmark in "
                       "backtesting, trust the direction more than the exact magnitude")
        sentences.append(clause + ".")

    # 5) Close with the single most important action.
    actions = _recommended_actions(findings, limit=1)
    if actions:
        sentences.append("The most important next step: " + actions[0][0].lower()
                         + actions[0][1:])

    # Keep to 4-6 sentences.
    return " ".join(sentences[:6])


def run(sections: dict, dataset_name: str) -> dict:
    """Build the synthesis layer consumed by every report format.

    Returns {trust, executive_summary, ranked_findings, all_findings,
    recommended_actions, ...}. ``ranked_insights`` is kept as an alias of
    ``ranked_findings`` (dicts carry a ``text`` key) for not-yet-migrated code.
    """
    findings = _collect_findings(sections)
    trust = trust_score(sections, findings)
    summary = _executive_summary(sections, trust, findings, dataset_name)
    ranked = _rank_findings(findings)
    actions = _recommended_actions(findings)

    ranked_dicts = [f.to_dict() for f in ranked]

    insights = [
        f"Data trustworthiness: {trust['score']}/10 ({trust['label']}).",
        f"Top finding: {ranked[0].detail}" if ranked else "No findings emitted.",
    ]

    return {
        "trust": trust,
        "executive_summary": summary,
        "ranked_findings": ranked_dicts,
        "ranked_insights": ranked_dicts,  # alias for legacy consumers
        "all_findings": [f.to_dict() for f in findings],
        "recommended_actions": actions,
        "insights": insights,
        "metrics": {"trust_score": trust["score"], "trust_label": trust["label"]},
        "figures": [],
    }
