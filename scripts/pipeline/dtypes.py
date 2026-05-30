"""Dtype helpers that behave identically on pandas 2 and pandas 3.

pandas 3.0 introduced a default ``str`` dtype (a member of the
``pd.StringDtype`` family) for text columns. Code written for pandas 2 that
gates behaviour on text columns tends to do one of two things, both of which
break on pandas 3:

* scalar checks like ``series.dtype == object`` / ``series.dtype != object``
  silently evaluate False for a pandas-3 ``str`` column, so the guarded path
  (e.g. currency->numeric coercion in clean.py) never runs; and
* ``select_dtypes(include=["object"])`` only matches str columns via a
  deprecated backward-compat shim that emits a ``Pandas4Warning`` and is
  scheduled for removal in pandas 4.

These helpers centralise the version-agnostic checks so the pipeline produces
identical results on both majors, with no deprecation warnings.

Why the include lists below work on both majors (verified empirically):
  * ``["object", "string"]`` selects object (pandas 2 text), the ``str``
    default dtype (pandas 3 text) and the ``string`` extension dtype on both,
    and crucially the presence of ``"string"`` suppresses the pandas-3
    backward-compat warning that bare ``["object"]`` would raise.
  * a bare ``"str"`` token cannot be used: pandas 2 rejects it with a
    TypeError, so we never pass it.
"""
from __future__ import annotations

import pandas as pd

# For df.select_dtypes(...): free-text columns on pandas 2 (object) and
# pandas 3 (str / string), with no Pandas4Warning on either.
TEXT_DTYPES = ["object", "string"]

# Text columns plus pandas categoricals.
CATEGORICAL_DTYPES = ["object", "string", "category"]


def is_text_dtype(obj) -> bool:
    """True for free-text/string columns on both pandas 2 and pandas 3.

    Accepts a Series or a dtype. Matches object dtype (pandas 2 default text)
    and the ``StringDtype`` family (pandas 3 default ``str`` plus the older
    ``string`` extension dtype), while returning False for numeric, datetime,
    boolean and categorical dtypes.
    """
    dtype = getattr(obj, "dtype", obj)
    return pd.api.types.is_object_dtype(dtype) or isinstance(dtype, pd.StringDtype)
