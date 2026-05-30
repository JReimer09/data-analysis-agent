#!/usr/bin/env bash
# Bootstrap a Python virtualenv for the data-analysis-agent plugin.
#
# Runs on SessionStart. The venv lives in ${CLAUDE_PLUGIN_DATA} (persists across
# plugin updates), NOT in ${CLAUDE_PLUGIN_ROOT} (read-only cache, wiped on update).
# We only (re)install when requirements.txt differs from the copy we stored last
# time, so steady-state session startup is a couple of cheap file checks.
#
# This script is intentionally non-fatal: a failure here must NOT block the
# Claude Code session (it always exits 0). But silence is where "it doesn't work
# on my machine" support tickets come from, so every run appends a timestamped,
# human-readable record to ${CLAUDE_PLUGIN_DATA}/bootstrap.log and the full pip
# output to ${CLAUDE_PLUGIN_DATA}/pip-install.log. If a skill reports the env is
# not ready, those logs -- and scripts/doctor.py -- explain why.
set -u

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT not set}"
DATA_DIR="${CLAUDE_PLUGIN_DATA:?CLAUDE_PLUGIN_DATA not set}"
VENV="${DATA_DIR}/venv"
REQ_SRC="${PLUGIN_ROOT}/scripts/requirements.txt"
REQ_STAMP="${DATA_DIR}/requirements.txt"
LOG="${DATA_DIR}/bootstrap.log"
PIP_LOG="${DATA_DIR}/pip-install.log"
MIN_PY_MINOR=10   # require Python >= 3.10

mkdir -p "${DATA_DIR}" 2>/dev/null || true

# log <message> -- timestamped line to both the log file and stderr (quiet, so
# it does not clutter normal session output, but is visible if something fails).
log() {
  local line
  line="[data-analysis-agent $(date -u '+%Y-%m-%dT%H:%M:%SZ')] $*"
  printf '%s\n' "${line}" >>"${LOG}" 2>/dev/null || true
  printf '%s\n' "${line}" >&2
}

log "bootstrap start (root=${PLUGIN_ROOT})"

# Confirm we can write to the data dir; without it nothing else can succeed.
if ! ( : >"${DATA_DIR}/.bootstrap_write_probe" ) 2>/dev/null; then
  log "ERROR: data dir ${DATA_DIR} is not writable; cannot build venv. Check permissions/disk space."
  exit 0
fi
rm -f "${DATA_DIR}/.bootstrap_write_probe" 2>/dev/null || true

# Pick a Python interpreter.
PYBIN="$(command -v python3 || command -v python || true)"
if [ -z "${PYBIN}" ]; then
  log "ERROR: python3 not found on PATH; skipping env bootstrap. Install Python >= 3.${MIN_PY_MINOR}."
  exit 0
fi

# Warn (do not block) on an old interpreter -- the venv inherits this version.
PY_MINOR="$(${PYBIN} -c 'import sys; print(sys.version_info[1])' 2>/dev/null || echo 0)"
PY_MAJOR="$(${PYBIN} -c 'import sys; print(sys.version_info[0])' 2>/dev/null || echo 0)"
log "using interpreter ${PYBIN} (Python ${PY_MAJOR}.${PY_MINOR})"
if [ "${PY_MAJOR}" -lt 3 ] || { [ "${PY_MAJOR}" -eq 3 ] && [ "${PY_MINOR}" -lt "${MIN_PY_MINOR}" ]; }; then
  log "WARNING: Python ${PY_MAJOR}.${PY_MINOR} is older than the recommended 3.${MIN_PY_MINOR}; some deps may fail to install."
fi

# Create the venv once.
if [ ! -x "${VENV}/bin/python" ] && [ ! -x "${VENV}/Scripts/python.exe" ]; then
  log "creating venv at ${VENV} ..."
  if ! "${PYBIN}" -m venv "${VENV}" 2>>"${LOG}"; then
    log "ERROR: venv creation failed. On Debian/Ubuntu this usually means the 'python3-venv' package is missing (apt install python3-venv)."
    exit 0
  fi
fi

# Resolve the venv python across OSes.
if [ -x "${VENV}/bin/python" ]; then
  VPY="${VENV}/bin/python"
else
  VPY="${VENV}/Scripts/python.exe"
fi

# Install/refresh deps only when requirements.txt changed since last install.
if ! diff -q "${REQ_SRC}" "${REQ_STAMP}" >/dev/null 2>&1; then
  log "installing/updating Python dependencies (full output in ${PIP_LOG}) ..."
  echo "=== pip install run $(date -u '+%Y-%m-%dT%H:%M:%SZ') ===" >>"${PIP_LOG}" 2>&1
  if "${VPY}" -m pip install --upgrade pip >>"${PIP_LOG}" 2>&1 \
     && "${VPY}" -m pip install -r "${REQ_SRC}" >>"${PIP_LOG}" 2>&1; then
    cp "${REQ_SRC}" "${REQ_STAMP}"
    log "dependencies ready."
  else
    # Drop the stamp so the next session retries the install.
    rm -f "${REQ_STAMP}"
    log "ERROR: dependency install failed; will retry next session. See ${PIP_LOG} for the full pip output, or run scripts/doctor.py."
    exit 0
  fi
else
  log "dependencies already in sync; nothing to install."
fi

log "bootstrap complete."
exit 0
