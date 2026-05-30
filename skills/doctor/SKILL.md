---
name: doctor
description: >-
  Diagnose why the data-analysis-agent plugin is not working. Runs a health
  check that verifies the Python virtualenv built by the SessionStart hook,
  confirms every dependency is installed, runs a live pipeline smoke test, and
  surfaces the bootstrap log. Use this whenever the analyze/explore/review
  skills report "the environment is not ready", a run fails with import or
  interpreter errors, or the user asks to "check the setup", "why isn't this
  working", "run diagnostics", or "doctor". Always safe to run.
---

# Doctor: health check the plugin environment

Almost every "it doesn't work on my machine" report for this plugin traces back
to the SessionStart bootstrap (`scripts/bootstrap_env.sh`) not having finished
building the per-user virtualenv and installing dependencies. This skill runs
`scripts/doctor.py`, which checks exactly that and prints a pass/warn/fail
checklist with the fix for each problem.

## Running it

Prefer the plugin venv interpreter, because only it can verify the installed
dependencies and run the smoke test. But the whole point of this skill is that
it must still help when the venv is missing — so fall back to the system
interpreter, which reports *why* the bootstrap could not build the venv.

```bash
VPY="${CLAUDE_PLUGIN_DATA}/venv/bin/python"
[ -x "$VPY" ] || VPY="${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe"
if [ ! -x "$VPY" ]; then
  VPY="$(command -v python3 || command -v python)"
fi
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/doctor.py"
```

The script exits `0` when there are no hard failures and `1` when at least one
check failed, so you can branch on the exit code. For a machine-readable report,
add `--json`:

```bash
"$VPY" "${CLAUDE_PLUGIN_ROOT}/scripts/doctor.py" --json
```

## What it checks

1. Plugin environment variables (`CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`).
2. Python interpreter version (needs >= 3.10).
3. The data directory is writable (the venv cannot be built otherwise).
4. The plugin virtualenv exists.
5. The dependency stamp is in sync with `requirements.txt` (detects stale deps
   after an update).
6. Every core dependency imports, with versions; optional `/review-pipeline`
   deps are reported as warnings.
7. A live pipeline smoke test (currency→numeric coercion) — confirms the engine
   actually runs under whatever pandas version is installed.
8. The tail of the bootstrap log (`${CLAUDE_PLUGIN_DATA}/bootstrap.log`).

## Reporting back to the user

Summarise in prose, leading with the overall verdict (ready / warnings / failed).
If anything failed, state the failing check and the fix the script printed — most
commonly: start a fresh Claude Code session so the SessionStart hook can finish,
or run `"${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap_env.sh"` manually and check
`${CLAUDE_PLUGIN_DATA}/pip-install.log` for the full pip output. Do not paste the
whole JSON; point the user to the log paths if they want detail.
