"""Clean a raw DataFrame: types, missing values, duplicates, outliers."""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from .dtypes import TEXT_DTYPES, is_text_dtype


def _try_numeric(series: pd.Series) -> pd.Series:
    """Try to parse a string Series as numeric, handling both thousands-separator
    commas ($1,213.77) and European decimal commas (2,30 → 2.30).

    Strategy
    --------
    1. Strip currency/percent/whitespace symbols (but NOT commas yet).
    2. Inspect the comma pattern in the surviving tokens:
       - Values that match ``\\d+,\\d{1,2}$`` are European-decimal  (2,30 → 2.30).
       - Values that match ``\\d{1,3}(,\\d{3})+`` are thousands-sep ($1,213.77 → 1213.77).
    3. Whichever pattern is more prevalent determines how commas are treated for
       the whole column; in case of a tie, thousands-separator wins (safer for
       financial columns).
    """
    s = series.astype(str)
    # Remove currency/percent/whitespace but keep commas and periods for now.
    stripped = s.str.replace(r"[$€£¥%\s]", "", regex=True)

    eu_count = int(stripped.str.match(r"^-?\d+,\d{1,2}$").sum())
    th_count = int(stripped.str.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$").sum())

    if eu_count > th_count:
        # European decimal separator: replace comma with period.
        fixed = stripped.str.replace(",", ".", regex=False)
    else:
        # Thousands separator (or no comma at all): strip commas.
        fixed = stripped.str.replace(",", "", regex=False)

    return pd.to_numeric(fixed, errors="coerce")


def _coerce_types(df: pd.DataFrame) -> pd.DataFrame:
    for col in df.columns:
        if is_text_dtype(df[col]):
            # try datetime, then numeric, else leave as string/category
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                parsed = pd.to_datetime(df[col], errors="coerce",
                                        format="mixed", dayfirst=False)
            if parsed.notna().mean() > 0.9:
                df[col] = parsed
                continue
            # Strip common currency/percent symbols before attempting numeric parse.
            # Use _try_numeric which distinguishes European decimal commas from
            # thousands-separator commas rather than blindly stripping all commas.
            numeric = _try_numeric(df[col])
            if numeric.notna().mean() > 0.9:
                df[col] = numeric
    return df


def clean(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Return (cleaned_df, log) where log is a list of human-readable actions."""
    log: list[str] = []
    df = df.copy()

    # Normalize column names
    df.columns = [str(c).strip() for c in df.columns]

    n0 = len(df)
    df = df.drop_duplicates()
    if len(df) < n0:
        log.append(f"Removed {n0 - len(df)} duplicate row(s).")

    df = _coerce_types(df)

    # Normalise string/categorical columns: strip leading/trailing whitespace and
    # collapse to title-case so variants like " EAST", "east ", "East" all become
    # "East". We only do this for object-typed columns (those not already coerced
    # to numeric/datetime above), and only when normalisation actually reduces the
    # number of distinct values (i.e. there were real case/whitespace variants).
    for col in df.select_dtypes(include=TEXT_DTYPES).columns:
        stripped = df[col].str.strip()
        normalised = stripped.str.title()
        if normalised.nunique() < df[col].nunique():
            df[col] = normalised
            log.append(
                f"Normalised '{col}': stripped whitespace & title-cased "
                f"({df[col].nunique()} distinct values after normalisation)."
            )
        else:
            df[col] = stripped

    # Boolean-synonym unification: columns whose non-null values are ALL members of
    # the known True/False synonym set (after title-casing above) are mapped to the
    # canonical strings "True" / "False".  This collapses variants like
    # Yes / Y / True -> "True"  and  No / N / False -> "False",
    # preventing the downstream OHE step from splitting one binary signal across
    # multiple redundant indicator columns.
    _BOOL_TRUE = {"True", "Yes", "Y", "1", "T", "On"}
    _BOOL_FALSE = {"False", "No", "N", "0", "F", "Off"}
    _BOOL_SYNONYMS = _BOOL_TRUE | _BOOL_FALSE
    for col in df.select_dtypes(include=TEXT_DTYPES).columns:
        uniq = set(df[col].dropna().unique())
        true_syns = uniq & _BOOL_TRUE
        false_syns = uniq & _BOOL_FALSE
        # Only unify when the column genuinely has MULTIPLE representations of
        # true or false (e.g. {"Yes", "True", "Y", "No"}).  A column that already
        # uses a single consistent true-synonym and a single consistent
        # false-synonym (e.g. {"Yes", "No"} or {"True", "False"}) is already clean
        # -- renaming it would silently destroy domain labels (e.g. Churn "Yes"/"No"
        # would become "True"/"False", producing a misleading classification report).
        needs_unification = (
            uniq
            and uniq.issubset(_BOOL_SYNONYMS)
            and true_syns
            and false_syns
            and (len(true_syns) > 1 or len(false_syns) > 1)
        )
        if needs_unification:
            before = df[col].nunique()
            df[col] = df[col].map(
                lambda v: "True" if v in _BOOL_TRUE else ("False" if v in _BOOL_FALSE else v)
            )
            after = df[col].nunique()
            if after < before:
                log.append(
                    f"Unified boolean synonyms in '{col}': "
                    f"{before} variants -> {after} canonical values (True/False)."
                )

    # Drop columns that are entirely empty
    empty_cols = [c for c in df.columns if df[c].isna().all()]
    if empty_cols:
        df = df.drop(columns=empty_cols)
        log.append(f"Dropped {len(empty_cols)} fully-empty column(s): {', '.join(empty_cols)}.")

    # Impute missing values
    for col in df.columns:
        n_missing = int(df[col].isna().sum())
        if n_missing == 0:
            continue
        if pd.api.types.is_numeric_dtype(df[col]):
            fill = df[col].median()
            df[col] = df[col].fillna(fill)
            log.append(f"Filled {n_missing} missing value(s) in '{col}' with median ({fill:.4g}).")
        elif pd.api.types.is_datetime64_any_dtype(df[col]):
            log.append(f"Left {n_missing} missing datetime value(s) in '{col}' as NaT.")
        else:
            mode = df[col].mode(dropna=True)
            fill = mode.iloc[0] if not mode.empty else "Unknown"
            df[col] = df[col].fillna(fill)
            log.append(f"Filled {n_missing} missing value(s) in '{col}' with mode ('{fill}').")

    # Flag (but don't drop) numeric outliers via IQR
    for col in df.select_dtypes(include=[np.number]).columns:
        q1, q3 = df[col].quantile([0.25, 0.75])
        iqr = q3 - q1
        if iqr == 0:
            continue
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        n_out = int(((df[col] < lo) | (df[col] > hi)).sum())
        if n_out > 0:
            log.append(f"Flagged {n_out} potential outlier(s) in '{col}' (IQR rule); not removed.")

    return df, log
