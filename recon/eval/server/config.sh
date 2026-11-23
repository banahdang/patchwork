#!/usr/bin/env bash
# Shared settings for the GPU server scripts (sourced, not run). Override any value in the environment.
# shellcheck disable=SC2034  # variables are used by the scripts that source this file

PW_HOME="${PW_HOME:-$HOME/pw}"
PW_REPO="${PW_REPO:-$PW_HOME/patchwork}"
PW_EXT="${PW_EXT:-$PW_HOME/ext}"
PW_VENVS="${PW_VENVS:-$PW_HOME/venvs}"
PW_DATA="${PW_DATA:-$PW_HOME/data}"
PW_SESSIONS="${PW_SESSIONS:-$PW_DATA/sessions}"
PW_GT="${PW_GT:-$PW_DATA/gt_lidar}"
PW_REPORTS="${PW_REPORTS:-$PW_DATA/eval_reports}"
export HF_HOME="${HF_HOME:-$PW_HOME/hf}"
export PATCHWORK_VENVS="$PW_VENVS"
export PATCHWORK_PY_FF="$PW_VENVS/ff/bin/python"
export PATCHWORK_PY_DA3="$PW_VENVS/da3/bin/python"
export PATCHWORK_PY_ANYSPLAT="$PW_VENVS/anysplat/bin/python"
export ANYSPLAT_ROOT="$PW_EXT/AnySplat"
export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"

PATCHWORK_GIT_SSH="${PATCHWORK_GIT_SSH:-git@github.com:banahdang/patchwork.git}"
PATCHWORK_GIT_HTTPS="${PATCHWORK_GIT_HTTPS:-https://github.com/banahdang/patchwork.git}"
DEPLOY_KEY="${DEPLOY_KEY:-$HOME/.ssh/patchwork_deploy}"

# Frozen upstream commits (PIN_*), written by freeze_pins.sh after a first run that passed the checklist.
PW_CONFIG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$PW_CONFIG_DIR/pins.env" ]; then
  # shellcheck source=/dev/null
  source "$PW_CONFIG_DIR/pins.env"
fi

# Upstream repositories (commit actually used is written to eval_reports/_env/upstream_commits.txt).
# Set PIN_<NAME>=<commit> to freeze a commit before P0 starts.
UPSTREAMS=(
  "map-anything https://github.com/facebookresearch/map-anything.git ${PIN_MAPANYTHING:-}"
  "vggt https://github.com/facebookresearch/vggt.git ${PIN_VGGT:-}"
  "Pi3 https://github.com/yyfz/Pi3.git ${PIN_PI3:-}"
  "Depth-Anything-3 https://github.com/ByteDance-Seed/Depth-Anything-3.git ${PIN_DA3:-}"
  "AnySplat https://github.com/InternRobotics/AnySplat.git ${PIN_ANYSPLAT:-}"
  "spz https://github.com/nianticlabs/spz.git ${PIN_SPZ:-}"
)

# Hugging Face weights downloaded by bootstrap (phase 1; AnySplat only with --phase2)
WEIGHTS_PHASE1=(facebook/map-anything depth-anything/DA3NESTED-GIANT-LARGE-1.1 facebook/VGGT-1B yyfz233/Pi3)
WEIGHTS_OPTIONAL=(facebook/map-anything-apache)
WEIGHTS_PHASE2=(lhjiang/anysplat)

# Verda on-demand prices (USD/h, verda.com/gpu-instances, read 2026-11-23). Billing: 10-minute increments.
price_for_gpu() {
  case "$1" in
    *L40S*) echo "2.079" ;;
    *A100*80*) echo "2.470" ;;
    *) echo "${VERDA_PRICE_PER_H:-0}" ;;
  esac
}

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
