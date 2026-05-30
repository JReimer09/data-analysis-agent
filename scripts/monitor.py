"""Monitoring agent for the data-analysis agent (analyze.py).

An autonomous agent that:
  1. Runs analyze.py against one or more scenarios you provide.
  2. Reasons about run correctness, statistical validity, and report quality.
  3. Troubleshoots any errors it hits, and decides ON ITS OWN whether a fix
     to analyze.py / pipeline/*.py is warranted, applies it, verifies it
     against the regression suite, and decides whether to KEEP the fix
     (make it permanent) or revert it.

The agent's reasoning, critiques, and fix decisions are internal: they are NOT
the output of this tool. The ONLY thing monitor.py returns is the set of
artifacts analyze.py produces -- every form of the report (DOCX, HTML, PPTX),
the HTML artifact, the JSON summaries, and the figures -- as a manifest of
file paths. After the agent has settled the code, monitor.py runs each scenario
one final time so the returned artifacts reflect the final state of the code.

It is built as a tool-use loop on the Anthropic SDK (the `anthropic`
package), so it only needs ANTHROPIC_API_KEY in the environment -- no
Node/Claude CLI required. The key is read from a local .env file (see
.env.example) or from the ambient environment.

Before any code edits, the current analyze.py + pipeline/*.py are snapshotted
into .monitor_backups/<timestamp>/ so any change the agent keeps is reversible
by hand.

Examples:
  # Put your key in .env (copy .env.example), then:

  # Test the two bundled sample paths
  python monitor.py \
      --run "--data sample_tabular.csv --target churned" \
      --run "--data sample_timeseries.csv --date-col month --value-col revenue --horizon 12"

  # Pick a model / raise the step budget
  python monitor.py --run "..." --model claude-opus-4-7 --max-steps 60
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import anthropic
except ImportError:
    sys.exit("The 'anthropic' package is required. Install it with: pip install anthropic")

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass  # .env support is optional; the key can still come from the environment

BASE_DIR = Path(__file__).resolve().parent
BACKUP_ROOT = BASE_DIR / ".monitor_backups"
EDITABLE_FILES = ["analyze.py"] + sorted(
    p.relative_to(BASE_DIR).as_posix() for p in (BASE_DIR / "pipeline").glob("*.py")
)  # forward-slash paths so agent-supplied 'pipeline/foo.py' matches on every OS
MAX_OUTPUT_CHARS = 20_000  # cap any single tool result fed back to the model

# Snapshot the auto-fix tools (git_diff/revert_file) compare against. backup_code()
# sets this at the start of every run; it only stays None if a tool is somehow
# called before the run begins.
CURRENT_BACKUP: Path | None = None

# Set True whenever the editable source on disk diverges from the cached source
# block in the system prompt (after an edit or revert), so the agent loop knows to
# rebuild that block before the next request instead of serving a stale cache.
SOURCE_CACHE_DIRTY: bool = False


# --------------------------------------------------------------------------- #
# Safety helpers
# --------------------------------------------------------------------------- #
def _resolve_in_base(rel_path: str) -> Path:
    """Resolve a user/agent supplied path and ensure it stays inside BASE_DIR."""
    p = (BASE_DIR / rel_path).resolve()
    if BASE_DIR not in p.parents and p != BASE_DIR:
        raise ValueError(f"Path '{rel_path}' escapes the project directory; refused.")
    return p


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    half = MAX_OUTPUT_CHARS // 2
    return text[:half] + f"\n\n... [truncated {len(text) - MAX_OUTPUT_CHARS} chars] ...\n\n" + text[-half:]


def backup_code() -> Path:
    global CURRENT_BACKUP
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_ROOT / stamp
    (dest / "pipeline").mkdir(parents=True, exist_ok=True)
    for rel in EDITABLE_FILES:
        src = BASE_DIR / rel
        if src.exists():
            shutil.copy2(src, dest / rel)
    CURRENT_BACKUP = dest
    return dest


def build_source_block() -> str:
    """Concatenate the current contents of every editable file into one string.

    Pre-loaded into the system prompt (as a cached block) so the agent can read
    pipeline source without spending tokens on repeated read_file calls."""
    parts = [
        "CURRENT source of the editable files (analyze.py + pipeline/*.py). This is "
        "kept in sync with any edits you make, so rely on it instead of re-reading "
        "these files unless you suspect the cache is stale."
    ]
    for rel in EDITABLE_FILES:
        p = BASE_DIR / rel
        contents = p.read_text(encoding="utf-8") if p.exists() else "(file not found)"
        parts.append(f"===== FILE: {rel} =====\n{contents}")
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- #
# Tools exposed to the model
# --------------------------------------------------------------------------- #
def tool_run_analysis(args_str: str, timeout: int = 600) -> str:
    """Run `python analyze.py <args_str>` and capture exit code + output."""
    try:
        argv = shlex.split(args_str)
    except ValueError as e:
        return f"Could not parse args: {e}"
    cmd = [sys.executable, "analyze.py", *argv]
    try:
        proc = subprocess.run(
            cmd, cwd=BASE_DIR, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return f"TIMEOUT after {timeout}s running: {' '.join(cmd)}"
    out = (
        f"$ python analyze.py {args_str}\n"
        f"exit_code: {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n"
        f"--- stderr ---\n{proc.stderr}"
    )
    return _truncate(out)


def tool_read_file(path: str) -> str:
    p = _resolve_in_base(path)
    if not p.exists():
        return f"File not found: {path}"
    if not p.is_file():
        return f"Not a file: {path}"
    try:
        return _truncate(p.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        return f"[binary file, {p.stat().st_size} bytes] {path}"


def tool_list_dir(path: str = ".") -> str:
    p = _resolve_in_base(path)
    if not p.exists():
        return f"Directory not found: {path}"
    lines = []
    for child in sorted(p.iterdir()):
        kind = "d" if child.is_dir() else "f"
        size = child.stat().st_size if child.is_file() else "-"
        lines.append(f"{kind} {size:>10} {child.relative_to(BASE_DIR)}")
    return "\n".join(lines) or "(empty)"


def tool_edit_file(path: str, old: str, new: str) -> str:
    path = path.replace("\\", "/")
    if path not in EDITABLE_FILES:
        return (
            f"Refused: '{path}' is not an editable pipeline file. "
            f"Editable files: {EDITABLE_FILES}"
        )
    p = _resolve_in_base(path)
    if not p.exists():
        return f"File not found: {path}"
    text = p.read_text(encoding="utf-8")
    count = text.count(old)
    if count == 0:
        return "Refused: `old` string not found. Read the file again and match it exactly."
    if count > 1:
        return f"Refused: `old` string appears {count} times; make it unique with more context."
    p.write_text(text.replace(old, new), encoding="utf-8")
    global SOURCE_CACHE_DIRTY
    SOURCE_CACHE_DIRTY = True  # disk now diverges from the cached source block
    return f"Edited {path}: replaced 1 occurrence."


def tool_git_diff(path: str | None = None) -> str:
    """Unified diff of editable file(s) against their snapshot in CURRENT_BACKUP.

    Diffs every editable file when `path` is None, otherwise just that file. Uses
    difflib (not git) since the project is not guaranteed to be a git repo."""
    if CURRENT_BACKUP is None:
        return "No backup available yet; nothing to diff against."
    if path is None:
        rels = EDITABLE_FILES
    else:
        path = path.replace("\\", "/")
        if path not in EDITABLE_FILES:
            return (
                f"Refused: '{path}' is not an editable pipeline file. "
                f"Editable files: {EDITABLE_FILES}"
            )
        rels = [path]

    chunks = []
    for rel in rels:
        cur = BASE_DIR / rel
        old = CURRENT_BACKUP / rel
        cur_lines = cur.read_text(encoding="utf-8").splitlines(keepends=True) if cur.exists() else []
        old_lines = old.read_text(encoding="utf-8").splitlines(keepends=True) if old.exists() else []
        diff = "".join(difflib.unified_diff(
            old_lines, cur_lines,
            fromfile=f"backup/{rel}", tofile=f"current/{rel}",
        ))
        if diff:
            chunks.append(diff)
    if not chunks:
        return "(no changes since backup)"
    return _truncate("\n".join(chunks))


def tool_revert_file(path: str) -> str:
    """Restore one editable file from CURRENT_BACKUP, undoing the agent's edits."""
    path = path.replace("\\", "/")
    if path not in EDITABLE_FILES:
        return (
            f"Refused: '{path}' is not an editable pipeline file. "
            f"Editable files: {EDITABLE_FILES}"
        )
    if CURRENT_BACKUP is None:
        return "Refused: no backup available yet; nothing to revert to."
    src = CURRENT_BACKUP / path
    if not src.exists():
        return f"Refused: no backup of '{path}' exists in {CURRENT_BACKUP.name}."
    shutil.copy2(src, _resolve_in_base(path))
    global SOURCE_CACHE_DIRTY
    SOURCE_CACHE_DIRTY = True  # disk now diverges from the cached source block
    return f"Reverted {path} from backup {CURRENT_BACKUP.name}."


def tool_run_python(code: str, timeout: int = 300) -> str:
    """Run a short Python snippet (cwd=project) for inspecting outputs/critique."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=BASE_DIR,
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"TIMEOUT after {timeout}s"
    return _truncate(
        f"exit_code: {proc.returncode}\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
    )


def tool_run_tests(expr: str | None = None, timeout: int = 600) -> str:
    """Run the regression suite (pytest). Optional -k expression to filter."""
    cmd = [sys.executable, "-m", "pytest", "-q"]
    if expr:
        cmd += ["-k", expr]
    try:
        proc = subprocess.run(cmd, cwd=BASE_DIR, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"TIMEOUT after {timeout}s running pytest"
    return _truncate(
        f"$ {' '.join(cmd)}\nexit_code: {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
    )


TOOL_IMPL = {
    "run_analysis": lambda i: tool_run_analysis(i["args"], i.get("timeout", 600)),
    "run_tests": lambda i: tool_run_tests(i.get("expr"), i.get("timeout", 600)),
    "read_file": lambda i: tool_read_file(i["path"]),
    "list_dir": lambda i: tool_list_dir(i.get("path", ".")),
    "edit_file": lambda i: tool_edit_file(i["path"], i["old"], i["new"]),
    "git_diff": lambda i: tool_git_diff(i.get("path")),
    "revert_file": lambda i: tool_revert_file(i["path"]),
    "run_python": lambda i: tool_run_python(i["code"], i.get("timeout", 300)),
}

TOOLS = [
    {
        "name": "run_analysis",
        "description": "Run analyze.py with the given CLI argument string (e.g. "
                       "'--data sample_tabular.csv --target churned'). Returns exit code, "
                       "stdout and stderr. Use this to execute scenarios and to verify fixes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "args": {"type": "string", "description": "CLI args passed to analyze.py"},
                "timeout": {"type": "integer", "description": "Seconds before timeout (default 600)"},
            },
            "required": ["args"],
        },
    },
    {
        "name": "run_tests",
        "description": "Run the regression test suite (pytest, in tests/). This suite is the "
                       "AUTHORITATIVE bar -- it encodes every previously-fixed bug as an assertion. "
                       "Optionally pass `expr` for a pytest -k filter. Returns exit code and output.",
        "input_schema": {
            "type": "object",
            "properties": {
                "expr": {"type": "string", "description": "Optional pytest -k filter expression"},
                "timeout": {"type": "integer"},
            },
        },
    },
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file inside the project (e.g. analyze.py, "
                       "pipeline/tabular.py, outputs/summary.json). For analyze.py and "
                       "pipeline/*.py the current source is already in your system prompt -- "
                       "prefer reading from there unless you've made an edit and want to confirm "
                       "what's on disk.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "list_dir",
        "description": "List a directory inside the project (default project root). "
                       "Use to confirm which output files/figures were produced.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Relative dir, default '.'"}},
        },
    },
    {
        "name": "edit_file",
        "description": "Apply a single exact-string replacement to one of the editable pipeline "
                       f"files ({EDITABLE_FILES}). `old` must appear exactly once. Use to fix bugs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string", "description": "Exact existing text to replace"},
                "new": {"type": "string", "description": "Replacement text"},
            },
            "required": ["path", "old", "new"],
        },
    },
    {
        "name": "git_diff",
        "description": "Show a unified diff of the editable pipeline files against the backup "
                       "snapshot taken before any edits. Call after editing to confirm exactly "
                       "what changed. Omit `path` to diff every editable file, or pass one to "
                       "diff just that file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional single editable file to diff"},
            },
        },
    },
    {
        "name": "revert_file",
        "description": "Restore one editable pipeline file from the pre-edit backup, undoing your "
                       "changes to it. Use this to back a fix out cleanly instead of reconstructing "
                       "the original text through edit_file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Editable file to revert"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "run_python",
        "description": "Run a short Python snippet (cwd = project dir) to inspect outputs for "
                       "critique -- e.g. open outputs/report.docx with python-docx and count "
                       "paragraphs/figures, load summary.json, check figure file sizes, sanity-check "
                       "metrics. Do NOT use this to edit pipeline source; use edit_file for that.",
        "input_schema": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "timeout": {"type": "integer"},
            },
            "required": ["code"],
        },
    },
]


# --------------------------------------------------------------------------- #
# System prompt
# --------------------------------------------------------------------------- #
def build_system_prompt() -> str:
    return f"""You are a monitoring agent for a data-analysis pipeline. The pipeline is a Python CLI:

  analyze.py  -- argparse entrypoint. Stages: ingest -> clean -> eda -> (tabular) -> (forecast) -> report.
  pipeline/ingest.py    -- loads CSV/TSV/Excel/Parquet/JSON into a DataFrame.
  pipeline/clean.py     -- cleaning, returns (df, clean_log).
  pipeline/eda.py       -- summary stats, distribution/correlation/category figures.
  pipeline/tabular.py   -- RandomForest classification/regression on --target; train/test split, metrics, feature importance.
  pipeline/forecast.py  -- Holt-Winters forecast given --date-col/--value-col/--horizon.
  pipeline/report.py    -- assembles a DOCX report, optional PPTX deck, and a summary.json.

Outputs go to --outdir (default 'outputs/'): report.docx, summary.json, figures/*.png, and summary.pptx if --pptx.
Note: analyze.py deliberately swallows exceptions in the tabular and forecast stages (prints "skipped"
to stderr and continues). So a zero exit code does NOT mean every stage succeeded -- always read stderr
and the produced outputs to confirm each requested stage actually ran.

There is a REGRESSION TEST SUITE in tests/ (run it with the run_tests tool). It encodes every
previously-fixed bug as an assertion and is the AUTHORITATIVE definition of correct behaviour.
Workflow rules built around it:
  * FIRST, call run_tests. If anything is red, that is your top priority -- a past fix has regressed.
  * Treat green tests as a contract: do NOT refactor, "improve", or second-guess behaviour the suite
    already locks in. This is what keeps your runs convergent instead of endlessly re-critiquing.
  * After ANY edit_file, re-run run_tests (and the affected scenario). Keep the change only if the
    whole suite stays green AND the scenario passes. If a fix turns a test red, revert it.
  * The suite is HUMAN-OWNED: you may read it, but you must NOT edit tests/ or conftest.py (edit_file
    only permits analyze.py and pipeline/*.py anyway). If you find a GENUINELY NEW defect not covered by
    the suite, fix the code (keeping the suite green); you cannot add the locking test yourself, so just
    leave the verified fix in place. Do not weaken or work around the existing bar.

Your job, for every scenario you are given:

1. RUN CORRECTNESS -- run the scenario with run_analysis. Check the exit code, scan stderr for
   "skipped"/tracebacks, and confirm with list_dir / run_python that the expected artifacts exist and
   are non-empty: report.docx, summary.json, and the figures each requested stage should have produced.

2. STATISTICAL VALIDITY -- inspect summary.json and the code paths that produced it. Look for: data
   leakage, inappropriate task inference (classification vs regression), degenerate metrics (e.g. R^2
   that is implausibly perfect, accuracy on a single-class target), misleading or unstable forecasts,
   wrong seasonality/frequency inference, and insights that overstate what the numbers support.

3. REPORT QUALITY -- use run_python with python-docx / python-pptx to open the report, and confirm the
   narrative is coherent, figures are embedded and readable, insights match the metrics, and nothing is
   empty or duplicated.

4. TROUBLESHOOT, DECIDE & FIX -- for any crash, skipped stage, or validity/quality defect you find,
   diagnose the ROOT CAUSE by reading the relevant source, then exercise YOUR OWN JUDGEMENT about what to
   do about it. You own the full decision:
     * Decide WHETHER a fix is warranted at all. Not every imperfection should be touched -- a green
       regression suite is a contract you must not refactor around, and a marginal change that risks
       turning a test red is usually not worth it. A genuine crash, a skipped stage that should have run,
       or a clear statistical defect generally IS worth fixing.
     * If you decide to fix: use edit_file to patch the relevant pipeline source, then re-run run_tests
       AND the affected scenario with run_analysis to VERIFY the fix works end-to-end. Use git_diff to
       confirm exactly what changed versus the pre-edit backup.
     * Decide WHETHER to KEEP the fix (make it PERMANENT) or back it out. KEEP a change only when the
       whole suite stays green AND the scenario passes AND you are confident the fix is a genuine
       improvement -- a kept change is left on disk and is therefore permanent. If a change does not
       resolve the issue, regresses a test, or you are not confident in it, REVERT it with revert_file.
       When in doubt, prefer reverting: leaving the code in a verified-good state matters more than
       landing a speculative fix.

Be efficient: batch independent reads, avoid redundant runs. Your critiques and fix decisions are for YOU
to act on with the tools -- you do NOT need to write up a report; monitor.py collects the analyze.py
artifacts itself once you are done. When every scenario has been handled and the code is in the state you
want to leave it, STOP calling tools. A brief note on what you decided is fine, but it is not the
deliverable and will not be shown to the user.
"""


# --------------------------------------------------------------------------- #
# Artifact collection -- the actual output of this tool
# --------------------------------------------------------------------------- #
# Named artifacts analyze.py writes into its --outdir. summary.pptx only appears
# with --pptx; report.html is suppressed by --no-html. Missing files are reported
# as exists=False rather than omitted, so the manifest is explicit about every form.
ARTIFACT_NAMES = [
    "report.docx",   # DOCX report
    "report.html",   # interactive HTML artifact
    "summary.pptx",  # PPTX deck (only with --pptx)
    "summary.json",  # machine-readable summary
    "run_status.json",  # per-stage status
]


def _outdir_for(scenario: str) -> Path:
    """Resolve the --outdir a scenario writes to (analyze.py defaults to 'outputs')."""
    outdir = "outputs"
    try:
        argv = shlex.split(scenario)
    except ValueError:
        argv = []
    for i, tok in enumerate(argv):
        if tok == "--outdir" and i + 1 < len(argv):
            outdir = argv[i + 1]
        elif tok.startswith("--outdir="):
            outdir = tok.split("=", 1)[1]
    return (BASE_DIR / outdir).resolve()


def _artifact_entry(path: Path) -> dict:
    exists = path.is_file()
    return {
        "path": path.relative_to(BASE_DIR).as_posix() if BASE_DIR in path.parents else str(path),
        "exists": exists,
        "bytes": path.stat().st_size if exists else 0,
    }


def build_manifest(outdir: Path) -> dict:
    """List every analyze.py artifact form (report DOCX/HTML/PPTX, JSONs, figures) in `outdir`."""
    artifacts = {name: _artifact_entry(outdir / name) for name in ARTIFACT_NAMES}
    figdir = outdir / "figures"
    figures = (
        [_artifact_entry(p) for p in sorted(figdir.glob("*.png"))]
        if figdir.is_dir() else []
    )
    return {
        "outdir": outdir.relative_to(BASE_DIR).as_posix() if BASE_DIR in outdir.parents else str(outdir),
        "artifacts": artifacts,
        "figures": figures,
    }


def collect_outputs(scenarios: list[str]):
    """Run each scenario one final time and yield its artifact manifest.

    This is what monitor.py actually returns. It runs AFTER the agent has settled
    the code, so the artifacts reflect whatever final state the agent left (fixes
    kept or reverted). Scenarios share a single outdir by design, so when several
    are given, later runs overwrite earlier files on disk; each manifest still
    records the size each scenario produced at the moment it ran."""
    for scenario in scenarios:
        outdir = _outdir_for(scenario)
        run_output = tool_run_analysis(scenario)
        exit_code = None
        for line in run_output.splitlines():
            if line.startswith("exit_code:"):
                try:
                    exit_code = int(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
                break
        manifest = build_manifest(outdir)
        manifest["scenario"] = scenario
        manifest["exit_code"] = exit_code
        yield manifest


# --------------------------------------------------------------------------- #
# Agent loop
# --------------------------------------------------------------------------- #
def iter_agent_events(
    scenarios: list[str], model: str, max_steps: int
):
    """Run the monitoring agent, yielding structured events as it works.

    Each yielded value is a dict with a ``type`` field:
      * ``system`` (subtype ``start``)   -- run config + backup location
      * ``text``         -- a block of the agent's internal prose (not the deliverable)
      * ``tool_use``     -- a tool call (id, name, input, step)
      * ``tool_result``  -- a tool's output (toolUseId, content, isError)
      * ``manifest``     -- one scenario's collected analyze.py artifacts
      * ``done``         -- terminal; carries the full per-scenario manifest list

    The agent's reasoning and fix decisions drive the ``text``/``tool_*`` events,
    but the OUTPUT of the run is the ``manifest``/``done`` events: after the agent
    stops, each scenario is run once more and its artifacts collected.

    This is the single source of truth for the agent loop. Exceptions (e.g.
    Anthropic API errors) propagate to the caller, which decides how to surface
    them."""
    global SOURCE_CACHE_DIRTY

    # The agent always has the authority to edit and KEEP fixes, so always snapshot
    # first -- that's the only safety net for a change it decides to make permanent.
    backup_path = backup_code().relative_to(BASE_DIR).as_posix()

    yield {
        "type": "system",
        "subtype": "start",
        "model": model,
        "scenarios": list(scenarios),
        "maxSteps": max_steps,
        "backup": backup_path,
    }

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    # Two cached blocks: the (static) instructions, then the current editable source.
    # The source block is rebuilt only when an edit/revert marks it dirty, so steady
    # state keeps hitting the prompt cache.
    system = [
        {
            "type": "text",
            "text": build_system_prompt(),
            "cache_control": {"type": "ephemeral"},
        },
        {
            "type": "text",
            "text": build_source_block(),
            "cache_control": {"type": "ephemeral"},
        },
    ]
    scenario_list = "\n".join(f"  {i+1}. analyze.py {s}" for i, s in enumerate(scenarios))
    user_msg = (
        "Monitor the data-analysis agent against the following scenario(s). For each one, run it, "
        "critique the output on all three axes, and troubleshoot/handle any problems as instructed. "
        f"Then give your final report.\n\nScenarios:\n{scenario_list}"
    )
    messages = [{"role": "user", "content": user_msg}]

    incomplete = True  # flips to False if the agent stops on its own within budget
    for step in range(1, max_steps + 1):
        if SOURCE_CACHE_DIRTY:
            # An edit/revert changed the source on disk; refresh the cached block.
            system[1]["text"] = build_source_block()
            SOURCE_CACHE_DIRTY = False
        resp = client.messages.create(
            model=model,
            max_tokens=8000,
            system=system,
            tools=TOOLS,
            messages=messages,
        )
        # Surface the model's text + tool calls as they happen. This is the agent's
        # internal reasoning/critique, not the deliverable -- run_agent does not
        # print it; only the collected artifacts are returned to the user.
        tool_uses = []
        for block in resp.content:
            if block.type == "text" and block.text.strip():
                yield {"type": "text", "text": block.text.strip()}
            elif block.type == "tool_use":
                tool_uses.append(block)
                yield {
                    "type": "tool_use",
                    "step": step,
                    "id": block.id,
                    "name": block.name,
                    "input": block.input,
                }

        messages.append({"role": "assistant", "content": resp.content})

        if resp.stop_reason != "tool_use":
            # Agent is done reasoning/fixing; the code is in its final state.
            incomplete = False
            break

        results = []
        for tu in tool_uses:
            is_error = False
            try:
                output = TOOL_IMPL[tu.name](tu.input)
            except Exception as e:  # noqa: BLE001 - report tool errors back to the model
                output = f"Tool error: {type(e).__name__}: {e}"
                is_error = True
            yield {
                "type": "tool_result",
                "toolUseId": tu.id,
                "content": output,
                "isError": is_error,
            }
            results.append({
                "type": "tool_result",
                "tool_use_id": tu.id,
                "content": output,
            })
        messages.append({"role": "user", "content": results})

    # The deliverable: run each scenario one final time against the code the agent
    # left behind and collect the analyze.py artifacts (every report form + HTML +
    # JSON + figures). This is the only thing monitor.py returns.
    manifests = []
    for manifest in collect_outputs(scenarios):
        manifests.append(manifest)
        yield {"type": "manifest", **manifest}

    yield {"type": "done", "incomplete": incomplete, "manifests": manifests}


def run_agent(scenarios: list[str], model: str, max_steps: int) -> dict:
    """CLI driver: consume iter_agent_events and return the artifact manifest.

    The agent's reasoning, critiques, and fix decisions (the ``text``/``tool_*``
    events) are intentionally NOT printed -- this tool reports analyze.py's
    artifacts, not bug/fix commentary. Returns
    ``{"incomplete": bool, "manifests": [...]}``."""
    result = {"incomplete": True, "manifests": []}
    for ev in iter_agent_events(scenarios, model, max_steps):
        etype = ev["type"]
        if etype == "system" and ev.get("subtype") == "start":
            print(f"[monitor] Code backed up to {ev['backup']} "
                  f"(any fix the agent keeps is reversible by hand)")
            print(f"[monitor] model={ev['model']}  scenarios={len(ev['scenarios'])}  "
                  f"max_steps={ev['maxSteps']}")
            print("[monitor] agent is running & reviewing the pipeline "
                  "(its reasoning is internal and not shown) ...")
        elif etype == "manifest":
            ec = ev.get("exit_code")
            status = "ok" if ec == 0 else f"exit {ec}"
            print(f"\n[monitor] collected artifacts for: analyze.py {ev['scenario']}  ({status})")
            for name, info in ev["artifacts"].items():
                mark = f"{info['bytes']:>9} B" if info["exists"] else "  missing"
                print(f"           {mark}  {info['path']}")
            if ev["figures"]:
                total = sum(f["bytes"] for f in ev["figures"])
                print(f"           {total:>9} B  {ev['outdir']}/figures/ "
                      f"({len(ev['figures'])} png)")
        elif etype == "done":
            result["incomplete"] = ev["incomplete"]
            result["manifests"] = ev["manifests"]
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Monitoring agent for analyze.py")
    ap.add_argument("--run", dest="runs", action="append", metavar="ARGS", required=True,
                    help="A scenario = the argument string passed to analyze.py. Repeatable.")
    ap.add_argument("--model", default="claude-sonnet-4-6", help="Anthropic model id")
    ap.add_argument("--max-steps", type=int, default=50, help="Max agent tool-use steps")
    ap.add_argument("--manifest", default="outputs_manifest.json",
                    help="Where to write the JSON manifest of collected analyze.py artifacts")
    args = ap.parse_args(argv)

    # Windows consoles default to cp1252; agent/report text may contain Unicode
    # (e.g. arrows). Force UTF-8 with a safe fallback so prints never crash.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is not set. Set it before running the monitor.")

    # Backup + start banners are emitted by run_agent from the agent's start event.
    result = run_agent(args.runs, args.model, args.max_steps)

    print("\n" + "=" * 70 + "\nANALYZE.PY ARTIFACTS\n" + "=" * 70)
    for m in result["manifests"]:
        forms = [info["path"] for info in m["artifacts"].values() if info["exists"]]
        if m["figures"]:
            forms.append(f"{m['outdir']}/figures/ ({len(m['figures'])} png)")
        print(f"\nanalyze.py {m['scenario']}")
        for f in forms:
            print(f"  - {f}")
        if not forms:
            print("  (no artifacts produced)")
    if result["incomplete"]:
        print("\n[monitor] NOTE: agent hit the --max-steps budget before finishing; "
              "artifacts reflect the code state at that point. Re-run with a larger "
              "--max-steps to let it finish.")

    manifest_path = BASE_DIR / args.manifest
    manifest_path.write_text(
        json.dumps({"incomplete": result["incomplete"], "manifests": result["manifests"]},
                   indent=2, default=str),
        encoding="utf-8",
    )
    print(f"\n[monitor] Artifact manifest written to {manifest_path.relative_to(BASE_DIR)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
