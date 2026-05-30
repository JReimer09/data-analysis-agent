# Security Policy

This document explains what the Data Analysis Agent does to your machine and
your data, what its trust boundaries are, and how to report a vulnerability. It
is worth reading before you run the plugin on sensitive data or inside an
organisation.

## Supported versions

Security fixes are applied to the latest released version. There is no long-term
support branch for older versions; please update to the latest release before
reporting an issue.

| Version | Supported |
| --- | --- |
| Latest release | Yes |
| Older releases | No — please update |

## Reporting a vulnerability

Please report security issues privately rather than opening a public issue.
Email **jreimer029@gmail.com** with:

- a description of the issue and why you believe it is a security problem,
- the plugin version and your OS and Python version,
- steps to reproduce, and a proof of concept if you have one,
- the impact you think it has.

Please give a reasonable amount of time for a fix before any public disclosure.
You will get an acknowledgement that the report was received, and an update once
the issue has been assessed. There is no bug-bounty program.

## What the plugin does to your system

Understanding this is the core of the trust model, because the plugin runs code
on your machine rather than in a sandbox.

**It builds and uses a local Python environment.** On the first session after
install, a `SessionStart` hook runs `scripts/bootstrap_env.sh`, which creates a
Python virtualenv under your plugin data directory (`${CLAUDE_PLUGIN_DATA}/venv`)
and installs the packages listed in `scripts/requirements.txt` from PyPI using
`pip`. This is the only step that reaches the network during normal use, and it
only runs when `requirements.txt` changes. The full pip output is written to
`${CLAUDE_PLUGIN_DATA}/pip-install.log` and a timestamped summary to
`${CLAUDE_PLUGIN_DATA}/bootstrap.log` so the install is auditable rather than
silent. The venv lives in the writable data directory, never in the read-only
plugin cache, so plugin updates do not require re-running arbitrary code from a
fresh download to keep working.

**It runs Python that reads your data and writes reports.** The `/analyze` and
`/explore` skills execute `analyze.py` (and `ask.py`) in the venv against the
dataset you point them at, and write the report and figures into your project's
output directory. This analytical work happens entirely on your machine. The
analyze and explore paths do **not** transmit your data to Anthropic or anyone
else, and they do **not** consume Claude API tokens.

**The `/review-pipeline` path is different and more privileged.** The
`/review-pipeline` skill and the `pipeline-reviewer` agent run an autonomous,
SDK-based agent that reads, executes, critiques, and rewrites the plugin's own
pipeline code, then runs the test suite to decide whether to keep or revert each
change. This path:

- requires an Anthropic API key and therefore sends prompts (including pipeline
  code and test output) to the Anthropic API, which consumes tokens;
- modifies source files autonomously. The agent variant runs in a git worktree
  and lands kept changes on a branch, which is why it requires your project to
  be a git repository — use the agent rather than the skill when you want that
  isolation. Review the resulting branch/diff before merging, exactly as you
  would review code from any other contributor.

Treat `/review-pipeline` as you would any tool that edits and runs code on your
behalf. Do not run it against a tree containing changes you are not willing to
have an automated agent execute.

## API key handling

The Anthropic API key is declared in `plugin.json` as a `sensitive`,
non-required user config value. It is needed only for `/review-pipeline`; the
analyze and explore paths never read it. Set it through Claude Code's `/plugin`
configuration rather than hard-coding it anywhere. The key is not written to the
bootstrap or pip logs, and it is not stored by the plugin's own scripts. As with
any API credential, anyone who can read your shell environment or Claude Code
config can read the key, so manage it with the same care as any other secret.

## Data handling

Your datasets and the generated reports stay on your machine. The pipeline reads
the file you supply (CSV/TSV/Excel/Parquet/JSON), writes `report.docx` and
optional HTML/PPTX plus `summary.json`/`run_status.json` into your chosen output
directory, and caches nothing about your data outside that directory. The HTML
report and dashboard embed figures as base64 inside the file, so a generated
report is self-contained and can itself contain your data — share generated
reports with the same care you would share the underlying dataset. The only path
that sends any content off your machine is `/review-pipeline`, and what it sends
is pipeline code and test output, not your dataset.

## Dependencies and supply chain

Runtime dependencies are installed from PyPI at their latest compatible versions
(see `scripts/requirements.txt`). The pipeline is tested against both pandas 2
and pandas 3, so pandas is no longer pinned to a single major; the remaining
packages are unpinned to pick up upstream security fixes. Because dependencies
are resolved at install time, you can audit exactly what was installed in
`${CLAUDE_PLUGIN_DATA}/pip-install.log`, and you can re-run the health check
(`scripts/doctor.py`, or the `/doctor` skill) to list the installed versions at
any time. If you need reproducible, pinned builds for a regulated environment,
pin the versions in your own fork of `requirements.txt`.

## Verifying your install

Run the `/doctor` skill (or `scripts/doctor.py` directly) at any time. It
confirms the interpreter version, that the venv exists, that every dependency
imports, runs a live pipeline smoke test, and prints the tail of the bootstrap
log — which is also the fastest way to confirm nothing unexpected ran during
setup.

## Scope

This policy covers the plugin's own code (the scripts, skills, hooks, and agent
definition in this repository). It does not cover vulnerabilities in third-party
dependencies (report those upstream), in Claude Code itself (report those to
Anthropic), or in Python or your operating system.
