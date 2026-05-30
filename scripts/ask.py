"""Focused-question CLI for the data-analysis agent.

``analyze.py`` is all-or-nothing: it runs every stage and produces a full DOCX/
HTML/PPTX report. Some user requests are narrower -- "what's the correlation
between customer location and monthly spend", "summarise the spend column" --
and deserve a short, direct answer rather than the whole report.

``ask.py`` reuses the same ingest + clean front-end as ``analyze.py`` (so the
data is loaded and typed identically) and then runs exactly one focused
primitive, printing a compact JSON answer and optionally saving one figure.

It is deliberately small and additive: it imports the existing pipeline modules
and the new ``associations`` primitive, and does not touch ``analyze.py`` or the
report builders.

Examples:
  python ask.py --data sample_tabular.csv --associate region monthly_charges
  python ask.py --data sample_tabular.csv --associate tenure_months monthly_charges
  python ask.py --data sample_tabular.csv --describe monthly_charges
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from pipeline import associations, clean, ingest


def _describe(df, col: str) -> dict:
    if col not in df.columns:
        raise ValueError(f"Column '{col}' not in dataset.")
    s = df[col]
    out: dict = {"column": col, "dtype": str(s.dtype), "n": int(s.shape[0]),
                 "missing": int(s.isna().sum()),
                 "missing_pct": round(float(s.isna().mean() * 100), 2),
                 "n_unique": int(s.nunique(dropna=True))}
    if str(s.dtype).startswith(("int", "float")):
        desc = s.describe()
        out["stats"] = {k: round(float(v), 4) for k, v in desc.items()}
        out["summary"] = (f"'{col}': mean {out['stats'].get('mean')}, "
                          f"median {round(float(s.median()), 4)}, range "
                          f"[{out['stats'].get('min')}, {out['stats'].get('max')}], "
                          f"{out['missing_pct']}% missing.")
    else:
        vc = s.value_counts().head(10)
        out["top_values"] = {str(k): int(v) for k, v in vc.items()}
        top = (str(vc.index[0]), int(vc.iloc[0])) if len(vc) else (None, 0)
        out["summary"] = (f"'{col}': {out['n_unique']} unique values; most "
                          f"common '{top[0]}' ({top[1]} rows); "
                          f"{out['missing_pct']}% missing.")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Focused-question CLI")
    ap.add_argument("--data", required=True,
                    help="Path to CSV/TSV/Excel/Parquet/JSON dataset")
    ap.add_argument("--associate", nargs=2, metavar=("COL_A", "COL_B"),
                    help="Measure the association between two columns "
                         "(dtype-aware: Pearson / eta-squared / Cramer's V).")
    ap.add_argument("--describe", metavar="COL",
                    help="Quick stats / value counts for one column.")
    ap.add_argument("--outdir", default="outputs",
                    help="Where to write the figure + answer.json")
    ap.add_argument("--no-clean", action="store_true",
                    help="Skip the cleaning stage (use raw loaded data).")
    args = ap.parse_args(argv)

    if not (args.associate or args.describe):
        ap.error("give a question: --associate COL_A COL_B  or  --describe COL")

    outdir = Path(args.outdir)
    figdir = outdir / "figures"

    df = ingest.load(args.data)
    if not args.no_clean:
        df, _ = clean.clean(df)

    if args.associate:
        answer = associations.associate(df, args.associate[0], args.associate[1],
                                         figdir=figdir)
    else:
        answer = _describe(df, args.describe)

    print(answer["summary"])
    if answer.get("figure"):
        print(f"figure: {answer['figure']}")
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "answer.json").write_text(json.dumps(answer, indent=2, default=str))
    print(f"JSON: {outdir / 'answer.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
