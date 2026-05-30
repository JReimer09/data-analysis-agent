---
name: review-pipeline
description: >-
  Autonomously audit and self-fix the data-analysis pipeline. Runs the analysis
  against one or more scenarios, critiques each run for correctness, statistical
  validity, and report quality, and applies/verifies/keeps-or-reverts code fixes
  against a regression suite. Use when the user wants to validate, stress-test,
  debug, or harden the analysis pipeline itself — not to analyze their data.
  Requires an Anthropic API key configured for this plugin.
---

# Review and self-fix the analysis pipeline

This skill runs `monitor.py`, an SDK-based agent that exercises `analyze.py`
against scenarios you give it, critiques the output, and decides on its own
whether to patch `analyze.py` / `pipeline/*.py`, verifying every change against
the `pytest` regression suite before keeping or reverting it.

## Important: the plugin code is read-only

The plugin's own copy of `analyze.py` and `pipeline/` lives in Claude Code's
plugin cache, which is read-only and is wiped roughly seven days after any
plugin update. `monitor.py` edits source **in place** and writes backups next to
it, so it must NEVER be pointed at the cached copy. Instead, stage a writable
working copy inside the user's project and run the monitor there.

## Preconditions

1. **API key.** `monitor.py` needs `ANTHROPIC_API_KEY`. The plugin's
   `userConfig` prompts for it and exports it to subprocesses as
   `CLAUDE_PLUGIN_OPTION_ANTHROPIC_API_KEY`. Map it across before running:

   ```bash
   export ANTHROPIC_API_KEY="${CLAUDE_PLUGIN_OPTION_ANTHROPIC_API_KEY:-$ANTHROPIC_API_KEY}"
   ```

   If it is empty, stop and tell the user to set the key via `/plugin` for this
   plugin (or export `ANTHROPIC_API_KEY`), and do not proceed.

2. **The venv.** Same as the analyze skill:
   ```bash
   VPY="${CLAUDE_PLUGIN_DATA}/venv/bin/python"
   [ -x "$VPY" ] || VPY="${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe"
   ```

3. **A test suite + sample data.** The monitor treats `tests/` (pytest) as the
   authoritative bar and runs scenarios against sample datasets. The plugin ships
   a stub `tests/`; if the user has not supplied a real suite and sample data,
   tell them what is needed and stop — without them the review loop has nothing
   to verify against.

## Stage a writable workspace, then run

```bash
WORK="${CLAUDE_PROJECT_DIR}/.analysis-agent-workspace"
mkdir -p "$WORK"
# Copy the pipeline OUT of the read-only cache into the writable workspace.
cp -R "${CLAUDE_PLUGIN_ROOT}/scripts/." "$WORK/"
cd "$WORK"

"$VPY" monitor.py \
  --run "--data sample_tabular.csv --target churned" \
  --run "--data sample_timeseries.csv --date-col month --value-col revenue --horizon 12"
```

Use the scenarios the user asks for; default to the two bundled sample paths
above. Pass `--model` and `--max-steps` through if the user specifies them
(e.g. `--model claude-opus-4-7 --max-steps 60`).

## What the monitor returns vs. what it does

The monitor's reasoning, critiques, and fix decisions are **internal** and not
printed. Its actual output is an artifact manifest (`outputs_manifest.json` plus
the per-scenario report/JSON/figure paths) reflecting the final code state. It
also snapshots the editable files into `.monitor_backups/<timestamp>/` before any
edit, so kept fixes are reversible by hand.

## Reporting back — surface the changes for review

Because the monitor can KEEP code fixes, do not present a kept change as
finished-and-blessed. After the run:

1. Show whether the run completed or hit its `--max-steps` budget (the manifest's
   `incomplete` flag). If incomplete, suggest re-running with a larger
   `--max-steps`.
2. Diff the workspace against the plugin's shipped source so the user sees
   exactly what the agent changed:
   ```bash
   diff -ru "${CLAUDE_PLUGIN_ROOT}/scripts" "$WORK" \
     --exclude outputs --exclude .monitor_backups --exclude __pycache__ \
     --exclude '*.json' || true
   ```
3. Summarize, per scenario, which artifacts were produced and any stage that was
   skipped or errored.
4. **Do not** copy the workspace changes back over the plugin's cached source.
   If the user wants to adopt a fix permanently, the right path is to update the
   plugin's source repository and bump the version — tell them that rather than
   mutating the cache.
