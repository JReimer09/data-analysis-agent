"""Render the pipeline results as a single self-contained HTML report.

The page mirrors the PPTX deck and reuses the same design-system CSS tokens as
``templates/report_example.html`` verbatim: a cover, an at-a-glance score +
KPI row, an executive summary, an optional time-series-forecast block, a data
quality breakdown, recommended actions, and a run-notes appendix. No external
CSS/JS, no remote fonts, and no embedded figures -- everything is text and data
so the file opens and renders identically offline.
"""
from __future__ import annotations

import base64
import html
from datetime import date
from pathlib import Path

from .report import (
    _action_title,
    _column_cards,
    _exec_summary,
    _forecast_change_pct,
    _pipeline_summary,
    _ranked,
    _today_long,
)

_LEVEL_PILL = {"critical": ("Critical", "pill-critical"),
               "notable": ("Notable", "pill-notable"),
               "informational": ("Info", "pill-info")}


def _esc(text) -> str:
    return html.escape(str(text), quote=True)


def _trust_pill(label: str) -> tuple[str, str]:
    lo = (label or "").lower()
    if lo in ("excellent", "good"):
        return label, "pill-good"
    if lo in ("moderate", "fair"):
        return label, "pill-notable"
    return label or "Poor", "pill-critical"


# Design system, copied verbatim from templates/report_example.html.
_CSS = """
  :root {
    --ink:         #0B1F3A;   /* primary headings (deep navy) */
    --ink-soft:    #2B3340;   /* body text */
    --muted:       #5A6573;   /* secondary text */
    --muted-soft:  #9AA4B2;   /* tertiary, captions, page numbers */
    --rule:        #D9DEE6;   /* hairlines and table dividers */
    --surface:     #F4F6FA;   /* card / panel background */
    --paper:       #FFFFFF;   /* page background */
    --blue:        #1B5BD9;   /* accent — big numbers, links */
    --blue-strong: #1B5BD9;   /* same — used for badge fills */
    --teal:        #0F9B8E;   /* secondary accent — eyebrows, OK status */
    --teal-soft:   #E6F5F3;   /* teal pill background */
    --warn:        #B97500;   /* notable / review */
    --warn-soft:   #FFF1D6;   /* notable pill background */
    --crit:        #B42318;   /* critical */
    --crit-soft:   #FEE4E2;   /* critical pill background */

    --font-sans: "Calibri", "Segoe UI", system-ui, -apple-system, sans-serif;
    --font-mono: "Consolas", "SF Mono", Menlo, monospace;

    --shadow-card: 0 1px 2px rgba(11, 31, 58, 0.04),
                   0 2px 6px rgba(11, 31, 58, 0.06);
    --radius:     6px;
    --radius-lg:  10px;

    --content-max: 1100px;
  }

  * { box-sizing: border-box; }

  html, body {
    margin: 0;
    padding: 0;
    background: var(--paper);
    color: var(--ink-soft);
    font-family: var(--font-sans);
    font-size: 15px;
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }

  a { color: var(--blue); text-decoration: none; }
  a:hover { text-decoration: underline; }

  body::before {
    content: "";
    display: block;
    height: 6px;
    background: var(--blue);
    width: 100%;
    position: sticky;
    top: 0;
    z-index: 10;
  }

  .page {
    max-width: var(--content-max);
    margin: 0 auto;
    padding: 64px 56px 96px;
  }

  .eyebrow {
    color: var(--teal);
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    margin: 0 0 14px;
  }
  .eyebrow .sec-num {
    color: var(--teal);
    margin-right: 10px;
  }
  .eyebrow .sec-dot {
    color: var(--muted-soft);
    margin: 0 10px 0 0;
  }

  h1, h2, h3, h4 {
    color: var(--ink);
    font-weight: 700;
    margin: 0;
  }
  h1.display {
    font-family: var(--font-mono);
    font-size: 56px;
    line-height: 1.05;
    letter-spacing: -0.01em;
    color: var(--ink);
    margin: 0 0 18px;
  }
  h1.section-title {
    font-size: 40px;
    line-height: 1.1;
    margin: 0 0 6px;
  }
  h2.card-title {
    font-size: 22px;
    line-height: 1.25;
    margin: 0;
  }
  h3.panel-title {
    font-size: 17px;
    line-height: 1.3;
    margin: 0 0 4px;
  }

  .cover {
    padding-top: 48px;
    padding-bottom: 64px;
  }
  .cover .subtitle {
    color: var(--ink-soft);
    font-size: 22px;
    margin: 0 0 22px;
  }
  .cover .rule {
    width: 120px;
    height: 4px;
    background: var(--blue);
    margin: 0 0 36px;
  }
  .cover .meta-row {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, max-content));
    gap: 64px;
    margin-top: 8px;
  }
  .meta-label {
    color: var(--muted-soft);
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    margin: 0 0 4px;
  }
  .meta-value {
    color: var(--ink);
    font-size: 18px;
    font-weight: 700;
  }

  .section {
    padding: 56px 0;
    border-top: 1px solid var(--rule);
  }
  .section:first-of-type { border-top: 0; }
  .section-head { margin-bottom: 28px; }
  .section-head .rule {
    height: 1px;
    background: var(--rule);
    margin-top: 16px;
  }

  .hero-grid {
    display: grid;
    grid-template-columns: 1.1fr 1fr;
    gap: 40px;
    align-items: start;
  }
  .score-block {
    border-left: 4px solid var(--blue);
    padding: 8px 0 8px 28px;
  }
  .score-row {
    display: flex;
    align-items: baseline;
    gap: 14px;
  }
  .score-num {
    font-size: 88px;
    font-weight: 700;
    color: var(--blue);
    line-height: 1;
    letter-spacing: -0.02em;
  }
  .score-denom {
    font-size: 28px;
    color: var(--muted-soft);
    font-weight: 400;
  }
  .score-label {
    color: var(--muted);
    font-size: 14px;
    margin: 12px 0 14px;
  }
  .pill {
    display: inline-block;
    padding: 5px 12px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.1em;
    text-transform: uppercase;
  }
  .pill-good     { background: var(--teal-soft); color: var(--teal); }
  .pill-notable  { background: var(--warn-soft); color: var(--warn); }
  .pill-critical { background: var(--crit-soft); color: var(--crit); }
  .pill-info     { background: var(--surface);   color: var(--muted); }

  .metric-cards {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
    gap: 14px;
  }
  .metric-card {
    background: var(--surface);
    border-radius: var(--radius);
    padding: 18px 18px 16px;
  }
  .metric-card .num {
    color: var(--ink);
    font-size: 28px;
    font-weight: 700;
    line-height: 1.1;
    margin-bottom: 6px;
  }
  .metric-card .label {
    color: var(--muted);
    font-size: 13px;
  }

  .two-col {
    display: grid;
    grid-template-columns: 1.4fr 1fr;
    gap: 32px;
    align-items: start;
  }
  .panel {
    background: var(--surface);
    border-radius: var(--radius-lg);
    padding: 28px 32px;
  }
  .panel.bordered {
    border-left: 4px solid var(--blue);
    background: var(--surface);
  }
  .panel .panel-eyebrow,
  .panel-eyebrow {
    color: var(--blue);
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    margin: 0 0 14px;
  }
  .panel p {
    margin: 0 0 14px;
    color: var(--ink-soft);
  }
  .panel p:last-child { margin-bottom: 0; }

  .big-stat {
    background: var(--surface);
    border-left: 4px solid var(--blue);
    border-radius: var(--radius-lg);
    padding: 28px 32px;
  }
  .big-stat .stat-eyebrow {
    color: var(--blue);
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    margin: 0 0 18px;
  }
  .big-stat .stat-num {
    color: var(--blue);
    font-size: 64px;
    font-weight: 700;
    line-height: 1;
    margin: 0;
    letter-spacing: -0.01em;
  }
  .big-stat .stat-label {
    color: var(--muted);
    font-size: 13px;
    margin: 10px 0 0;
  }
  .big-stat .divider {
    height: 1px;
    background: var(--rule);
    margin: 22px 0;
  }
  .big-stat .secondary {
    color: var(--muted);
    font-size: 13px;
    margin: 0 0 4px;
  }
  .big-stat .secondary-num {
    color: var(--ink);
    font-size: 20px;
    font-weight: 700;
    margin: 0 0 8px;
  }
  .big-stat .delta {
    color: var(--teal);
    font-size: 13px;
    font-weight: 700;
  }
  .big-stat .delta-bad { color: var(--crit); }

  .findings { display: flex; flex-direction: column; gap: 14px; }
  .finding {
    background: var(--paper);
    border: 1px solid var(--rule);
    border-radius: var(--radius);
    padding: 16px 18px;
    box-shadow: var(--shadow-card);
  }
  .finding .pill { margin-bottom: 10px; }
  .finding h2.card-title { font-size: 16px; }

  .col-card {
    display: flex;
    align-items: center;
    justify-content: space-between;
    background: var(--paper);
    border: 1px solid var(--rule);
    border-radius: var(--radius);
    padding: 14px 18px;
    margin-bottom: 10px;
  }
  .col-card .col-name {
    font-family: var(--font-mono);
    font-size: 16px;
    color: var(--ink);
    font-weight: 700;
  }
  .col-card .col-meta {
    color: var(--muted);
    font-size: 13px;
    margin-top: 2px;
  }

  .actions { display: flex; flex-direction: column; gap: 18px; }
  .action {
    display: grid;
    grid-template-columns: 56px 1fr;
    gap: 18px;
    align-items: start;
  }
  .action-num {
    width: 48px;
    height: 48px;
    border-radius: 50%;
    background: var(--blue);
    color: white;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 700;
    font-size: 16px;
  }
  .action-body {
    background: var(--surface);
    border-radius: var(--radius);
    padding: 16px 20px;
  }
  .action-body h3 {
    color: var(--ink);
    font-size: 16px;
    margin: 0 0 4px;
  }
  .action-body p {
    color: var(--ink-soft);
    margin: 0;
    font-size: 14px;
  }

  .table-wrap { overflow-x: auto; }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 14px;
  }
  thead th {
    background: var(--blue);
    color: white;
    text-align: left;
    padding: 12px 16px;
    font-weight: 700;
    font-size: 13px;
  }
  tbody td {
    padding: 12px 16px;
    border-bottom: 1px solid var(--rule);
    color: var(--ink-soft);
  }
  tbody tr:nth-child(even) td { background: var(--surface); }
  tbody tr:last-child td { border-bottom: 0; }
  td .pill { font-size: 10px; padding: 3px 8px; }
  td.col-name { font-family: var(--font-mono); color: var(--ink); font-weight: 700; }

  .page-footer {
    border-top: 1px solid var(--rule);
    margin-top: 64px;
    padding-top: 18px;
    display: flex;
    justify-content: space-between;
    color: var(--muted-soft);
    font-size: 12px;
  }

  @media (max-width: 800px) {
    .page { padding: 36px 22px 72px; }
    h1.display { font-size: 38px; }
    h1.section-title { font-size: 28px; }
    .hero-grid, .two-col { grid-template-columns: 1fr; }
    .cover .meta-row { grid-template-columns: 1fr 1fr; gap: 24px; }
    .score-num { font-size: 64px; }
    .big-stat .stat-num { font-size: 48px; }
  }
"""


def _eyebrow(num: int, label: str) -> str:
    return (f'<p class="eyebrow"><span class="sec-num">{num:02d}</span>'
            f'<span class="sec-dot">·</span>{_esc(label)}</p>')


def build(sections: dict, clean_log: list[str], out_path: Path, title: str,
          synth: dict | None = None, run_status: dict | None = None,
          dataset_name: str = "") -> Path:
    has_fc = bool(sections.get("forecast"))
    has_tab = bool(sections.get("tabular"))
    today = _today_long()
    q = (sections.get("quality") or {}).get("metrics", {})
    trust = (synth or {}).get("trust") or {}
    ranked = _ranked(synth)
    actions = (synth or {}).get("recommended_actions") or []

    n_rows = q.get("n_rows")
    n_cols = q.get("n_cols")
    miss_overall = q.get("missing_pct_overall") or 0.0
    miss_str = f"{miss_overall:.1f}%"
    dups = q.get("duplicate_rows", 0)
    subtitle = ("Time-series analysis, data quality review, and forecast" if has_fc
                else "Tabular modelling, data quality review, and key drivers"
                if has_tab else "Data quality review and exploratory profile")

    # Continuous section numbering (skip-and-renumber, matching the PPTX).
    num = {"glance": 1, "exec": 2}
    nx = 3
    if has_fc:
        num["forecast"] = nx; nx += 1
    num["quality"] = nx; nx += 1
    if actions:
        num["actions"] = nx; nx += 1
    num["appendix"] = nx

    # ---- Cover ----------------------------------------------------------- #
    meta_blocks = [
        ("Dataset", f"{n_rows} rows × {n_cols} cols"),
        ("Period", "Full series" if has_fc else "Cross-section"),
        ("Prepared", today),
    ]
    meta_html = "".join(
        f'<div><p class="meta-label">{_esc(l)}</p>'
        f'<p class="meta-value">{_esc(v)}</p></div>'
        for l, v in meta_blocks)
    cover = f"""<section class="cover">
    <p class="eyebrow">Data analysis report</p>
    <h1 class="display">{_esc(dataset_name)}</h1>
    <p class="subtitle">{_esc(subtitle)}</p>
    <div class="rule"></div>
    <div class="meta-row">{meta_html}</div>
  </section>"""

    # ---- At a glance ----------------------------------------------------- #
    kpis = [(f"{n_rows}", "Rows"), (miss_str, "Missing")]
    if has_fc:
        pct = _forecast_change_pct(sections["forecast"])
        if pct is not None:
            kpis.append((f"{pct:+.0f}%", "Forecast Δ"))
    elif has_tab:
        m = sections["tabular"].get("metrics", {})
        if "roc_auc" in m:
            kpis.append((f"{m['roc_auc']:.2f}", "AUC"))
        elif "accuracy" in m:
            kpis.append((f"{m['accuracy']:.0%}", "Accuracy"))
        elif "r2" in m:
            kpis.append((f"{m['r2']:.2f}", "R²"))
    cards_html = "".join(
        f'<div class="metric-card"><div class="num">{_esc(v)}</div>'
        f'<div class="label">{_esc(l)}</div></div>' for v, l in kpis)
    if trust:
        ptxt, pcls = _trust_pill(trust.get("label", ""))
        score_block = f"""<div class="score-block">
        <div class="score-row">
          <span class="score-num">{_esc(trust.get('score'))}</span>
          <span class="score-denom">/ 10</span>
        </div>
        <p class="score-label">Data trustworthiness</p>
        <span class="pill {pcls}">{_esc(ptxt)}</span>
      </div>"""
    else:
        score_block = '<div class="score-block"><p class="score-label">Trust score unavailable for this run.</p></div>'
    glance = f"""<section class="section">
    <div class="section-head">
      {_eyebrow(num['glance'], 'At a glance')}
      <h1 class="section-title">Analysis of {_esc(dataset_name)}</h1>
      <p style="color: var(--muted); margin: 8px 0 0;">
        {_esc(dataset_name)} &nbsp;·&nbsp; {_esc(today)} &nbsp;·&nbsp; {n_rows} rows × {n_cols} cols
      </p>
      <div class="rule"></div>
    </div>
    <div class="hero-grid">
      {score_block}
      <div class="metric-cards">{cards_html}</div>
    </div>
  </section>"""

    # ---- Executive summary ----------------------------------------------- #
    summary = _exec_summary(synth, sections, dataset_name)
    para_html = "".join(f"<p>{_esc(c.strip())}</p>" for c in summary.split("\n\n"))
    if ranked:
        finds = []
        for item in ranked[:3]:
            ptxt, pcls = _LEVEL_PILL.get(item.get("level"), _LEVEL_PILL["informational"])
            finds.append(
                f'<div class="finding"><span class="pill {pcls}">{ptxt}</span>'
                f'<h2 class="card-title">{_esc(item.get("title", ""))}</h2></div>')
        finds_html = "\n".join(finds)
    else:
        finds_html = '<p class="score-label">No synthesized findings available for this run.</p>'
    exec_sec = f"""<section class="section">
    <div class="section-head">
      {_eyebrow(num['exec'], 'Executive summary')}
      <h1 class="section-title">Executive summary</h1>
      <div class="rule"></div>
    </div>
    <div class="two-col">
      <div class="panel bordered">
        <p class="panel-eyebrow">Overview</p>
        {para_html}
      </div>
      <div>
        <p class="panel-eyebrow" style="color: var(--teal);">Top findings</p>
        <div class="findings">{finds_html}</div>
      </div>
    </div>
  </section>"""

    parts = [cover, glance, exec_sec]

    # ---- Forecast (optional) --------------------------------------------- #
    if has_fc:
        fc = sections["forecast"]
        bt = fc.get("backtest") or {}
        model_mape = bt.get("model_multi_step", {}).get("mean_mape")
        naive_mape = bt.get("naive_multi_step", {}).get("mean_mape")
        wins = (model_mape is not None and naive_mape is not None
                and model_mape < naive_mape)
        delta = abs((naive_mape or 0) - (model_mape or 0))
        pct = _forecast_change_pct(fc)
        direction = "rise" if (pct or 0) >= 0 else "fall"
        headline = ("Model beats the naive floor." if wins
                    else "Model trails the naive floor.")
        lvl = "notable" if wins else ("critical" if delta > 2 else "notable")
        ptxt, pcls = _LEVEL_PILL[lvl]
        body1 = (f"Backtest across {bt.get('n_folds')} folds: model mean MAPE of "
                 f"{model_mape:.1f}% versus a seasonal-naive baseline of "
                 f"{naive_mape:.1f}%." if model_mape is not None
                 and naive_mape is not None else "")
        body2 = (f"The forecast points to a {direction} in {_esc(fc.get('value_col'))} "
                 f"of about {abs(pct):.0f}% by the end of the horizon."
                 if pct is not None else "")
        delta_cls = "delta" if wins else "delta delta-bad"
        delta_txt = (f"▼ {delta:.1f} pts better" if wins
                     else f"▲ {delta:.1f} pts worse")
        parts.append(f"""<section class="section">
    <div class="section-head">
      {_eyebrow(num['forecast'], 'Forecast performance')}
      <h1 class="section-title">Time-series forecast</h1>
      <div class="rule"></div>
    </div>
    <div class="two-col">
      <div>
        <p class="panel-eyebrow">Backtest result</p>
        <h2 class="card-title" style="font-size: 26px; margin-bottom: 16px;">{_esc(headline)}</h2>
        <p style="color: var(--ink-soft);">{_esc(body1)}</p>
        <p style="color: var(--ink-soft);">{_esc(body2)}</p>
        <span class="pill {pcls}" style="margin-top: 8px;">{ptxt}</span>
      </div>
      <div class="big-stat">
        <p class="stat-eyebrow">Model MAPE</p>
        <p class="stat-num">{model_mape:.1f}%</p>
        <p class="stat-label">{bt.get('n_folds')}-fold backtest mean</p>
        <div class="divider"></div>
        <p class="secondary">vs. seasonal-naive</p>
        <p class="secondary-num">{naive_mape:.1f}%</p>
        <p class="{delta_cls}">{delta_txt}</p>
      </div>
    </div>
  </section>""")

    # ---- Data quality ---------------------------------------------------- #
    if miss_overall < 5:
        dq_head = "Compact dataset, minor gaps."
        dq_body1 = (f"Dataset has {n_rows} rows across {n_cols} columns. {miss_str} of "
                    "all cells are missing — low enough to handle with standard imputation.")
    else:
        dq_head = "Notable gaps in dataset." if miss_overall <= 20 else "Heavy gaps in dataset."
        dq_body1 = (f"Dataset has {n_rows} rows across {n_cols} columns. {miss_str} of "
                    "all cells are missing.")
    col_html = []
    for card in _column_cards(sections)[:3]:
        pcls = "pill-good" if card["ok"] else "pill-notable"
        ptxt = "OK" if card["ok"] else "Review"
        col_html.append(f"""<div class="col-card">
          <div>
            <div class="col-name">{_esc(card['name'])}</div>
            <div class="col-meta">{_esc(card['meta'])}</div>
          </div>
          <span class="pill {pcls}">{ptxt}</span>
        </div>""")
    parts.append(f"""<section class="section">
    <div class="section-head">
      {_eyebrow(num['quality'], 'Dataset health')}
      <h1 class="section-title">Data quality</h1>
      <div class="rule"></div>
    </div>
    <div class="two-col">
      <div>
        <p class="panel-eyebrow">Overview</p>
        <h2 class="card-title" style="font-size: 26px; margin-bottom: 16px;">{_esc(dq_head)}</h2>
        <p>{_esc(dq_body1)}</p>
        <p>{dups} duplicate row(s) flagged for review.</p>
        <p class="panel-eyebrow" style="color: var(--teal); margin-top: 24px;">Column breakdown</p>
        {''.join(col_html)}
      </div>
      <div class="big-stat">
        <p class="stat-eyebrow">Dataset size</p>
        <p class="stat-num">{n_rows}</p>
        <p class="stat-label">rows × {n_cols} columns</p>
        <div class="divider"></div>
        <p class="secondary">missing cells</p>
        <p class="secondary-num">{miss_str}</p>
        <p class="secondary" style="margin-top: 8px;">duplicates: {dups} row(s)</p>
      </div>
    </div>
  </section>""")

    # ---- Recommended actions (optional) ---------------------------------- #
    if actions:
        act_html = []
        for i, action in enumerate(actions, start=1):
            act_html.append(f"""<div class="action">
        <div class="action-num">{i:02d}</div>
        <div class="action-body">
          <h3>{_esc(_action_title(action))}</h3>
          <p>{_esc(action)}</p>
        </div>
      </div>""")
        parts.append(f"""<section class="section">
    <div class="section-head">
      {_eyebrow(num['actions'], 'Next steps')}
      <h1 class="section-title">Recommended actions</h1>
      <div class="rule"></div>
    </div>
    <div class="actions">{''.join(act_html)}</div>
  </section>""")

    # ---- Run notes ------------------------------------------------------- #
    status_pill = {"ok": ("completed", "pill-good"),
                   "skipped": ("skipped", "pill-notable"),
                   "error": ("error", "pill-critical")}
    rows_html = []
    for stage, info in (run_status or {}).items():
        st = info.get("status", "")
        txt, pcls = status_pill.get(st, (st, "pill-info"))
        reason = info.get("reason") or ""
        rows_html.append(
            f'<tr><td class="col-name">{_esc(stage)}</td>'
            f'<td><span class="pill {pcls}">{_esc(txt)}</span></td>'
            f'<td>{_esc(reason)}</td></tr>')
    table_html = "".join(rows_html) or '<tr><td colspan="3">No run-status recorded.</td></tr>'
    context = (f"Auto-generated from {_esc(dataset_name)} on {date.today().isoformat()}. "
               f"{_esc(_pipeline_summary(run_status))}")
    parts.append(f"""<section class="section">
    <div class="section-head">
      {_eyebrow(num['appendix'], 'Appendix')}
      <h1 class="section-title">Run notes</h1>
      <div class="rule"></div>
    </div>
    <p class="panel-eyebrow">Pipeline stages</p>
    <div class="table-wrap">
      <table>
        <thead><tr><th style="width: 25%;">Stage</th>
          <th style="width: 20%;">Status</th><th>Reason</th></tr></thead>
        <tbody>{table_html}</tbody>
      </table>
    </div>
    <p class="panel-eyebrow" style="margin-top: 28px;">Context</p>
    <p style="color: var(--ink-soft);">{context}</p>
  </section>""")

    footer = (f'<footer class="page-footer"><div>Data analysis report</div>'
              f'<div>{_esc(dataset_name)} · {_esc(today)}</div></footer>')

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_esc(dataset_name)} — Analysis</title>
<style>{_CSS}</style>
</head>
<body>
<div class="page">
{chr(10).join(parts)}
{footer}
</div>
</body>
</html>"""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path


# ---------------------------------------------------------------------------- #
# Dashboard builder
# ---------------------------------------------------------------------------- #

_DASH_CSS = """
  .db-header {
    background: var(--ink);
    color: white;
    padding: 20px 40px;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .db-header h1 { color: white; font-size: 20px; margin: 0; font-weight: 700; }
  .db-header .db-meta { color: #8899aa; font-size: 13px; margin-top: 4px; }
  .db-body { max-width: 1280px; margin: 0 auto; padding: 28px 36px 56px; }
  .db-section { margin-bottom: 32px; }
  .db-label {
    font-size: 11px; font-weight: 700; letter-spacing: 0.13em;
    text-transform: uppercase; color: var(--teal); margin: 0 0 12px;
  }
  .kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px,1fr)); gap: 12px; }
  .kpi-tile {
    background: var(--paper); border: 1px solid var(--rule);
    border-radius: var(--radius-lg); padding: 18px 20px;
    box-shadow: var(--shadow-card);
  }
  .kpi-tile .kv { font-size: 30px; font-weight: 700; color: var(--blue); line-height: 1; }
  .kpi-tile .kl { color: var(--muted); font-size: 12px; margin-top: 5px; }
  .fig-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px,1fr)); gap: 16px; }
  .fig-tile {
    background: var(--paper); border: 1px solid var(--rule);
    border-radius: var(--radius-lg); padding: 14px;
    box-shadow: var(--shadow-card);
  }
  .fig-tile img { width: 100%; border-radius: 4px; display: block; }
  .fig-tile .fc { color: var(--muted); font-size: 11px; text-align: center; margin-top: 8px; }
  .trust-tile {
    background: var(--paper); border: 1px solid var(--rule);
    border-radius: var(--radius-lg); padding: 20px 24px;
    box-shadow: var(--shadow-card); text-align: center; min-width: 160px;
  }
  .trust-tile .tscore { font-size: 42px; font-weight: 700; color: var(--blue); line-height: 1; }
  .trust-tile .tdenom { font-size: 18px; color: var(--muted-soft); }
  .trust-tile .tlabel { color: var(--muted); font-size: 12px; margin: 6px 0 10px; }
  .hero-row { display: grid; grid-template-columns: auto 1fr; gap: 20px; align-items: start; }
  .db-footer {
    border-top: 1px solid var(--rule); margin-top: 32px; padding-top: 14px;
    color: var(--muted-soft); font-size: 11px;
  }
"""


def _fig_b64(path: object) -> str | None:
    """Return a data URI for a PNG figure, or None if the file is missing."""
    if not path:
        return None
    p = Path(str(path))
    if p.exists():
        return "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()
    return None


def build_dashboard(sections: dict, synth: dict | None, run_status: dict | None,
                    out_path: Path, title: str, dataset_name: str) -> Path:
    """Build a self-contained multi-panel HTML dashboard.

    Reads only from the in-memory payloads (sections, synth, run_status) already
    produced by the pipeline — no new statistics, no re-fitting. Figures are
    embedded as base64 so the file is fully self-contained. Panels for skipped
    stages are silently omitted.
    """
    today = _today_long()
    trust = (synth or {}).get("trust") or {}
    ranked = _ranked(synth)
    q = (sections.get("quality") or {}).get("metrics", {})
    n_rows = q.get("n_rows", "?")
    n_cols = q.get("n_cols", "?")

    # ---- Trust tile -------------------------------------------------------- #
    if trust:
        ptxt, pcls = _trust_pill(trust.get("label", ""))
        trust_html = (
            f'<div class="trust-tile">'
            f'<div class="tscore">{_esc(trust.get("score"))}'
            f'<span class="tdenom">/10</span></div>'
            f'<div class="tlabel">Data trustworthiness</div>'
            f'<span class="pill {pcls}">{_esc(ptxt)}</span>'
            f'</div>')
    else:
        trust_html = ('<div class="trust-tile">'
                      '<p style="color:var(--muted);font-size:13px;">Trust score unavailable.</p>'
                      '</div>')

    # ---- KPI tiles from ranked findings' headline_metrics ------------------ #
    kpis: list[tuple[str, str]] = []
    for f in ranked:
        hm = f.get("headline_metric")
        if hm and len(hm) >= 2:
            kpis.append((str(hm[0]), str(hm[1])))
    if not kpis:
        if n_rows != "?":
            kpis.append((str(n_rows), "Rows"))
        miss = q.get("missing_pct_overall")
        if miss is not None:
            kpis.append((f"{miss:.1f}%", "Missing"))

    kpi_html = "".join(
        f'<div class="kpi-tile"><div class="kv">{_esc(v)}</div>'
        f'<div class="kl">{_esc(l)}</div></div>'
        for v, l in kpis
    )

    # ---- Figures from all available sections ------------------------------- #
    all_figs: list[tuple[str, str]] = []
    for sec_key in ("eda", "quality", "tabular", "drivers", "forecast"):
        sec = sections.get(sec_key) or {}
        for caption, fig_path in sec.get("figures") or []:
            src = _fig_b64(fig_path)
            if src:
                all_figs.append((_esc(str(caption)), src))

    fig_html = "".join(
        f'<div class="fig-tile">'
        f'<img src="{src}" alt="{cap}">'
        f'<div class="fc">{cap}</div></div>'
        for cap, src in all_figs
    )

    # ---- Findings table ---------------------------------------------------- #
    trows = []
    for f in ranked:
        lvl = f.get("level", "informational")
        ptxt2, pcls2 = _LEVEL_PILL.get(lvl, _LEVEL_PILL["informational"])
        trows.append(
            f'<tr>'
            f'<td><span class="pill {pcls2}">{ptxt2}</span></td>'
            f'<td>{_esc(f.get("title", ""))}</td>'
            f'<td style="color:var(--muted-soft);font-size:13px;">'
            f'{_esc(f.get("detail", ""))}</td>'
            f'</tr>'
        )
    findings_rows = "".join(trows) or (
        '<tr><td colspan="3" style="color:var(--muted);">No findings for this run.</td></tr>')

    # ---- Compose ----------------------------------------------------------- #
    body_parts = []

    # Hero row: trust + KPIs
    body_parts.append(
        f'<div class="db-section">'
        f'<div class="hero-row">'
        f'{trust_html}'
        f'<div><div class="db-label">Key metrics</div>'
        f'<div class="kpi-row">{kpi_html}</div></div>'
        f'</div></div>'
    )

    # Figures grid (only if any exist)
    if fig_html:
        body_parts.append(
            f'<div class="db-section">'
            f'<div class="db-label">Charts &amp; figures</div>'
            f'<div class="fig-row">{fig_html}</div>'
            f'</div>'
        )

    # Findings table
    body_parts.append(
        f'<div class="db-section">'
        f'<div class="db-label">Findings</div>'
        f'<div class="table-wrap"><table>'
        f'<thead><tr>'
        f'<th style="width:14%">Severity</th>'
        f'<th style="width:32%">Finding</th>'
        f'<th>Detail</th>'
        f'</tr></thead>'
        f'<tbody>{findings_rows}</tbody>'
        f'</table></div>'
        f'</div>'
    )

    footer = (
        f'<div class="db-footer">'
        f'Dashboard generated from {_esc(dataset_name)} on {_esc(today)}.'
        f'</div>'
    )

    doc = (
        f'<!DOCTYPE html>\n'
        f'<html lang="en">\n'
        f'<head>\n'
        f'<meta charset="UTF-8">\n'
        f'<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'<title>{_esc(title)} — Dashboard</title>\n'
        f'<style>{_CSS}{_DASH_CSS}</style>\n'
        f'</head>\n'
        f'<body>\n'
        f'<div class="db-header">\n'
        f'  <div>\n'
        f'    <h1>{_esc(title)}</h1>\n'
        f'    <div class="db-meta">{_esc(dataset_name)}'
        f' &nbsp;·&nbsp; {_esc(today)}'
        f' &nbsp;·&nbsp; {n_rows} rows × {n_cols} cols</div>\n'
        f'  </div>\n'
        f'</div>\n'
        f'<div class="db-body">\n'
        + "\n".join(body_parts)
        + f'\n{footer}\n'
        f'</div>\n'
        f'</body>\n'
        f'</html>'
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path
