# Data Analysis Agent

A Claude Code plugin that turns a raw dataset into a decision-ready report. Point it at a CSV, Excel, Parquet, or JSON file and it cleans the data, runs exploratory analysis, optionally builds a prediction model and a time-series forecast, and writes the whole thing up as a polished DOCX report with optional HTML and PowerPoint versions. The work that normally takes an analyst a morning happens in one command.

## What you actually get

The output is the product. Every run produces a written report with an executive summary, a ranked list of findings sorted by importance, recommended actions, and the figures to back them up, plus machine-readable `summary.json` and `run_status.json` files if you want to pipe the results somewhere else. You hand it messy data and you get back something you could put in front of a manager or a client.

There are three ways to use it, and you pick the one that matches how you want to ask the question.

The first is plain English. The `/explore` skill reads a request like "find the correlation between customer location and monthly spend" or "build a dashboard of past performance and sales projections for Product X," looks at the shape of your data, decides whether the right answer is a full report, a single focused number, a forecast, or a segmented view, states the assumptions it is making, and then runs the right tool. This is the default entry point when you would rather describe what you want than learn a set of flags.

The second is the full pipeline directly. The `/analyze` skill runs all nine stages on a dataset and writes the report. It supports filtering with `--filter "col==val"` and segmenting with `--segment <col>` so you can slice the analysis without building temporary files first, and `--dashboard` produces a separate multi-panel HTML dashboard with KPI tiles and embedded charts.

The third is for hardening the pipeline itself rather than analyzing your data. The `/review-pipeline` skill and the `pipeline-reviewer` agent both run the analysis against test scenarios, critique each run for correctness and statistical validity, and apply or revert their own code fixes against a regression suite before keeping them. Use the agent if your project is a git repo, since it runs in a worktree and lands kept fixes on a branch. Use the skill otherwise.

## Why it is worth running

It runs locally and it does not spend your Claude tokens. The `/explore` and `/analyze` paths execute Python on your machine through a self-contained environment the plugin sets up on first launch, so the heavy analytical work costs you nothing in API usage. The only path that needs an Anthropic API key is the optional `/review-pipeline` skill, because that is the one running an autonomous agent that critiques and rewrites code.

It also ships ready to run. The pipeline engine, two sample datasets, and a regression test suite all come bundled, so both the analysis and the review paths work out of the box with nothing for you to supply.

## Install

This is free for personal and noncommercial use. See the license section below before using it at work.

Add the marketplace and install the plugin:

```bash
claude plugin marketplace add JReimer09/JR-Analytics
claude plugin install data-analysis-agent@JR-Analytics
```

To load it locally during development without publishing:

```bash
claude --plugin-dir /path/to/data-analysis-agent
claude plugin validate /path/to/data-analysis-agent --strict
```

The first time you start a session, a setup hook builds a Python environment and installs the dependencies. This is the one fragile moment in the plugin's lifecycle, so if anything goes wrong it is almost always here. If a skill tells you the environment is not ready, start a fresh Claude Code session and let the setup finish, then run `/doctor` (see [Troubleshooting](#troubleshooting)) to confirm everything is in place.

## Quick start

Drop a dataset in your project and ask in plain English:

```
build a report on sales.csv and forecast revenue for the next 12 months
```

Or call the pipeline directly:

```bash
analyze.py --data sales.csv --target churned
analyze.py --data sales.csv --date-col month --value-col revenue --horizon 12
analyze.py --data data.xlsx --target price --task regression --pptx
```

## Requirements

Python 3.10 or newer with the packages listed in `scripts/requirements.txt`, which the setup hook installs for you. The pipeline is tested against both pandas 2 and pandas 3, so there is no version pin to work around. The `/review-pipeline` skill additionally needs an Anthropic API key, which you set through `/plugin` for this plugin. The `pipeline-reviewer` agent needs your project to be a git repository.

## Troubleshooting

Everything in this plugin runs through one Python virtualenv that a `SessionStart`
hook builds the first time you open a session. That build is the single point of
failure: if a skill says the environment is not ready, or a run dies with an
import or interpreter error, the bootstrap almost certainly did not finish.

The first move is always the same — run the health check:

```
/doctor
```

It verifies the interpreter version, that the venv exists, that every dependency
imports, runs a live pipeline smoke test, and prints the tail of the setup log.
Each failing check comes with its fix. You can also run it directly:

```bash
"${CLAUDE_PLUGIN_DATA}/venv/bin/python" "${CLAUDE_PLUGIN_ROOT}/scripts/doctor.py"
# or, if the venv was never built, with any Python 3 to learn why:
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/doctor.py"
```

The common failure modes and what they mean:

- **"The environment is not ready" / the venv is missing.** The hook has not run
  or has not finished. Start a fresh Claude Code session and let it complete, or
  run `"${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap_env.sh"` manually.
- **Dependency install failed.** Usually a network issue reaching PyPI, or a
  package that has no wheel for your platform. The full pip output is in
  `${CLAUDE_PLUGIN_DATA}/pip-install.log`; the bootstrap drops its stamp on
  failure so the next session retries automatically.
- **`venv` creation failed on Debian/Ubuntu.** The system `python3-venv` package
  is missing — install it (`apt install python3-venv`) and start a fresh session.
- **Old Python.** The pipeline needs Python 3.10+. The bootstrap warns in
  `${CLAUDE_PLUGIN_DATA}/bootstrap.log` when the interpreter is older.
- **Stale dependencies after an update.** `/doctor` flags when the installed
  packages no longer match `requirements.txt`; a fresh session reinstalls them.

The bootstrap is deliberately non-fatal — it never blocks your session — so its
diagnostics live in `${CLAUDE_PLUGIN_DATA}/bootstrap.log` and
`${CLAUDE_PLUGIN_DATA}/pip-install.log` rather than interrupting you.

## Security

The plugin runs Python on your machine, builds a local environment from PyPI,
and (only on the `/review-pipeline` path) runs an autonomous agent that edits and
executes code. What that means for your data, your API key, and your system — and
how to report a vulnerability — is documented in [SECURITY.md](./SECURITY.md).

## License and commercial use

This plugin is released under the PolyForm Noncommercial License 1.0.0. You are free to use, study, modify, and share it for any noncommercial purpose, including personal projects, study, and research. Charitable organizations, educational institutions, and government bodies count as noncommercial.

Using it inside a business, for paid client work, or in any revenue-generating setting requires a separate commercial license. If that describes your situation, get in touch at jreimer029@gmail.com and we can sort out terms. The full license text is in the [LICENSE](./LICENSE) file.

## Author

Built by Josh Reimer. Issues and feature requests are welcome through the repository.
