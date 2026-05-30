"""House plotting style shared by every figure-producing stage.

Centralising the style here means a single look across the DOCX, PPTX and HTML
outputs, and — crucially — that axis labels are handled in one place. The
canonical bug this fixes is seaborn's ``barplot(x=values, y=index)`` leaving the
y-axis labelled with the literal string ``"None"``; :func:`label_axes` removes a
``None``/empty label entirely instead of rendering it.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import seaborn as sns

# Accessible, max-6-colour palette (ColorBrewer-ish, colour-blind friendly).
PALETTE = ["#3c82c8", "#e1812c", "#3ca36b", "#c83c3c", "#9467bd", "#7f7f7f"]
ACCENT = PALETTE[0]
WARN = PALETTE[3]

_STYLE_APPLIED = False


def set_style() -> None:
    """Apply the house style to matplotlib/seaborn. Idempotent and cheap, so
    each stage can call it unconditionally at the top of ``run()``."""
    global _STYLE_APPLIED
    sns.set_theme(style="whitegrid", palette=PALETTE)
    matplotlib.rcParams.update({
        "figure.dpi": 120,
        "savefig.dpi": 120,
        "font.family": "sans-serif",
        "font.sans-serif": ["Segoe UI", "DejaVu Sans", "Arial", "Helvetica"],
        "font.size": 10,
        "axes.titlesize": 12,
        "axes.titleweight": "bold",
        "axes.labelsize": 10,
        "axes.labelcolor": "#333333",
        "axes.edgecolor": "#cccccc",
        "xtick.color": "#555555",
        "ytick.color": "#555555",
        "grid.color": "#e3e3e3",
        "grid.linewidth": 0.8,
        "axes.grid.axis": "both",
        "legend.frameon": False,
    })
    _STYLE_APPLIED = True


def new_fig(width_in: float = 6.0, aspect: float = 0.6):
    """Return ``(fig, ax)`` sized to match the DOCX column width at
    ``Inches(6)``. ``aspect`` is height/width."""
    if not _STYLE_APPLIED:
        set_style()
    fig, ax = plt.subplots(figsize=(width_in, width_in * aspect))
    return fig, ax


def label_axes(ax, x: str | None = None, y: str | None = None,
               title: str | None = None) -> None:
    """Set axis labels, but NEVER render a ``None``/empty label as the string
    "None" — an absent label is removed from the axis instead."""
    ax.set_xlabel(x if x else "")
    ax.set_ylabel(y if y else "")
    if title:
        ax.set_title(title)


def save_fig(fig, path: str | Path) -> str:
    """tight_layout, save PNG, close the figure. Returns the path as a str."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return str(path)
