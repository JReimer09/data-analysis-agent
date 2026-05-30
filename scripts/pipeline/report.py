"""Assemble pipeline results into a polished DOCX report and a PPTX summary deck.

Both formats are rendered against fixed visual templates:

* The DOCX is a single-column, academic / journal-style document (Times New
  Roman body, justified, no colour, no figures). Numbered sections 1-9 with a
  continuous, global table-numbering scheme (Table 1, 2, ... A1). Skipped
  analytical stages emit a fixed skip sentence rather than a broken section.
* The PPTX is a 7-slide 16:9 deck built on a shared design system (the same
  tokens the HTML report uses). One idea per slide, a 6-px blue brand rule on
  every slide, and a page number bottom-right. Slides whose stage was skipped
  are dropped and the section eyebrow counters renumber to stay continuous.

Both lead with the synthesis layer (trust score, executive summary, ranked
findings, recommended actions) and degrade gracefully when ``synth`` is None.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from pptx import Presentation
from pptx.dml.color import RGBColor as PColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches as PInches
from pptx.util import Pt as PPt

# ---------------------------------------------------------------------------- #
# Shared helpers
# ---------------------------------------------------------------------------- #

_LEVEL_LABEL = {"critical": "Critical", "notable": "Notable",
                "informational": "Informational"}
# Pill text shown for the three severities on the deck / html.
_LEVEL_PILL = {"critical": "Critical", "notable": "Notable",
               "informational": "Info"}


def _today_long() -> str:
    d = date.today()
    return f"{d:%B} {d.day}, {d.year}"


def _all_insights(sections: dict) -> list[str]:
    out: list[str] = []
    for sec in sections.values():
        if sec:
            out.extend(sec.get("insights", []))
    return out


def _ranked(synth: dict | None) -> list[dict]:
    if not synth:
        return []
    return synth.get("ranked_findings") or synth.get("ranked_insights") or []


def _exec_summary(synth: dict | None, sections: dict, dataset_name: str) -> str:
    """The executive-summary narrative, with the documented fallback when the
    synthesis stage produced nothing."""
    if synth and synth.get("executive_summary"):
        return synth["executive_summary"]
    n = sum(1 for v in sections.values() if v)
    return (f"Analysis of {dataset_name} completed with {n} stages run. "
            "See sections below for detail.")


def _has(sections: dict, key: str) -> bool:
    return bool(sections.get(key))


def _forecast_change_pct(fc: dict) -> float | None:
    """Percent change from last observed to end-of-horizon, from the section's
    own history/forecast series (no new math)."""
    hist = list((fc.get("history") or {}).values())
    fore = list((fc.get("forecast") or {}).values())
    if not fore or not hist or not hist[-1]:
        return None
    last = hist[-1]
    return (fore[-1] - last) / last * 100.0


def _simple_type(dtype: str) -> str:
    d = str(dtype).lower()
    if "datetime" in d:
        return "datetime"
    if "float" in d or "int" in d:
        return "numeric"
    if "bool" in d:
        return "boolean"
    return "categorical"


def _column_cards(sections: dict) -> list[dict]:
    """Per-column health rows: name, meta line, and an OK/REVIEW verdict.

    Sourced from quality.metrics (missing %, skew) and eda.columns (dtype)."""
    q = (sections.get("quality") or {}).get("metrics", {})
    eda_cols = (sections.get("eda") or {}).get("columns", {})
    n_rows = q.get("n_rows") or 0
    missing = q.get("missing_by_column") or {}
    skew = q.get("skewness") or {}
    cards: list[dict] = []
    for col in missing:
        pct = missing.get(col, 0.0)
        nulls = round(pct / 100.0 * n_rows) if n_rows else 0
        dtype = _simple_type(eda_cols.get(col, ""))
        parts = [dtype, ("no nulls" if nulls == 0 else f"{nulls} null(s)")]
        sk = skew.get(col)
        if sk is not None:
            parts.append(f"skew = {sk:.1f}")
        review = nulls > 0 or (sk is not None and abs(sk) > 2)
        cards.append({
            "name": str(col),
            "meta": "  ·  ".join(parts),
            "ok": not review,
            "_score": (1 if nulls > 0 else 0) + (abs(sk) if sk else 0),
        })
    # Worst first; the deck/html show the 2-3 most concerning (or all if few).
    cards.sort(key=lambda c: c["_score"], reverse=True)
    return cards


def _pipeline_summary(run_status: dict | None) -> str:
    if not run_status:
        return "No per-stage status was recorded."
    done = [k for k, v in run_status.items() if v.get("status") == "ok"]
    skipped = [k for k, v in run_status.items() if v.get("status") == "skipped"]
    errored = [k for k, v in run_status.items() if v.get("status") == "error"]
    bits = []
    if done:
        bits.append(f"{len(done)} stage(s) completed")
    if skipped:
        bits.append(f"{len(skipped)} skipped ({', '.join(skipped)})")
    if errored:
        bits.append(f"{len(errored)} errored ({', '.join(errored)})")
    return "; ".join(bits) + "." if bits else "No stages ran."


def _action_title(action: str) -> str:
    """A short noun-phrase heading derived from a recommended-action sentence."""
    a = action.lower()
    rules = [
        (("skew", "log scale", "log-scale", "transform"), "Transform skewed columns"),
        (("negative",), "Handle negative entries"),
        (("outlier",), "Review outlier periods"),
        (("leak", "leaky"), "Review leaky features"),
        (("imbalance", "majority class", "resampl"), "Address class imbalance"),
        (("missing", "imputation", "incomplete"), "Investigate missing data"),
        (("naive", "forecasting approach", "benchmark"), "Reconsider the forecast"),
        (("perfect", "audit", "target-derived"), "Audit the feature set"),
        (("converge", "indicative"), "Treat forecast as indicative"),
    ]
    for keys, title in rules:
        if any(k in a for k in keys):
            return title
    words = action.split()
    return " ".join(words[:4]).rstrip(".,;:")


def _backtest_rows(bt: dict) -> list[tuple[str, dict]]:
    return [
        ("Model, 1-step", bt.get("model_one_step", {})),
        ("Model, multi-step", bt.get("model_multi_step", {})),
        ("Naive, 1-step", bt.get("naive_one_step", {})),
        ("Naive, multi-step", bt.get("naive_multi_step", {})),
    ]


# ---------------------------------------------------------------------------- #
# DOCX  (journal style)
# ---------------------------------------------------------------------------- #

_PT_TITLE = 14
_PT_H1 = 12
_PT_H2 = 11
_PT_BODY = 11
_PT_CAP = 10
_DOCX_FONT = "Times New Roman"


def _docx_setup(doc: Document) -> None:
    """US Letter, 1in margins, Times New Roman 11pt body."""
    sec = doc.sections[0]
    sec.page_width = Inches(8.5)
    sec.page_height = Inches(11)
    sec.left_margin = sec.right_margin = Inches(1.0)
    sec.top_margin = sec.bottom_margin = Inches(1.0)
    normal = doc.styles["Normal"]
    normal.font.name = _DOCX_FONT
    normal.font.size = Pt(_PT_BODY)
    # Ensure the East-Asian / complex-script font also points at Times so the
    # whole run renders consistently in Word.
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs"):
        rfonts.set(qn(attr), _DOCX_FONT)


def _docx_heading(doc: Document, text: str, size: int) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run(text)
    r.bold = True
    r.font.size = Pt(size)
    r.font.name = _DOCX_FONT
    r.font.color.rgb = RGBColor(0, 0, 0)


def _docx_body(doc: Document, text: str) -> None:
    p = doc.add_paragraph(text)
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.space_after = Pt(8)


def _docx_caption(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run(text)
    r.bold = True
    r.font.size = Pt(_PT_CAP)
    r.font.name = _DOCX_FONT


def _docx_table(doc: Document, headers: list[str], rows: list[list[str]],
                widths: list[float]) -> None:
    """A fixed-width bordered table (Table Grid). ``widths`` are fractions of the
    6.5in content area."""
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.style = "Table Grid"
    tbl.autofit = False
    tblPr = tbl._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)
    col_w = [Inches(6.5 * w) for w in widths]
    hdr = tbl.rows[0].cells
    for i, h in enumerate(headers):
        hdr[i].text = ""
        hdr[i].width = col_w[i]
        run = hdr[i].paragraphs[0].add_run(h)
        run.bold = True
        run.font.size = Pt(_PT_BODY)
        run.font.name = _DOCX_FONT
    for row in rows:
        cells = tbl.add_row().cells
        for i, val in enumerate(row):
            cells[i].text = ""
            cells[i].width = col_w[i]
            run = cells[i].paragraphs[0].add_run(str(val))
            run.font.size = Pt(_PT_BODY)
            run.font.name = _DOCX_FONT
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def build_docx(sections: dict, clean_log: list[str], out_path: Path, title: str,
               synth: dict | None = None, run_status: dict | None = None,
               dataset_name: str = "", html_path: str | None = None) -> Path:
    doc = Document()
    _docx_setup(doc)

    has_tab = _has(sections, "tabular")
    has_drv = _has(sections, "drivers")
    has_fc = _has(sections, "forecast")
    exec_summary = _exec_summary(synth, sections, dataset_name)
    ranked = _ranked(synth)
    q = (sections.get("quality") or {}).get("metrics", {})
    trust = (synth or {}).get("trust") or {}

    # Global, continuous table numbering with POSITIONAL slots: numbers are
    # reserved per section so a skipped stage leaves a gap rather than letting a
    # later table slide forward (the reference run skips Table 3 & 4 and goes
    # straight from Table 2 to Table 5).
    missing = {c: p for c, p in (q.get("missing_by_column") or {}).items() if p > 0}
    _n = 0
    no_missing = None
    if missing:
        _n += 1
        no_missing = _n            # Table 1
    _n += 1
    no_coltypes = _n               # Table 2
    no_model_metrics = _n + 1      # Table 3 (reserved even when tabular skipped)
    no_model_imp = _n + 2          # Table 4 (reserved even when tabular skipped)
    _n += 2
    no_drivers = None
    if has_drv and (sections["drivers"].get("ranked")):
        _n += 1
        no_drivers = _n
    no_backtest = None
    if has_fc and (sections["forecast"].get("backtest")):
        _n += 1
        no_backtest = _n           # Table 5 in the reference run

    # ---- Title block (centred) ------------------------------------------- #
    tp = doc.add_paragraph()
    tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tr = tp.add_run(f"Automated Analysis of {dataset_name}: Data Quality, "
                    "Exploratory Profile, and Forecast")
    tr.bold = True
    tr.font.size = Pt(_PT_TITLE)
    tr.font.name = _DOCX_FONT
    for line in ("Data Analysis Pipeline", "Automated report generated on demand"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(line)
        r.font.size = Pt(_PT_BODY)
        r.font.name = _DOCX_FONT

    # ---- Abstract --------------------------------------------------------- #
    _docx_heading(doc, "ABSTRACT", _PT_H1)
    _docx_body(doc, exec_summary)

    # ---- Keywords --------------------------------------------------------- #
    keywords = ["automated data analysis", "data quality", "exploratory analysis"]
    if has_fc:
        keywords.append("time-series forecasting")
    kp = doc.add_paragraph()
    kp.paragraph_format.space_after = Pt(8)
    kr = kp.add_run("Keywords: ")
    kr.bold = True
    kr.font.size = Pt(_PT_BODY)
    kr.font.name = _DOCX_FONT
    kr2 = kp.add_run("; ".join(keywords))
    kr2.font.size = Pt(_PT_BODY)
    kr2.font.name = _DOCX_FONT

    # ---- 1. Introduction -------------------------------------------------- #
    _docx_heading(doc, "1. INTRODUCTION", _PT_H1)
    _docx_body(doc, exec_summary)
    _docx_body(doc,
        "The remainder of this report is organised as follows. Section 2 reviews "
        "data quality, including missingness, duplicate rows, and distributional "
        "anomalies. Section 3 presents the exploratory analysis. Sections 4 through "
        "6 cover predictive modelling, key drivers, and time-series forecasting when "
        "applicable. Section 7 discusses the principal findings and recommended "
        "actions, and Section 8 concludes.")

    # ---- 2. Data quality -------------------------------------------------- #
    _docx_heading(doc, "2. DATA QUALITY", _PT_H1)
    n_rows = q.get("n_rows")
    n_cols = q.get("n_cols")
    miss_overall = q.get("missing_pct_overall")
    dups = q.get("duplicate_rows", 0)
    miss_disp = f"{miss_overall:.1f}" if miss_overall is not None else "0.0"
    _docx_body(doc,
        f"The raw dataset contained {n_rows} rows across {n_cols} columns. Overall, "
        f"{miss_disp}% of cells were missing and {dups} duplicate row(s) were "
        "detected before cleaning. The cleaning stage applied the actions documented "
        "in sub-section 2.2.")

    if missing:
        _docx_heading(doc, "2.1 Missingness by column", _PT_H2)
        _docx_body(doc,
            f"Table {no_missing} lists every column with at least one missing value, "
            "ranked by the percentage of rows with no recorded value.")
        _docx_caption(doc, f"Table {no_missing}: Missingness by column "
                            "(raw data, pre-cleaning).")
        rows = [[c, f"{p:.1f}%"] for c, p in
                sorted(missing.items(), key=lambda kv: kv[1], reverse=True)]
        _docx_table(doc, ["Column", "% missing"], rows, [0.7, 0.3])

    _docx_heading(doc, "2.2 Cleaning actions applied", _PT_H2)
    _docx_body(doc,
        "The following deterministic cleaning actions were applied prior to any "
        "analysis. Imputation choices are recorded so that any downstream finding "
        "can be traced back to the underlying raw value where required.")
    if clean_log:
        for line in clean_log:
            doc.add_paragraph(line, style="List Bullet")
    else:
        _docx_body(doc, "No cleaning actions were required.")

    # ---- 3. Exploratory data analysis ------------------------------------ #
    _docx_heading(doc, "3. EXPLORATORY DATA ANALYSIS", _PT_H1)
    eda = sections.get("eda") or {}
    eda_shape = eda.get("shape") or (None, None)
    _docx_body(doc,
        f"After cleaning, the working dataset has {eda_shape[0]} rows and "
        f"{eda_shape[1]} columns. Column types are summarised in Table "
        f"{no_coltypes}.")
    _docx_caption(doc, f"Table {no_coltypes}: Column types after cleaning.")
    type_rows = [[c, str(t)] for c, t in (eda.get("columns") or {}).items()]
    _docx_table(doc, ["Column", "Type"], type_rows, [0.65, 0.35])

    # ---- 4. Predictive model --------------------------------------------- #
    _docx_heading(doc, "4. PREDICTIVE MODEL", _PT_H1)
    if has_tab:
        tab = sections["tabular"]
        _docx_body(doc,
            f"A {tab.get('task')} model was fit for target '{tab.get('target')}' "
            f"using {tab.get('n_features')} feature(s). Held-out performance is "
            f"reported in Table {no_model_metrics}.")
        _docx_caption(doc, f"Table {no_model_metrics}: Held-out model performance.")
        metric_rows = [[k, f"{v:.4g}" if isinstance(v, float) else str(v)]
                       for k, v in (tab.get("metrics") or {}).items()]
        _docx_table(doc, ["Metric", "Value"], metric_rows, [0.6, 0.4])
        imp = tab.get("feature_importance") or tab.get("coefficients")
        if imp:
            _docx_caption(doc, f"Table {no_model_imp}: Feature importances.")
            imp_rows = [[str(k), f"{v:.4g}" if isinstance(v, (int, float)) else str(v)]
                        for k, v in (imp.items() if isinstance(imp, dict) else imp)]
            _docx_table(doc, ["Feature", "Importance"], imp_rows, [0.65, 0.35])
        if tab.get("report_text"):
            _docx_body(doc, "Per-class breakdown (precision / recall / F1-score):")
            doc.add_paragraph(tab["report_text"], style="No Spacing")
    else:
        _docx_body(doc,
            "No predictive model was fit for this run. Provide a target column via "
            "the --target flag to enable this section.")

    # ---- 5. Key drivers --------------------------------------------------- #
    _docx_heading(doc, "5. KEY DRIVERS", _PT_H1)
    if has_drv and (sections["drivers"].get("ranked")):
        drv = sections["drivers"]
        _docx_body(doc,
            "The features below are ranked by mean absolute SHAP value, i.e. their "
            f"average influence on the model's predictions (Table {no_drivers}).")
        _docx_caption(doc, f"Table {no_drivers}: Top features by SHAP impact.")
        drv_rows = [[str(r["feature"]), f"{r['mean_abs_shap']:.4g}",
                     str(r.get("direction", ""))] for r in drv["ranked"]]
        _docx_table(doc, ["Feature", "Mean |SHAP|", "Direction"], drv_rows,
                    [0.55, 0.22, 0.23])
    else:
        _docx_body(doc,
            "No driver analysis was produced. SHAP-based driver ranking is only run "
            "when a predictive model has been fit successfully.")

    # ---- 6. Time-series forecast ----------------------------------------- #
    _docx_heading(doc, "6. TIME-SERIES FORECAST", _PT_H1)
    if has_fc:
        fc = sections["forecast"]
        bt = fc.get("backtest") or {}
        _docx_body(doc,
            f"A forecast of '{fc.get('value_col')}' was produced over a "
            f"{fc.get('horizon')}-period horizon at frequency '{fc.get('freq')}' "
            f"(seasonal = {fc.get('seasonal')}). The model was validated using a "
            f"walk-forward backtest, the results of which are reported in Table "
            f"{no_backtest}.")
        if bt:
            _docx_caption(doc, f"Table {no_backtest}: Walk-forward backtest "
                               f"results ({bt.get('n_folds')} fold(s), horizon "
                               f"{bt.get('fold_horizon')} per fold).")
            rows = []
            for label, agg in _backtest_rows(bt):
                rows.append([
                    label,
                    f"{agg.get('mean_mape', float('nan')):.2f}",
                    f"{agg.get('mean_rmse', float('nan')):.4g}",
                    f"{agg.get('mean_mae', float('nan')):.4g}",
                ])
            _docx_table(doc, ["Scenario", "MAPE (%)", "RMSE", "MAE"], rows,
                        [0.4, 0.2, 0.2, 0.2])
    else:
        _docx_body(doc,
            "No time-series forecast was produced. Provide --date-col and "
            "--value-col to enable this section.")

    # ---- 7. Discussion and recommendations ------------------------------- #
    _docx_heading(doc, "7. DISCUSSION AND RECOMMENDATIONS", _PT_H1)
    _docx_body(doc,
        "The findings listed below are surfaced in order of severity. Critical "
        "findings indicate issues that materially limit the reliability of "
        "conclusions; notable findings warrant follow-up; informational items are "
        "surfaced for completeness.")
    if ranked:
        for item in ranked:
            p = doc.add_paragraph(style="List Bullet")
            lab = _LEVEL_LABEL.get(item.get("level"), "Informational")
            tag = p.add_run(f"[{lab}] ")
            tag.bold = True
            tag.font.name = _DOCX_FONT
            body = p.add_run(item.get("detail") or item.get("text", ""))
            body.font.name = _DOCX_FONT
    else:
        _docx_body(doc, "No synthesized findings available for this run.")

    _docx_heading(doc, "7.1 Recommended actions", _PT_H2)
    actions = (synth or {}).get("recommended_actions") or []
    if actions:
        _docx_body(doc,
            "Based on the findings above, the following actions are recommended "
            "before any downstream use of the dataset or model.")
        for action in actions:
            doc.add_paragraph(action, style="List Number")
    else:
        _docx_body(doc, "No synthesized findings available for this run.")

    # ---- 8. Conclusion ---------------------------------------------------- #
    _docx_heading(doc, "8. CONCLUSION", _PT_H1)
    if trust:
        _docx_body(doc,
            f"This automated analysis of {dataset_name} produced a data "
            f"trustworthiness score of {trust.get('score')}/10 "
            f"({str(trust.get('label', '')).lower()}). The detailed findings and "
            "supporting tables are presented in the preceding sections; the "
            "recommended next steps in Section 7 are intended to be acted on before "
            "the dataset is relied upon for downstream decisions.")
    else:
        _docx_body(doc,
            f"This automated analysis of {dataset_name} is complete. The detailed "
            "findings and supporting tables are presented in the preceding sections; "
            "the recommended next steps in Section 7 are intended to be acted on "
            "before the dataset is relied upon for downstream decisions.")

    # ---- 9. Appendix: run notes ------------------------------------------ #
    _docx_heading(doc, "9. APPENDIX: RUN NOTES", _PT_H1)
    _docx_body(doc,
        "Per-stage outcome for this run, recorded so the report is self-contained "
        "and any skipped or errored stage can be audited.")
    if html_path:
        _docx_body(doc, f"An interactive HTML version of this report was written "
                        f"to: {html_path}")
    _docx_caption(doc, "Table A1: Pipeline stage outcomes.")
    if run_status:
        rows = [[stage, str(info.get("status", "")),
                 f"{info.get('duration_sec', 0)}", str(info.get("reason") or "")]
                for stage, info in run_status.items()]
    else:
        rows = [["-", "-", "-", "No run-status information was recorded."]]
    _docx_table(doc, ["Stage", "Status", "Duration (s)", "Reason"], rows,
                [0.22, 0.16, 0.16, 0.46])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out_path)
    return out_path


# ---------------------------------------------------------------------------- #
# PPTX  (design-system deck)
# ---------------------------------------------------------------------------- #

INK = PColor.from_string("0B1F3A")
INK_SOFT = PColor.from_string("2B3340")
MUTED = PColor.from_string("5A6573")
MUTED_SOFT = PColor.from_string("9AA4B2")
RULE = PColor.from_string("D9DEE6")
SURFACE = PColor.from_string("F4F6FA")
PAPER = PColor.from_string("FFFFFF")
BLUE = PColor.from_string("1B5BD9")
TEAL = PColor.from_string("0F9B8E")
TEAL_SOFT = PColor.from_string("E6F5F3")
WARN = PColor.from_string("B97500")
WARN_SOFT = PColor.from_string("FFF1D6")
CRIT = PColor.from_string("B42318")
CRIT_SOFT = PColor.from_string("FEE4E2")

SANS = "Calibri"
MONO = "Consolas"

# Pill palette by severity level.
_PILL_COLORS = {
    "critical": (CRIT, CRIT_SOFT),
    "notable": (WARN, WARN_SOFT),
    "informational": (MUTED, SURFACE),
}


def _trust_pill(label: str) -> tuple[str, PColor, PColor]:
    lo = (label or "").lower()
    if lo in ("excellent", "good"):
        return label.upper(), TEAL, TEAL_SOFT
    if lo in ("moderate", "fair"):
        return label.upper(), WARN, WARN_SOFT
    return label.upper() or "POOR", CRIT, CRIT_SOFT


def _rect(slide, l, t, w, h, fill, *, line=None, rounded=False):
    shape = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE,
        PInches(l), PInches(t), PInches(w), PInches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    if line is None:
        shape.line.fill.background()
    else:
        shape.line.color.rgb = line
        shape.line.width = PPt(0.75)
    shape.shadow.inherit = False
    return shape


def _tb(slide, l, t, w, h, *, anchor=MSO_ANCHOR.TOP):
    box = slide.shapes.add_textbox(PInches(l), PInches(t), PInches(w), PInches(h))
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    return box, tf


def _set_run(r, text, *, size, color, bold=False, font=SANS, italic=False):
    r.text = text
    r.font.size = PPt(size)
    r.font.bold = bold
    r.font.italic = italic
    r.font.name = font
    r.font.color.rgb = color


def _para(tf, first=False):
    return tf.paragraphs[0] if first else tf.add_paragraph()


def _text(slide, l, t, w, h, text, *, size, color, bold=False, font=SANS,
          align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    box, tf = _tb(slide, l, t, w, h, anchor=anchor)
    p = tf.paragraphs[0]
    p.alignment = align
    _set_run(p.add_run(), text, size=size, color=color, bold=bold, font=font)
    return box, tf


def _eyebrow(slide, l, t, w, label, *, num=None):
    """Teal eyebrow. With ``num`` renders 'NN  ·  LABEL' (number+label teal,
    dot muted-soft); otherwise just the teal label."""
    box, tf = _tb(slide, l, t, w, 0.3)
    p = tf.paragraphs[0]
    if num is not None:
        _set_run(p.add_run(), f"{num:02d}", size=12, color=TEAL, bold=True)
        _set_run(p.add_run(), "  ·  ", size=12, color=MUTED_SOFT, bold=True)
    _set_run(p.add_run(), label, size=12, color=TEAL, bold=True)
    return box


def _pill(slide, l, t, text, *, fg, bg, w=None):
    w = w or (0.16 + 0.085 * len(text))
    shape = _rect(slide, l, t, w, 0.3, bg, rounded=True)
    tf = shape.text_frame
    tf.word_wrap = False
    tf.margin_top = tf.margin_bottom = 0
    tf.margin_left = tf.margin_right = PInches(0.06)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    _set_run(p.add_run(), text.upper(), size=9, color=fg, bold=True)
    return shape


def _brand_and_page(slide, page_no, total, prs):
    # 6-px blue brand rule across the very top.
    _rect(slide, 0, 0, prs.slide_width / 914400, 0.083, BLUE)
    _text(slide, prs.slide_width / 914400 - 1.3,
          prs.slide_height / 914400 - 0.45, 1.0, 0.3, f"{page_no} / {total}",
          size=10, color=MUTED_SOFT, align=PP_ALIGN.RIGHT)


def _blank_slide(prs):
    return prs.slides.add_slide(prs.slide_layouts[6])


def build_pptx(sections: dict, out_path: Path, title: str,
               synth: dict | None = None, run_status: dict | None = None,
               dataset_name: str = "") -> Path:
    prs = Presentation()
    prs.slide_width = PInches(13.333)
    prs.slide_height = PInches(7.5)
    W = 13.333
    M = 0.85  # left/right content margin

    has_fc = _has(sections, "forecast")
    has_tab = _has(sections, "tabular")
    ranked = _ranked(synth)
    actions = (synth or {}).get("recommended_actions") or []
    q = (sections.get("quality") or {}).get("metrics", {})
    trust = (synth or {}).get("trust") or {}
    today = _today_long()

    n_rows = q.get("n_rows")
    n_cols = q.get("n_cols")
    miss_overall = q.get("missing_pct_overall") or 0.0
    dups = q.get("duplicate_rows", 0)
    subtitle = ("Time-series analysis, data quality review, and forecast" if has_fc
                else "Tabular modelling, data quality review, and key drivers"
                if has_tab else "Data quality review and exploratory profile")

    # Decide which slides are present and assign continuous section numbers.
    show_actions = bool(actions)
    # at-a-glance is implicitly section 01; numbered eyebrows start at exec(02).
    sec_num = {"exec": 2}
    nxt = 3
    if has_fc:
        sec_num["forecast"] = nxt; nxt += 1
    sec_num["quality"] = nxt; nxt += 1
    if show_actions:
        sec_num["actions"] = nxt; nxt += 1
    sec_num["appendix"] = nxt

    # cover, glance, exec, quality, appendix are always present (5); forecast and
    # recommended-actions are conditional.
    total = 5 + int(has_fc) + int(show_actions)
    miss_str = f"{miss_overall:.1f}%"
    page = [0]

    def chrome(slide):
        page[0] += 1
        _brand_and_page(slide, page[0], total, prs)

    # ---------------- Slide 1: Cover ---------------------------------------- #
    s = _blank_slide(prs)
    chrome(s)
    _eyebrow(s, M, 1.4, 6, "DATA ANALYSIS REPORT")
    _text(s, M, 1.75, W - 2 * M, 1.2, dataset_name, size=60, color=INK,
          bold=True, font=MONO)
    _text(s, M, 3.15, W - 2 * M, 0.6, subtitle, size=22, color=INK_SOFT)
    _rect(s, M, 3.95, 1.3, 0.055, BLUE)
    meta = [("DATASET", f"{n_rows} rows × {n_cols} cols"),
            ("PERIOD", "Full series" if has_fc else "Cross-section"),
            ("PREPARED", today)]
    mx = M
    for lbl, val in meta:
        _text(s, mx, 4.4, 3.0, 0.3, lbl, size=11, color=MUTED_SOFT, bold=True)
        _text(s, mx, 4.72, 3.0, 0.4, val, size=18, color=INK, bold=True)
        mx += 3.3

    # ---------------- Slide 2: At a glance ---------------------------------- #
    s = _blank_slide(prs)
    chrome(s)
    _eyebrow(s, M, 0.55, 6, "DATA ANALYSIS REPORT")
    _text(s, M, 0.9, W - 2 * M, 0.7, f"Analysis of {dataset_name}", size=40,
          color=INK, bold=True)
    _text(s, M, 1.75, W - 2 * M, 0.3,
          f"{dataset_name}   ·   {today}   ·   {n_rows} rows × {n_cols} cols",
          size=13, color=MUTED)
    _rect(s, M, 2.2, W - 2 * M, 0.012, RULE)

    # Left: trust score block.
    if trust:
        _rect(s, M, 2.7, 0.05, 2.2, BLUE)
        _text(s, M + 0.25, 2.65, 3.0, 1.4, str(trust.get("score")), size=110,
              color=BLUE, bold=True)
        _text(s, M + 2.55, 3.7, 1.2, 0.5, "/ 10", size=28, color=MUTED_SOFT)
        _text(s, M + 0.25, 4.55, 4.0, 0.3, "Data trustworthiness", size=14,
              color=MUTED)
        ptxt, fg, bg = _trust_pill(trust.get("label", ""))
        _pill(s, M + 0.25, 4.95, ptxt, fg=fg, bg=bg)

    # Right: KPI cards.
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
    card_w = 2.0
    gap = 0.25
    cx = W - M - len(kpis) * card_w - (len(kpis) - 1) * gap
    for num, lbl in kpis:
        _rect(s, cx, 2.7, card_w, 1.6, SURFACE, rounded=True)
        _text(s, cx + 0.2, 3.0, card_w - 0.4, 0.7, num, size=30, color=INK,
              bold=True)
        _text(s, cx + 0.2, 3.75, card_w - 0.4, 0.4, lbl, size=13, color=MUTED)
        cx += card_w + gap

    # ---------------- Slide 3: Executive summary ---------------------------- #
    s = _blank_slide(prs)
    chrome(s)
    _eyebrow(s, M, 0.55, 8, "EXECUTIVE SUMMARY", num=sec_num["exec"])
    _text(s, M, 0.95, W - 2 * M, 0.7, "Executive summary", size=40, color=INK,
          bold=True)
    _rect(s, M, 1.8, W - 2 * M, 0.012, RULE)
    # Left panel.
    panel_w = 6.7
    _rect(s, M, 2.15, panel_w, 4.4, SURFACE, rounded=True)
    _rect(s, M, 2.15, 0.05, 4.4, BLUE)
    _eyebrow_text(s, M + 0.35, 2.45, panel_w - 0.6, "OVERVIEW", color=BLUE)
    summary = _exec_summary(synth, sections, dataset_name)
    _, body_tf = _tb(s, M + 0.35, 2.85, panel_w - 0.7, 3.5)
    for i, chunk in enumerate(summary.split("\n\n")):
        p = _para(body_tf, first=(i == 0))
        p.space_after = PPt(8)
        _set_run(p.add_run(), chunk.strip(), size=14, color=INK_SOFT)
    # Right: top findings.
    rx = M + panel_w + 0.5
    rw = W - M - rx
    _eyebrow_text(s, rx, 2.15, rw, "TOP FINDINGS", color=TEAL)
    fy = 2.55
    for item in ranked[:3]:
        lvl = item.get("level", "informational")
        fg, bg = _PILL_COLORS.get(lvl, _PILL_COLORS["informational"])
        _rect(s, rx, fy, rw, 1.15, PAPER, line=RULE, rounded=True)
        _pill(s, rx + 0.25, fy + 0.2, _LEVEL_PILL.get(lvl, "Info"), fg=fg, bg=bg)
        _text(s, rx + 0.25, fy + 0.6, rw - 0.5, 0.5, item.get("title", ""),
              size=15, color=INK, bold=True)
        fy += 1.35
    if not ranked:
        _text(s, rx, 2.55, rw, 1.0, "No synthesized findings available for this run.",
              size=13, color=MUTED)

    # ---------------- Slide 4: Forecast (optional) -------------------------- #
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

        s = _blank_slide(prs)
        chrome(s)
        _eyebrow(s, M, 0.55, 8, "FORECAST PERFORMANCE", num=sec_num["forecast"])
        _text(s, M, 0.95, W - 2 * M, 0.7, "Time-series forecast", size=40,
              color=INK, bold=True)
        _rect(s, M, 1.8, W - 2 * M, 0.012, RULE)
        # Left text.
        _eyebrow_text(s, M, 2.2, 6.5, "BACKTEST RESULT", color=BLUE)
        headline = ("Model beats the naive floor." if wins
                    else "Model trails the naive floor.")
        _text(s, M, 2.55, 6.6, 0.8, headline, size=26, color=INK, bold=True)
        _, ltf = _tb(s, M, 3.5, 6.6, 2.0)
        p = ltf.paragraphs[0]
        p.space_after = PPt(8)
        if model_mape is not None and naive_mape is not None:
            _set_run(p.add_run(),
                     f"Backtest across {bt.get('n_folds')} folds: model mean MAPE of "
                     f"{model_mape:.1f}% versus a seasonal-naive baseline of "
                     f"{naive_mape:.1f}%.", size=14, color=INK_SOFT)
        p2 = ltf.add_paragraph()
        if pct is not None:
            _set_run(p2.add_run(),
                     f"The forecast points to a {direction} in {fc.get('value_col')} "
                     f"of about {abs(pct):.0f}% by the end of the horizon.",
                     size=14, color=INK_SOFT)
        lvl = "notable" if wins else ("critical" if delta > 2 else "notable")
        fg, bg = _PILL_COLORS[lvl]
        _pill(s, M, 5.55, _LEVEL_PILL[lvl], fg=fg, bg=bg)
        # Right big-stat card.
        bx, bw = M + 7.4, W - M - (M + 7.4)
        _rect(s, bx, 2.2, bw, 4.3, SURFACE, rounded=True)
        _rect(s, bx, 2.2, 0.05, 4.3, BLUE)
        _eyebrow_text(s, bx + 0.4, 2.5, bw - 0.6, "MODEL MAPE", color=BLUE)
        _text(s, bx + 0.4, 2.85, bw - 0.6, 1.0,
              f"{model_mape:.1f}%" if model_mape is not None else "n/a",
              size=64, color=BLUE, bold=True)
        _text(s, bx + 0.4, 4.0, bw - 0.6, 0.3,
              f"{bt.get('n_folds')}-fold backtest mean", size=13, color=MUTED)
        _rect(s, bx + 0.4, 4.5, bw - 0.8, 0.012, RULE)
        _text(s, bx + 0.4, 4.65, bw - 0.6, 0.3, "vs. seasonal-naive", size=13,
              color=MUTED)
        _text(s, bx + 0.4, 4.95, bw - 0.6, 0.4,
              f"{naive_mape:.1f}%" if naive_mape is not None else "n/a",
              size=20, color=INK, bold=True)
        if model_mape is not None and naive_mape is not None:
            dtxt = (f"▼ {delta:.1f} pts better" if wins
                    else f"▲ {delta:.1f} pts worse")
            _text(s, bx + 0.4, 5.5, bw - 0.6, 0.3, dtxt, size=13,
                  color=TEAL if wins else CRIT, bold=True)

    # ---------------- Slide 5: Data quality --------------------------------- #
    s = _blank_slide(prs)
    chrome(s)
    _eyebrow(s, M, 0.55, 8, "DATASET HEALTH", num=sec_num["quality"])
    _text(s, M, 0.95, W - 2 * M, 0.7, "Data quality", size=40, color=INK,
          bold=True)
    _rect(s, M, 1.8, W - 2 * M, 0.012, RULE)
    _eyebrow_text(s, M, 2.2, 6.5, "OVERVIEW", color=BLUE)
    if miss_overall < 5:
        dq_headline = "Compact dataset, minor gaps."
    elif miss_overall <= 20:
        dq_headline = "Notable gaps in dataset."
    else:
        dq_headline = "Heavy gaps in dataset."
    _text(s, M, 2.55, 6.6, 0.6, dq_headline, size=26, color=INK, bold=True)
    _, dtf = _tb(s, M, 3.25, 6.6, 1.4)
    p = dtf.paragraphs[0]
    p.space_after = PPt(8)
    _set_run(p.add_run(),
             f"Dataset has {n_rows} rows across {n_cols} columns. {miss_str} of "
             "all cells are missing — low enough to handle with standard imputation."
             if miss_overall < 5 else
             f"Dataset has {n_rows} rows across {n_cols} columns. {miss_str} of "
             "all cells are missing.", size=14, color=INK_SOFT)
    p2 = dtf.add_paragraph()
    _set_run(p2.add_run(), f"{dups} duplicate row(s) flagged for review.",
             size=14, color=INK_SOFT)
    # Column breakdown cards.
    _eyebrow_text(s, M, 4.55, 6.6, "COLUMN BREAKDOWN", color=TEAL)
    cy = 4.9
    for card in _column_cards(sections)[:3]:
        _rect(s, M, cy, 6.6, 0.75, PAPER, line=RULE, rounded=True)
        _text(s, M + 0.25, cy + 0.1, 4.0, 0.3, card["name"], size=15, color=INK,
              bold=True, font=MONO)
        _text(s, M + 0.25, cy + 0.42, 5.0, 0.3, card["meta"], size=12, color=MUTED)
        fg, bg = (TEAL, TEAL_SOFT) if card["ok"] else (WARN, WARN_SOFT)
        _pill(s, M + 5.7, cy + 0.22, "OK" if card["ok"] else "REVIEW", fg=fg, bg=bg)
        cy += 0.85
    # Right big-stat.
    bx, bw = M + 7.4, W - M - (M + 7.4)
    _rect(s, bx, 2.2, bw, 4.3, SURFACE, rounded=True)
    _rect(s, bx, 2.2, 0.05, 4.3, BLUE)
    _eyebrow_text(s, bx + 0.4, 2.5, bw - 0.6, "DATASET SIZE", color=BLUE)
    _text(s, bx + 0.4, 2.85, bw - 0.6, 1.2, str(n_rows), size=88, color=BLUE,
          bold=True)
    _text(s, bx + 0.4, 4.3, bw - 0.6, 0.3, f"rows × {n_cols} columns", size=13,
          color=MUTED)
    _rect(s, bx + 0.4, 4.8, bw - 0.8, 0.012, RULE)
    _text(s, bx + 0.4, 4.95, bw - 0.6, 0.3, "missing cells", size=13, color=MUTED)
    _text(s, bx + 0.4, 5.25, bw - 0.6, 0.4, miss_str, size=20,
          color=INK, bold=True)
    _text(s, bx + 0.4, 5.8, bw - 0.6, 0.3, f"duplicates: {dups} row(s)", size=13,
          color=MUTED)

    # ---------------- Slide 6: Recommended actions (optional) --------------- #
    if show_actions:
        s = _blank_slide(prs)
        chrome(s)
        _eyebrow(s, M, 0.55, 8, "NEXT STEPS", num=sec_num["actions"])
        _text(s, M, 0.95, W - 2 * M, 0.7, "Recommended actions", size=40,
              color=INK, bold=True)
        _rect(s, M, 1.8, W - 2 * M, 0.012, RULE)
        ay = 2.2
        row_h = min(1.4, (6.8 - 2.2) / max(len(actions), 1))
        for i, action in enumerate(actions, start=1):
            circ = s.shapes.add_shape(MSO_SHAPE.OVAL, PInches(M), PInches(ay),
                                      PInches(0.65), PInches(0.65))
            circ.fill.solid()
            circ.fill.fore_color.rgb = BLUE
            circ.line.fill.background()
            circ.shadow.inherit = False
            ctf = circ.text_frame
            ctf.vertical_anchor = MSO_ANCHOR.MIDDLE
            cp = ctf.paragraphs[0]
            cp.alignment = PP_ALIGN.CENTER
            _set_run(cp.add_run(), f"{i:02d}", size=16, color=PAPER, bold=True)
            cardx = M + 0.95
            cardw = W - M - cardx
            _rect(s, cardx, ay, cardw, row_h - 0.1, SURFACE, rounded=True)
            _text(s, cardx + 0.3, ay + 0.12, cardw - 0.6, 0.35,
                  _action_title(action), size=16, color=INK, bold=True)
            _text(s, cardx + 0.3, ay + 0.5, cardw - 0.6, row_h - 0.6, action,
                  size=13, color=INK_SOFT)
            ay += row_h

    # ---------------- Slide 7: Run notes ------------------------------------ #
    s = _blank_slide(prs)
    chrome(s)
    _eyebrow(s, M, 0.55, 8, "APPENDIX", num=sec_num["appendix"])
    _text(s, M, 0.95, W - 2 * M, 0.7, "Run notes", size=40, color=INK, bold=True)
    _rect(s, M, 1.8, W - 2 * M, 0.012, RULE)
    _eyebrow_text(s, M, 2.2, 6, "PIPELINE STAGES", color=BLUE)
    rs = run_status or {}
    n = len(rs) + 1
    tbl_top = 2.5
    row_h = 0.3  # tight rows so a 10-stage run still leaves room for CONTEXT
    tbl_shape = s.shapes.add_table(n, 3, PInches(M), PInches(tbl_top),
                                   PInches(W - 2 * M), PInches(row_h * n))
    tbl = tbl_shape.table
    tbl.first_row = False
    tbl.horz_banding = False
    _status_text = {"ok": ("completed", TEAL), "skipped": ("skipped", WARN),
                    "error": ("error", CRIT)}
    headers = ["Stage", "Status", "Reason"]
    for j, h in enumerate(headers):
        cell = tbl.cell(0, j)
        cell.fill.solid()
        cell.fill.fore_color.rgb = BLUE
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell.margin_top = cell.margin_bottom = PInches(0.01)
        para = cell.text_frame.paragraphs[0]
        _set_run(para.add_run(), h, size=11, color=PAPER, bold=True)
    for i, (stage, info) in enumerate(rs.items(), start=1):
        status = info.get("status", "")
        disp, color = _status_text.get(status, (status, INK_SOFT))
        reason = info.get("reason") or ""
        vals = [(str(stage), INK_SOFT, False), (disp, color, True),
                (str(reason), INK_SOFT, False)]
        for j, (val, col, bold) in enumerate(vals):
            cell = tbl.cell(i, j)
            cell.fill.solid()
            cell.fill.fore_color.rgb = PAPER
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_top = cell.margin_bottom = PInches(0.01)
            para = cell.text_frame.paragraphs[0]
            _set_run(para.add_run(), val, size=10, color=col, bold=bold)
    for r in tbl.rows:
        r.height = PInches(row_h)
    ctx_y = tbl_top + row_h * n + 0.3
    _eyebrow_text(s, M, ctx_y, 6, "CONTEXT", color=BLUE)
    _text(s, M, ctx_y + 0.35, W - 2 * M, 0.8,
          f"Auto-generated from {dataset_name} on {date.today().isoformat()}. "
          f"{_pipeline_summary(run_status)}", size=13, color=INK_SOFT)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(out_path)
    return out_path


def _eyebrow_text(slide, l, t, w, label, *, color):
    """A small uppercase eyebrow in a single colour (panel sub-labels)."""
    _text(slide, l, t, w, 0.3, label, size=11, color=color, bold=True)
