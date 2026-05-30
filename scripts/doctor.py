#!/usr/bin/env python3
"""Health check for the data-analysis-agent plugin.

Diagnoses the most common reasons the plugin "doesn't work on my machine" --
almost all of which trace back to the SessionStart bootstrap (scripts/bootstrap_env.sh)
not having finished building the per-user virtualenv and installing dependencies.

It is designed to run under *either* interpreter:

  * Under the plugin venv python (``${CLAUDE_PLUGIN_DATA}/venv/bin/python``) it can
    additionally import every dependency and run a live pipeline smoke test.
  * Under the system python (when the venv does not exist yet) it still reports
    *why* the bootstrap could not build the venv -- interpreter version, write
    permissions on the data dir, and the tail of the bootstrap log.

Exit code is 0 when there are no hard failures, 1 otherwise, so it can gate CI
or a support script. Pass ``--json`` for a machine-readable report.

Environment variables (set by Claude Code at runtime; the script degrades
gracefully when they are absent):
  CLAUDE_PLUGIN_ROOT  read-only plugin install dir (contains scripts/)
  CLAUDE_PLUGIN_DATA  writable per-user data dir (contains venv/)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# (requirement spec name, import name) for the runtime dependencies we care about.
# Names that differ between pip and import are listed explicitly.
_CORE_DEPS = [
    ("pandas", "pandas"),
    ("numpy", "numpy"),
    ("scikit-learn", "sklearn"),
    ("matplotlib", "matplotlib"),
    ("seaborn", "seaborn"),
    ("statsmodels", "statsmodels"),
    ("shap", "shap"),
    ("python-docx", "docx"),
    ("python-pptx", "pptx"),
    ("openpyxl", "openpyxl"),
    ("pyarrow", "pyarrow"),
]
# Only needed for the optional /review-pipeline agent.
_AGENT_DEPS = [
    ("anthropic", "anthropic"),
    ("python-dotenv", "dotenv"),
    ("pytest", "pytest"),
]

_MIN_PY = (3, 10)

PASS, WARN, FAIL = "pass", "warn", "fail"
_GLYPH = {PASS: "OK  ", WARN: "WARN", FAIL: "FAIL"}


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def add(self, status: str, name: str, detail: str = "", fix: str = "") -> None:
        self.checks.append(
            {"status": status, "name": name, "detail": detail, "fix": fix}
        )

    @property
    def worst(self) -> str:
        if any(c["status"] == FAIL for c in self.checks):
            return FAIL
        if any(c["status"] == WARN for c in self.checks):
            return WARN
        return PASS

    def render(self) -> str:
        lines = ["data-analysis-agent health check", "=" * 33, ""]
        for c in self.checks:
            lines.append(f"[{_GLYPH[c['status']]}] {c['name']}")
            if c["detail"]:
                lines.append(f"        {c['detail']}")
            if c["fix"] and c["status"] != PASS:
                lines.append(f"        fix: {c['fix']}")
        lines.append("")
        summary = {
            PASS: "All checks passed. The plugin is ready to use.",
            WARN: "Usable, but with warnings (see above).",
            FAIL: "One or more checks FAILED. The analysis skills will not run "
                  "until these are resolved.",
        }[self.worst]
        lines.append(summary)
        return "\n".join(lines)


def _venv_python(data_dir: Path) -> Path | None:
    for rel in ("venv/bin/python", "venv/Scripts/python.exe"):
        cand = data_dir / rel
        if cand.exists():
            return cand
    return None


def _running_in_plugin_venv(data_dir: Path) -> bool:
    # Use sys.prefix, not sys.executable: a venv's bin/python is typically a
    # symlink to the system interpreter, so resolving sys.executable would point
    # outside the venv. sys.prefix is the venv directory itself.
    try:
        prefix = Path(sys.prefix).resolve()
        venv = (data_dir / "venv").resolve()
        return prefix == venv
    except Exception:
        return False


def run_checks() -> Report:
    rep = Report()

    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    data = os.environ.get("CLAUDE_PLUGIN_DATA")

    # --- 1. Plugin environment variables ---------------------------------- #
    if root and data:
        rep.add(PASS, "Plugin environment variables", f"ROOT={root}\n        DATA={data}")
    else:
        missing = [n for n, v in (("CLAUDE_PLUGIN_ROOT", root), ("CLAUDE_PLUGIN_DATA", data)) if not v]
        rep.add(
            WARN, "Plugin environment variables",
            f"not set: {', '.join(missing)} (expected when run outside Claude Code)",
            "Run /doctor from inside a Claude Code session so the plugin sets these.",
        )

    data_dir = Path(data) if data else None
    root_dir = Path(root) if root else None

    # --- 2. Interpreter version ------------------------------------------- #
    v = sys.version_info
    pyver = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) >= _MIN_PY:
        rep.add(PASS, "Python interpreter", f"{pyver} at {sys.executable}")
    else:
        rep.add(
            FAIL, "Python interpreter",
            f"{pyver} at {sys.executable} (need >= {_MIN_PY[0]}.{_MIN_PY[1]})",
            f"Install Python >= {_MIN_PY[0]}.{_MIN_PY[1]} and start a fresh session "
            "so the bootstrap rebuilds the venv with it.",
        )

    # --- 3. Data dir is writable ------------------------------------------ #
    if data_dir:
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            probe = data_dir / ".doctor_write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            rep.add(PASS, "Data directory is writable", str(data_dir))
        except Exception as e:
            rep.add(
                FAIL, "Data directory is writable",
                f"{data_dir} -- {type(e).__name__}: {e}",
                "The bootstrap cannot create the venv without write access here. "
                "Check filesystem permissions / disk space.",
            )

    # --- 4. The venv exists ----------------------------------------------- #
    vpy = _venv_python(data_dir) if data_dir else None
    if data_dir and vpy:
        in_venv = _running_in_plugin_venv(data_dir)
        note = "running under it now" if in_venv else "exists (not the current interpreter)"
        rep.add(PASS, "Plugin virtualenv", f"{vpy} ({note})")
    elif data_dir:
        rep.add(
            FAIL, "Plugin virtualenv",
            f"no interpreter found under {data_dir / 'venv'}",
            "The SessionStart bootstrap has not completed. Start a fresh Claude "
            "Code session, or run the bootstrap manually: "
            '"${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap_env.sh"',
        )

    # --- 5. requirements stamp is in sync --------------------------------- #
    if root_dir and data_dir:
        req_src = root_dir / "scripts" / "requirements.txt"
        req_stamp = data_dir / "requirements.txt"
        try:
            if not req_src.exists():
                rep.add(WARN, "Dependency manifest", f"missing source: {req_src}")
            elif not req_stamp.exists():
                rep.add(
                    WARN, "Dependency stamp",
                    "no install stamp yet -- deps may not be installed",
                    "Let the SessionStart bootstrap finish (it installs deps on first run).",
                )
            elif req_src.read_text() == req_stamp.read_text():
                rep.add(PASS, "Dependency stamp", "in sync with requirements.txt")
            else:
                rep.add(
                    WARN, "Dependency stamp",
                    "requirements.txt changed since last install -- deps are stale",
                    "Start a fresh session (the bootstrap reinstalls on change) or "
                    'run "${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap_env.sh".',
                )
        except Exception as e:
            rep.add(WARN, "Dependency stamp", f"could not compare: {type(e).__name__}: {e}")

    # --- 6. Core dependencies import -------------------------------------- #
    # Only meaningful when we are the venv python (or deps happen to be on this
    # interpreter). When the venv exists but we are NOT it, say so rather than
    # reporting misleading misses.
    can_check_imports = (not data_dir) or _running_in_plugin_venv(data_dir) or (vpy is None)
    if can_check_imports:
        missing_core = []
        versions = []
        for spec, mod in _CORE_DEPS:
            try:
                m = __import__(mod)
                versions.append(f"{spec}={getattr(m, '__version__', '?')}")
            except Exception:
                missing_core.append(spec)
        if not missing_core:
            rep.add(PASS, "Core dependencies", ", ".join(versions))
        else:
            rep.add(
                FAIL, "Core dependencies",
                f"cannot import: {', '.join(missing_core)}",
                "Dependencies are not installed in this interpreter. Re-run the "
                'bootstrap: "${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap_env.sh".',
            )
        # Optional agent deps -> warn only.
        missing_agent = []
        for spec, mod in _AGENT_DEPS:
            try:
                __import__(mod)
            except Exception:
                missing_agent.append(spec)
        if missing_agent:
            rep.add(
                WARN, "Optional /review-pipeline dependencies",
                f"not importable: {', '.join(missing_agent)} "
                "(only needed for the /review-pipeline agent)",
                "Re-run the bootstrap if you intend to use /review-pipeline.",
            )
        else:
            rep.add(PASS, "Optional /review-pipeline dependencies", "all present")
    else:
        rep.add(
            WARN, "Dependency import check",
            "skipped -- not running under the plugin venv",
            'Re-run with the venv python: "$VPY" doctor.py '
            "(the analyze/explore skills resolve $VPY for you).",
        )

    # --- 7. Live pipeline smoke test -------------------------------------- #
    # The real product check: can the cleaning stage coerce currency text to
    # numbers? This is the exact path the pandas-3 default str dtype used to
    # break, so it doubles as a regression guard at runtime.
    if can_check_imports:
        try:
            scripts_dir = (root_dir / "scripts") if root_dir else Path(__file__).resolve().parent
            sys.path.insert(0, str(scripts_dir))
            import pandas as pd  # noqa: E402
            from pipeline import clean  # noqa: E402

            df = pd.DataFrame({"spend": ["$1,200.00", "$2,500.50", "$95.10"]})
            out, _ = clean.clean(df)
            ok = pd.api.types.is_numeric_dtype(out["spend"]) and abs(out["spend"].iloc[1] - 2500.50) < 1e-6
            if ok:
                rep.add(PASS, "Pipeline smoke test",
                        f"currency->numeric coercion works (pandas {pd.__version__})")
            else:
                rep.add(FAIL, "Pipeline smoke test",
                        f"currency coercion produced unexpected output (pandas {pd.__version__})",
                        "Report this with your pandas version: it indicates a pipeline bug.")
        except Exception as e:
            rep.add(WARN, "Pipeline smoke test",
                    f"could not run: {type(e).__name__}: {e}")

    # --- 8. Bootstrap log tail -------------------------------------------- #
    if data_dir:
        log = data_dir / "bootstrap.log"
        if log.exists():
            try:
                tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-8:]
                rep.add(PASS if rep.worst != FAIL else WARN, "Bootstrap log (last lines)",
                        "\n        ".join(tail) if tail else "(empty)")
            except Exception as e:
                rep.add(WARN, "Bootstrap log", f"could not read: {e}")
        else:
            rep.add(WARN, "Bootstrap log", f"no log at {log} (bootstrap may not have run)")

    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Health check for the data-analysis-agent plugin.")
    ap.add_argument("--json", action="store_true", help="emit a machine-readable JSON report")
    args = ap.parse_args(argv)

    rep = run_checks()
    if args.json:
        print(json.dumps({"status": rep.worst, "checks": rep.checks}, indent=2))
    else:
        print(rep.render())
    return 0 if rep.worst != FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
