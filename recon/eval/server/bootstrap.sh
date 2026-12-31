#!/usr/bin/env bash
# One-time setup of a fresh Verda GPU instance (Ubuntu + NVIDIA driver/CUDA image) for the P0 harness.
#
#   bash bootstrap.sh            # phase 1: MapAnything, DA3, VGGT, pi3, gsplat baselines, SfM, metrics
#   bash bootstrap.sh --phase2   # + AnySplat (separate env, torch 2.2 / cu121, builds pytorch3d: slow)
#   bash bootstrap.sh --no-weights --no-selftest
#   PW_BOOT_ENVS=ff bash bootstrap.sh   # T-016b: only the ff env (MapAnything, VGGT, pi3, gsplat); default "ff da3"
#
# Safe to re-run: finished steps are skipped. Log: $PW_DATA/bootstrap.log.
# The private repo is cloned with a read-only deploy key (preferred) or a read-only token
# in PATCHWORK_GIT_TOKEN (used once, never written to disk). PW_SKIP_GIT=1 (Hugging Face Jobs, T-013):
# the code is already unpacked at $PW_REPO from a bundle; no clone, pull or deploy key.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/config.sh
source "$HERE/config.sh"

PHASE2=0
WEIGHTS=1
SELFTEST=1
for arg in "$@"; do
  case "$arg" in
    --phase2) PHASE2=1 ;;
    --no-weights) WEIGHTS=0 ;;
    --no-selftest) SELFTEST=0 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) die "unknown option $arg" ;;
  esac
done

mkdir -p "$PW_HOME" "$PW_EXT" "$PW_VENVS" "$PW_SESSIONS" "$PW_GT" "$PW_REPORTS/_env" "$HF_HOME"
exec > >(tee -a "$PW_DATA/bootstrap.log") 2>&1
log "bootstrap start (phase2=$PHASE2) on $(hostname)"

# ---------------------------------------------------------------- 0. checks
if [ "${PW_IMAGE_BUILD:-0}" = "1" ]; then  # S-001: docker build on a machine without a GPU; TORCH_CUDA_ARCH_LIST says for which GPU to compile
  [ -n "${TORCH_CUDA_ARCH_LIST:-}" ] || die "PW_IMAGE_BUILD=1 needs TORCH_CUDA_ARCH_LIST (L40S: 8.9)"
  command -v nvcc >/dev/null || die "nvcc not found: the base image needs the CUDA compiler"
else
  command -v nvidia-smi >/dev/null || die "nvidia-smi not found: pick an Ubuntu + CUDA image when creating the instance"
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader | tee "$PW_REPORTS/_env/gpu.txt"
fi
FREE_GB=$(df -BG --output=avail "$PW_HOME" | tail -1 | tr -dc '0-9')
if [ "${FREE_GB:-0}" -lt 120 ]; then
  log "WARNING: only ${FREE_GB} GB free under $PW_HOME (recommended >= 150 GB: weights ~25 GB, envs ~30 GB, data)"
fi

# ---------------------------------------------------------------- 1. system packages
if ! command -v tmux >/dev/null || ! command -v rsync >/dev/null || ! dpkg -s build-essential >/dev/null 2>&1; then
  log "apt packages"
  SUDO=""
  [ "$(id -u)" -ne 0 ] && SUDO="sudo"
  $SUDO apt-get update -y
  DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y git rsync tmux build-essential cmake ninja-build pkg-config \
    libgl1 libglib2.0-0 zlib1g-dev curl ca-certificates
fi

# ---------------------------------------------------------------- 2. uv (Python + venvs)
if ! command -v uv >/dev/null; then
  log "install uv"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
command -v uv >/dev/null || die "uv not on PATH"

# ---------------------------------------------------------------- 3. this repository (private)
if [ "${PW_SKIP_GIT:-0}" = "1" ]; then
  # T-013 (Hugging Face Jobs): the code arrives as a tar bundle (tools/open_data/make_bundle.sh); no clone, no deploy key
  [ -d "$PW_REPO/recon/eval" ] || die "PW_SKIP_GIT=1 but no code at $PW_REPO (unpack the bundle first)"
  log "repo from bundle (PW_SKIP_GIT=1): no clone/pull"
  cat "$PW_REPO/BUNDLE_INFO.txt" > "$PW_REPORTS/_env/patchwork_commit.txt" 2>/dev/null || echo "bundle (no BUNDLE_INFO.txt)" > "$PW_REPORTS/_env/patchwork_commit.txt"
elif [ ! -d "$PW_REPO/.git" ]; then
  if [ -n "${PATCHWORK_GIT_TOKEN:-}" ]; then
    log "clone with a read-only token (not stored)"
    git -c "http.extraHeader=Authorization: Basic $(printf 'x-access-token:%s' "$PATCHWORK_GIT_TOKEN" | base64 -w0)" \
      clone "$PATCHWORK_GIT_HTTPS" "$PW_REPO"
  else
    if [ ! -f "$DEPLOY_KEY" ]; then
      ssh-keygen -t ed25519 -N "" -C "patchwork-verda-readonly" -f "$DEPLOY_KEY" >/dev/null
      echo
      echo "=== Add this public key to GitHub: banahdang/patchwork -> Settings -> Deploy keys -> Add deploy key ==="
      echo "=== Title: verda-readonly   [ ] Allow write access  (leave UNCHECKED)                              ==="
      cat "$DEPLOY_KEY.pub"
      echo
      echo "Then run this script again."
      exit 10
    fi
    log "clone with deploy key"
    ssh-keyscan -t ed25519 github.com >> "$HOME/.ssh/known_hosts" 2>/dev/null
    GIT_SSH_COMMAND="ssh -i $DEPLOY_KEY -o IdentitiesOnly=yes" git clone "$PATCHWORK_GIT_SSH" "$PW_REPO"
    git -C "$PW_REPO" config core.sshCommand "ssh -i $DEPLOY_KEY -o IdentitiesOnly=yes"
  fi
else
  log "update repo"
  git -C "$PW_REPO" pull --ff-only || log "WARNING: git pull failed (local changes?) - continuing with the current checkout"
fi
if [ "${PW_SKIP_GIT:-0}" != "1" ]; then git -C "$PW_REPO" rev-parse HEAD > "$PW_REPORTS/_env/patchwork_commit.txt"; fi

# ---------------------------------------------------------------- 4. upstream model repositories
: > "$PW_REPORTS/_env/upstream_commits.txt"
for entry in "${UPSTREAMS[@]}"; do
  read -r name url pin <<< "$entry"
  if [ "$name" = "AnySplat" ] && [ "$PHASE2" -eq 0 ]; then continue; fi
  if [ ! -d "$PW_EXT/$name/.git" ]; then
    log "clone $name"
    git clone --filter=blob:none "$url" "$PW_EXT/$name"
  fi
  if [ -n "$pin" ]; then git -C "$PW_EXT/$name" checkout -q "$pin"; fi
  echo "$name $(git -C "$PW_EXT/$name" rev-parse HEAD) $url" >> "$PW_REPORTS/_env/upstream_commits.txt"
done

# ---------------------------------------------------------------- 5. env "ff": harness + MapAnything + VGGT + pi3 + gsplat + SfM
TORCH_IDX="https://download.pytorch.org/whl/cu124"
if [ ! -x "$PW_VENVS/ff/bin/python" ]; then
  log "env ff (python 3.12, torch 2.5.1 cu124)"
  uv venv --python 3.12 "$PW_VENVS/ff"
fi
FFPIP=(uv pip install --python "$PW_VENVS/ff/bin/python")
if ! "$PW_VENVS/ff/bin/python" -c "import torch, gsplat, mapanything, vggt, pi3, pycolmap, lpips, spz" 2>/dev/null; then
  "${FFPIP[@]}" torch==2.5.1 torchvision==0.20.1 --index-url "$TORCH_IDX"
  "${FFPIP[@]}" -r "$PW_REPO/recon/eval/server/requirements-ff.txt"
  "${FFPIP[@]}" -e "$PW_EXT/map-anything"
  "${FFPIP[@]}" --no-deps -e "$PW_EXT/vggt"
  "${FFPIP[@]}" --no-deps -e "$PW_EXT/Pi3" || echo "$PW_EXT/Pi3" > "$("$PW_VENVS/ff/bin/python" -c 'import site; print(site.getsitepackages()[0])')/pi3_repo.pth"
  # gsplat: source build compiled against the installed torch (needs nvcc from the CUDA image)
  "${FFPIP[@]}" --no-build-isolation "gsplat>=1.4,<2"
  # SPZ: official bindings (MIT) from the pinned clone
  "${FFPIP[@]}" "$PW_EXT/spz"
fi
uv pip freeze --python "$PW_VENVS/ff/bin/python" > "$PW_REPORTS/_env/freeze_ff.txt"

# ---------------------------------------------------------------- 6. env "da3": Depth Anything 3 (numpy<2, xformers)
# T-016b: PW_BOOT_ENVS (default "ff da3") lets a diagnostic job (hf_job_entry.sh DIAG_ONLY=1) skip the da3 env when it
# runs one ff method only. ff is always built (orchestrator, gsplat, metrics).
case " ${PW_BOOT_ENVS:-ff da3} " in *" da3 "*) BOOT_DA3=1 ;; *) BOOT_DA3=0; log "env da3 skipped (PW_BOOT_ENVS=${PW_BOOT_ENVS})" ;; esac
if [ "$BOOT_DA3" -eq 1 ] && [ ! -x "$PW_VENVS/da3/bin/python" ]; then
  log "env da3"
  uv venv --python 3.12 "$PW_VENVS/da3"
fi
DAPIP=(uv pip install --python "$PW_VENVS/da3/bin/python")
# T-016: depth_anything_3.api imports addict (model/da3.py, utils/io/output_processor.py), matplotlib (utils/visualize.py)
# and tqdm at module level, but none of them is in the upstream pyproject/requirements (checked at 3d835ec, 2026-07-27).
# The check imports depth_anything_3.api itself, so a missing undeclared module reinstalls instead of crashing in the run.
DA3_UNDECLARED=(addict matplotlib tqdm)
if [ "$BOOT_DA3" -eq 1 ] && ! "$PW_VENVS/da3/bin/python" -c "import torch, depth_anything_3.api, addict, matplotlib, tqdm, scipy, pynvml" 2>/dev/null; then
  "${DAPIP[@]}" torch==2.5.1 torchvision==0.20.1 xformers==0.0.28.post3 --index-url "$TORCH_IDX"
  "${DAPIP[@]}" -e "$PW_EXT/Depth-Anything-3"
  "${DAPIP[@]}" "${DA3_UNDECLARED[@]}" scipy pillow "laspy[lazrs]" pyproj nvidia-ml-py jsonschema
  "$PW_VENVS/da3/bin/python" -c "import depth_anything_3.api" || { log "da3: depth_anything_3.api still does not import"; exit 1; }
fi
[ "$BOOT_DA3" -eq 1 ] && uv pip freeze --python "$PW_VENVS/da3/bin/python" > "$PW_REPORTS/_env/freeze_da3.txt"

# ---------------------------------------------------------------- 7. env "anysplat" (phase 2)
if [ "$PHASE2" -eq 1 ]; then
  if [ ! -x "$PW_VENVS/anysplat/bin/python" ]; then
    log "env anysplat (python 3.10, torch 2.2.0 cu121) - pytorch3d build takes 10-30 min"
    uv venv --python 3.10 "$PW_VENVS/anysplat"
  fi
  ASPIP=(uv pip install --python "$PW_VENVS/anysplat/bin/python")
  ASPY="$PW_VENVS/anysplat/bin/python"
  # T-017: the check imports the model class the wrapper loads (src.model.model.anysplat pulls torch_scatter, xformers,
  # e3nn, omegaconf, jaxtyping, gsplat, ...), so a missing or undeclared module reinstalls here instead of crashing in the run
  AS_CHECK="import sys; sys.path.insert(0, '$PW_EXT/AnySplat'); import torch, pytorch3d, gsplat, torch_scatter, scipy, pynvml; from src.model.model.anysplat import AnySplat"
  if ! "$ASPY" -c "$AS_CHECK" 2>/dev/null; then
    "${ASPIP[@]}" torch==2.2.0 torchvision==0.17.0 --index-url https://download.pytorch.org/whl/cu121
    # T-017: --no-build-isolation builds pytorch3d (git) and torch_scatter 2.1.2 (PyPI has only the sdist, checked
    # 2026-12-17) inside this venv, and `uv venv` has no setuptools: install the build tools first.
    "${ASPIP[@]}" setuptools wheel ninja
    # build only for the GPU in this machine (L40S = 8.9): much shorter than the default all-arch build
    if [ -z "${TORCH_CUDA_ARCH_LIST:-}" ]; then
      TORCH_CUDA_ARCH_LIST="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ')"
      [ -n "$TORCH_CUDA_ARCH_LIST" ] && export TORCH_CUDA_ARCH_LIST && log "anysplat: TORCH_CUDA_ARCH_LIST=$TORCH_CUDA_ARCH_LIST"
    fi
    FORCE_CUDA=1 MAX_JOBS="${MAX_JOBS:-$(nproc)}" "${ASPIP[@]}" --no-build-isolation -r "$PW_EXT/AnySplat/requirements.txt"
    "${ASPIP[@]}" scipy pillow nvidia-ml-py
    "$ASPY" -c "$AS_CHECK" || { log "anysplat: src.model.model.anysplat still does not import"; exit 1; }
  fi
  uv pip freeze --python "$ASPY" > "$PW_REPORTS/_env/freeze_anysplat.txt"
fi

# ---------------------------------------------------------------- 8. weights (Hugging Face, into $HF_HOME)
if [ "$WEIGHTS" -eq 1 ]; then
  W=("${WEIGHTS_PHASE1[@]}" "${WEIGHTS_OPTIONAL[@]}")
  [ "$PHASE2" -eq 1 ] && W+=("${WEIGHTS_PHASE2[@]}")
  for repo in "${W[@]}"; do
    log "weights $repo"
    "$PW_VENVS/ff/bin/python" - "$repo" <<'PY'
import sys
from huggingface_hub import snapshot_download
p = snapshot_download(sys.argv[1])
print("  ->", p)
PY
  done
  "$PW_VENVS/ff/bin/python" - > "$PW_REPORTS/_env/weights_sha.txt" <<'PY'
import hashlib, os, pathlib
root = pathlib.Path(os.environ["HF_HOME"]) / "hub"
for f in sorted(root.glob("models--*/snapshots/*/*.safetensors")) + sorted(root.glob("models--*/snapshots/*/*.bin")):
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 24), b""):
            h.update(b)
    print(h.hexdigest(), f.relative_to(root))
PY
  # LPIPS AlexNet backbone (torchvision download, once)
  "$PW_VENVS/ff/bin/python" -c "import lpips; lpips.LPIPS(net='alex', version='0.1')" >/dev/null
fi

# ---------------------------------------------------------------- 9. self test
if [ "$SELFTEST" -eq 1 ]; then
  bash "$HERE/selftest_gpu.sh" || log "WARNING: selftest reported problems - see the lines above before running real sessions"
fi

log "bootstrap done. Next: from the Mac run push_sessions.sh, then here: bash $HERE/run_batch.sh"
