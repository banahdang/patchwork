#!/usr/bin/env bash
# Shared by push_sessions.sh / pull_results.sh (sourced).
# shellcheck disable=SC2034
ENV_FILE="${VERDA_ENV:-$HOME/Claude/PATCHWORK_data/admin/verda.env}"
if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: $ENV_FILE not found. Copy verda.env.example there and fill in VERDA_HOST." >&2
  exit 1
fi
# shellcheck source=/dev/null
source "$ENV_FILE"
: "${VERDA_HOST:?set VERDA_HOST in $ENV_FILE}"
VERDA_USER="${VERDA_USER:-root}"
VERDA_KEY="${VERDA_KEY:-$HOME/.ssh/verda_ed25519}"
PATCHWORK_DATA="${PATCHWORK_DATA:-$HOME/Claude/PATCHWORK_data}"
REMOTE_PW="${REMOTE_PW:-pw}"
SSH_CMD="ssh -i $VERDA_KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
REMOTE="$VERDA_USER@$VERDA_HOST"

# Repo root (this file is <repo>/recon/eval/server/mac/_common.sh) and the Python that has the recon requirements
# (the venv made by mac_blur_setup.sh; falls back to python3).
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
if [ -z "${PW_PY:-}" ]; then
  if [ -x "$HOME/.patchwork-venv/bin/python" ]; then PW_PY="$HOME/.patchwork-venv/bin/python"; else PW_PY="python3"; fi
fi
