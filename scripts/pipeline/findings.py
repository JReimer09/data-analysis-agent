"""Structured findings emitted by analytical stages.

Every analytical stage (quality, eda, tabular, drivers, forecast) now returns a
list of :class:`Finding` objects instead of bare ``insights`` strings. A finding
carries the severity decided *at the source* (the stage that has the context to
judge it), the evidence values it rests on, a pre-formatted headline metric for
big-number slides, and the path to its most relevant figure.

Downstream consumers (synthesis, DOCX, PPTX, HTML) read findings — they no
longer keyword-match on prose. A derived ``insights: list[str]`` is still
exposed by each stage (``[f.detail for f in findings]``) so the regression
suite and any not-yet-migrated code keep working during the transition.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Level = Literal["critical", "notable", "informational"]

LEVEL_RANK = {"critical": 0, "notable": 1, "informational": 2}


@dataclass
class Finding:
    id: str
    """Stable identifier, e.g. ``"quality.most_incomplete_column"``. Downstream
    code dispatches on this — never on substrings of the prose."""

    title: str
    """Short, headline form (used as a slide/section heading)."""

    detail: str
    """Full reader-facing sentence(s). This is what ``insights`` derives from."""

    level: Level
    """Severity decided by the emitting stage."""

    source_section: str
    """Owning section key: ``"quality"``, ``"tabular"``, etc."""

    evidence: dict[str, Any] = field(default_factory=dict)
    """The metric values this finding rests on, e.g.
    ``{"column": "exit_survey_score", "missing_pct": 47.3}``. Action templates
    interpolate from here."""

    headline_metric: tuple[str, str] | None = None
    """``(formatted_value, label)`` for PPTX big-number slides, e.g.
    ``("47%", "of exit_survey_score is missing")``. ``None`` when the finding
    has no single headline number."""

    related_figure: str | None = None
    """Path to the most relevant figure for this finding, or ``None``."""

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly dict. ``headline_metric`` becomes a 2-list."""
        return {
            "id": self.id,
            "title": self.title,
            "detail": self.detail,
            "level": self.level,
            "source_section": self.source_section,
            "evidence": self.evidence,
            "headline_metric": (list(self.headline_metric)
                                if self.headline_metric is not None else None),
            "related_figure": self.related_figure,
            # Back-compat alias: older renderer code reads item["text"].
            "text": self.detail,
        }


def insights_from(findings: list[Finding]) -> list[str]:
    """Derive the legacy ``insights`` list from structured findings."""
    return [f.detail for f in findings]
