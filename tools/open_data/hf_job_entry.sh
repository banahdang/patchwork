#!/usr/bin/env bash
# T-013: entry point INSIDE a Hugging Face Job (public DL3DV data only). HUB submits the job; nothing here submits jobs.
#
#   STAGE=dry|smoke|install|one|batch  bash hf_job_entry.sh
#
#   dry      no GPU, no network: parse the settings, print the step plan (tests run this)
#   smoke    nvidia-smi + uv + torch 2.5.1/cu124 in a scratch venv + CUDA matmul        (target < 5 min)
#   install  bootstrap.sh (envs ff + da3, 4 phase-1 models, weights) + GPU self test (SELFTEST=full|quick|none)
#   one      first scene of SCENES: fetch -> convert -> guard, THEN install, then harness -> report -> upload
#   batch    as one for the first scene, then every further scene (upload after each; stops at DEADLINE_MIN / BUDGET_CAP_USD)
#
# T-016b: the first scene is fetched and converted BEFORE bootstrap (CPU only, hub venv), so a failed download stops the job
# before the ~15-25 min GPU install is paid for.
#   DIAG_ONLY=1  quick diagnostic run (target < 10 min, most of it the ff env / gsplat build): one method (DIAG_METHOD,
#                default FF-MA), first scene only, first FRAMES value, DURATIONS=30, SELFTEST=none, bootstrap without
#                weight prefetch and without the da3 env unless DIAG_METHOD=FF-DA3. Results carry the T-016b probes
#                (sanity.diag_verdict, diag_*.jpg <= 2 MB per run).
#
# Settings (environment):
#   OUT_REPO      private HF dataset repo for results (required unless dry / NO_UPLOAD=1); HF_TOKEN as a job secret
#   DATASET       DL3DV/DL3DV-Benchmark (default) | DL3DV/DL3DV-10K-Sample; nothing else is accepted
#   SCENES        comma list of 64-hex scene hashes (tools/open_data/pick_scenes.py prints one)
#   FRAMES=60,120 DURATIONS=30,60 METHODS=FF-MA,FF-DA3,FF-VG,FF-PI3 LONG_SIDE=960 REF=dl3dv RUN_SFM=0
#   IMAGE_DIRS    image folder preference (size-checked; default in fetch_dl3dv.py)
#   DATA_MOUNT    dataset already mounted as a volume (e.g. /data): read scenes there instead of downloading
#   PRICE_PER_H=1.80 (l40sx1)  SPENT_USD=0 (spent before this job)  BUDGET_ALERT_USD=20  BUDGET_CAP_USD=30
#   DEADLINE_MIN  minutes after which no new scene starts (set to the job timeout minus ~15)
#   PW_HOME=/opt/pw  BUNDLE=/mnt/code/pw_bundle.tar.gz (unpacked if $PW_HOME/patchwork is missing)
#   RUN_TAG (default <stage>-<UTC>)  SELFTEST  UPLOAD_SPZ_MAX_MB=30  NO_UPLOAD=1
#
# Any failure: the remaining steps are skipped, logs and partial results are uploaded, exit code 1.
# Guard: every session must be region zz-misc made by tools/open_data (user captures never come here).
set -uo pipefail

STAGE="${STAGE:-}"
T_START=$(date +%s)
PW_HOME="${PW_HOME:-/opt/pw}"
export PW_HOME
PW_REPO="${PW_REPO:-$PW_HOME/patchwork}"
export PW_REPO
BUNDLE="${BUNDLE:-/mnt/code/pw_bundle.tar.gz}"
DATASET="${DATASET:-DL3DV/DL3DV-Benchmark}"
SCENES="${SCENES:-}"
FRAMES="${FRAMES:-60,120}"
DURATIONS="${DURATIONS:-30,60}"
METHODS="${METHODS:-FF-MA,FF-DA3,FF-VG,FF-PI3}"
LONG_SIDE="${LONG_SIDE:-960}"
REF="${REF:-dl3dv}"
RUN_SFM="${RUN_SFM:-0}"
IMAGE_DIRS="${IMAGE_DIRS:-}"
DATA_MOUNT="${DATA_MOUNT:-}"
PRICE_PER_H="${PRICE_PER_H:-1.80}"
SPENT_USD="${SPENT_USD-0}"   # empty (SPENT_USD=) is an error below, not 0
BUDGET_ALERT_USD="${BUDGET_ALERT_USD:-20}"
BUDGET_CAP_USD="${BUDGET_CAP_USD:-30}"
DEADLINE_MIN="${DEADLINE_MIN:-0}"
RUN_TAG="${RUN_TAG:-${STAGE}-$(date -u +%Y%m%dT%H%M%S)}"
OUT_REPO="${OUT_REPO:-}"
NO_UPLOAD="${NO_UPLOAD:-0}"
case "$STAGE" in install) SELFTEST="${SELFTEST:-full}" ;; *) SELFTEST="${SELFTEST:-quick}" ;; esac
DIAG_ONLY="${DIAG_ONLY:-0}"
DIAG_METHOD="${DIAG_METHOD:-FF-MA}"
BOOT_ARGS=(--no-selftest)
export PW_BOOT_ENVS="${PW_BOOT_ENVS:-ff da3}"
case "$DIAG_ONLY" in 0|1) ;; *) echo "ERROR: DIAG_ONLY must be 0 or 1 (got '$DIAG_ONLY')" >&2; exit 2 ;; esac
if [ "$DIAG_ONLY" = 1 ]; then
  [[ "$DIAG_METHOD" =~ ^[A-Z0-9-]+$ ]] || { echo "ERROR: DIAG_METHOD must be one method code (got '$DIAG_METHOD')" >&2; exit 2; }
  METHODS="$DIAG_METHOD"
  FRAMES="${FRAMES%%,*}"
  DURATIONS=30
  SELFTEST=none
  BOOT_ARGS+=(--no-weights)   # the model downloads its own weights on first load; no prefetch of the other models
  if [ "$DIAG_METHOD" = FF-DA3 ]; then PW_BOOT_ENVS="ff da3"; else PW_BOOT_ENVS="ff"; fi
  [ "$STAGE" = batch ] && STAGE=one
fi

RUN="${RUN_DIR:-$PW_HOME/run}"
LOGS="$RUN/logs"
export PW_DATA="$PW_HOME/data" PW_REPORTS="$RUN/reports" PW_SESSIONS="$RUN/sessions" PW_SKIP_GIT=1
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
# T-015 (QA T-013 e): the job command may be `bash -lc ...`; /etc/profile of Ubuntu images then resets root's PATH and drops
# nvcc (/usr/local/cuda/bin) and conda. Re-add every directory that exists, at the END (never shadows what is already first).
# PW_EXTRA_PATH = more directories (colon separated), e.g. a conda bin.
add_path() { [ -d "$1" ] || return 0; case ":$PATH:" in *":$1:"*) ;; *) PATH="$PATH:$1" ;; esac; }
IFS=':' read -r -a _extra_dirs <<< "${PW_EXTRA_PATH:-}"
for _d in "${_extra_dirs[@]}" /usr/local/cuda/bin /usr/local/cuda-*/bin /usr/local/nvidia/bin /opt/conda/bin /opt/miniconda/bin /root/miniconda3/bin \
          /usr/local/sbin /usr/local/bin /usr/sbin /usr/bin /sbin /bin; do
  [ -n "$_d" ] && add_path "$_d"
done
export PATH
if [ -z "${CUDA_HOME:-}" ]; then
  for _d in /usr/local/cuda /usr/local/cuda-*; do [ -d "$_d" ] && { export CUDA_HOME="$_d"; break; }; done
fi
[ -n "${CUDA_HOME:-}" ] && [ -d "$CUDA_HOME/lib64" ] && case ":${LD_LIBRARY_PATH:-}:" in *":$CUDA_HOME/lib64:"*) ;; *) export LD_LIBRARY_PATH="$CUDA_HOME/lib64${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ;; esac
FAILED=""
STEP_N=0

say() { printf '[%s +%dm] %s\n' "$(date -u +%H:%M:%S)" "$(( ($(date +%s) - T_START) / 60 ))" "$*"; }
usage_error() { echo "ERROR: $*" >&2; exit 2; }

# ------------------------------------------------------------------ settings check (also in dry)
case "$STAGE" in dry|smoke|install|one|batch) ;; *) usage_error "STAGE must be dry|smoke|install|one|batch (got '${STAGE}')" ;; esac
case "$DATASET" in DL3DV/DL3DV-Benchmark|DL3DV/DL3DV-10K-Sample) ;; *) usage_error "DATASET '$DATASET' is not an allowed public dataset" ;; esac
case "$SELFTEST" in full|quick|none) ;; *) usage_error "SELFTEST must be full|quick|none" ;; esac
IFS=',' read -r -a SCENE_LIST <<< "$SCENES"
for h in "${SCENE_LIST[@]}"; do
  [[ "$h" =~ ^[0-9a-f]{64}$ ]] || usage_error "SCENES: '$h' is not a 64-hex DL3DV scene hash"
done
[ "$DIAG_ONLY" = 1 ] && [ "${#SCENE_LIST[@]}" -gt 1 ] && SCENE_LIST=("${SCENE_LIST[0]}")   # DIAG_ONLY: one scene
if [ "$STAGE" = one ] || [ "$STAGE" = batch ]; then
  [ "${#SCENE_LIST[@]}" -ge 1 ] || usage_error "STAGE=$STAGE needs SCENES"
  [ "$STAGE" = one ] && SCENE_LIST=("${SCENE_LIST[0]}")
fi
# T-015 (QA T-013 b): a non-numeric money setting used to count as 0 and silently lifted the cost cap
for _v in SPENT_USD PRICE_PER_H BUDGET_ALERT_USD BUDGET_CAP_USD; do
  [[ "${!_v}" =~ ^([0-9]+(\.[0-9]+)?|\.[0-9]+)$ ]] || usage_error "$_v must be a non-negative number (got '${!_v}')"
done
[[ "$DEADLINE_MIN" =~ ^[0-9]+$ ]] || usage_error "DEADLINE_MIN must be a whole number of minutes (got '${DEADLINE_MIN}')"
awk -v a="$SPENT_USD" -v c="$BUDGET_CAP_USD" 'BEGIN{exit !(a>=c)}' && usage_error "SPENT_USD=$SPENT_USD already reaches BUDGET_CAP_USD=$BUDGET_CAP_USD: nothing is started"
[[ "$FRAMES" =~ ^[0-9]+(,[0-9]+)*$ ]] || usage_error "FRAMES must look like 60,120"
[[ "$DURATIONS" =~ ^(15|30|60)(,(15|30|60))*$ ]] || usage_error "DURATIONS must use 15, 30, 60"
[[ "$METHODS" =~ ^[A-Z0-9-]+(,[A-Z0-9-]+)*$ ]] || usage_error "METHODS must be a comma list of codes"
if [ "$STAGE" != dry ] && [ "$NO_UPLOAD" != 1 ]; then
  [[ "$OUT_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || usage_error "OUT_REPO (private dataset repo OWNER/NAME) is required"
  [ -n "${HF_TOKEN:-}" ] || usage_error "HF_TOKEN is not set (pass it as a job secret)"
fi

mkdir -p "$LOGS" "$PW_REPORTS" "$PW_SESSIONS" "$PW_DATA"
echo "step,start_utc,seconds,status" > "$RUN/timings.csv"
{
  echo "T-013 open-data job  stage=$STAGE  tag=$RUN_TAG"
  echo "dataset=$DATASET scenes=${SCENE_LIST[*]:-none}"
  echo "frames=$FRAMES durations=$DURATIONS methods=$METHODS long_side=$LONG_SIDE ref=$REF run_sfm=$RUN_SFM selftest=$SELFTEST"
  echo "price=$PRICE_PER_H USD/h spent_before=$SPENT_USD alert=$BUDGET_ALERT_USD cap=$BUDGET_CAP_USD deadline_min=$DEADLINE_MIN"
  echo "out_repo=${OUT_REPO:-none} pw_home=$PW_HOME bundle=$BUNDLE data_mount=${DATA_MOUNT:-none}"
  echo "diag_only=$DIAG_ONLY boot_envs=$PW_BOOT_ENVS boot_args=${BOOT_ARGS[*]}"
  echo "path=$PATH nvcc=$(command -v nvcc || echo none) cuda_home=${CUDA_HOME:-none}"
} | tee "$RUN/plan.txt"

elapsed_s() { echo $(( $(date +%s) - T_START )); }
job_cost() {  # per-minute billing, rounded up
  awk -v s="$(elapsed_s)" -v p="$PRICE_PER_H" 'BEGIN{m=int((s+59)/60); printf "%.2f", m*p/60}'
}

write_status() {  # $1 = state
  local cost total alert=false
  cost=$(job_cost)
  total=$(awk -v a="$SPENT_USD" -v b="$cost" 'BEGIN{printf "%.2f", a+b}')
  awk -v t="$total" -v l="$BUDGET_ALERT_USD" 'BEGIN{exit !(t>=l)}' && alert=true
  cat > "$RUN/cost.json" <<EOF
{"stage": "$STAGE", "tag": "$RUN_TAG", "elapsed_s": $(elapsed_s), "price_per_h": $PRICE_PER_H, "job_usd_est": $cost,
 "spent_before_usd": $SPENT_USD, "total_usd_est": $total, "alert_usd": $BUDGET_ALERT_USD, "cap_usd": $BUDGET_CAP_USD, "budget_alert": $alert,
 "billing": "Hugging Face Jobs: per minute while the job runs (estimate from wall time inside the container; image pull and queue not counted)"}
EOF
  cat > "$RUN/status.json" <<EOF
{"stage": "$STAGE", "tag": "$RUN_TAG", "state": "$1", "failed_step": "${FAILED}", "steps": $STEP_N, "elapsed_s": $(elapsed_s),
 "job_usd_est": $cost, "total_usd_est": $total, "budget_alert": $alert}
EOF
  [ "$alert" = true ] && say "BUDGET ALERT: estimated total ${total} USD >= ${BUDGET_ALERT_USD} USD (tell the user)"
  return 0
}

# run_step NAME CMD... : timed, logged to logs/NAME.log; after a failure every later step is skipped
run_step() {
  local name="$1"; shift
  STEP_N=$((STEP_N + 1))
  if [ -n "$FAILED" ]; then
    echo "$name,,0,skipped" >> "$RUN/timings.csv"; say "skip  $name (after failure in $FAILED)"; return 1
  fi
  if [ "$STAGE" = dry ]; then
    echo "$name,,0,dry" >> "$RUN/timings.csv"; say "[dry] $name: $*"; return 0
  fi
  local t0 st rc
  t0=$(date +%s); st=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  say "start $name"
  ( set -e; "$@" ) > "$LOGS/$name.log" 2>&1
  rc=$?
  tail -n 5 "$LOGS/$name.log" | sed 's/^/    /'
  if [ $rc -ne 0 ]; then
    FAILED="$name"
    echo "$name,$st,$(( $(date +%s) - t0 )),FAIL($rc)" >> "$RUN/timings.csv"
    say "FAIL  $name (exit $rc) - see logs/$name.log"
    return 1
  fi
  echo "$name,$st,$(( $(date +%s) - t0 )),ok" >> "$RUN/timings.csv"
  say "ok    $name ($(( $(date +%s) - t0 )) s)"
  return 0
}

HUBPY="$PW_HOME/venvs/hub/bin/python"
FFPY="$PW_HOME/venvs/ff/bin/python"

do_upload() {  # $1 = state; never fails the job by itself
  write_status "$1"
  [ "$STAGE" = dry ] && { say "[dry] upload: stage $RUN -> ${OUT_REPO:-<OUT_REPO>}/runs/$RUN_TAG"; return 0; }
  [ "$NO_UPLOAD" = 1 ] && { say "NO_UPLOAD=1: results stay in $RUN"; return 0; }
  local py="$HUBPY"
  [ -x "$py" ] || py="$FFPY"
  if [ ! -x "$py" ]; then say "WARNING: no python with huggingface_hub yet - nothing uploaded"; return 0; fi
  (cd "$PW_REPO" && "$py" -m tools.open_data.hf_upload --run "$RUN" --repo "$OUT_REPO" --tag "$RUN_TAG") >> "$LOGS/upload.log" 2>&1 \
    && say "uploaded -> $OUT_REPO/runs/$RUN_TAG" || say "WARNING: upload failed (logs/upload.log stays in the container)"
}

# ------------------------------------------------------------------ steps
s_env() {
  nvidia-smi
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
  echo "cpus: $(nproc)"; free -g | head -2; df -h / "$PW_HOME" 2>/dev/null
  cat /etc/os-release | head -2; command -v nvcc && nvcc --version | tail -2 || echo "nvcc: not found (gsplat build needs a -devel image)"
}
s_unpack() {
  if [ -d "$PW_REPO/recon/eval" ]; then echo "code present at $PW_REPO"; cat "$PW_REPO/BUNDLE_INFO.txt" 2>/dev/null || echo "(no BUNDLE_INFO.txt)"; return 0; fi
  [ -f "$BUNDLE" ] || { echo "no code at $PW_REPO and no bundle at $BUNDLE"; return 1; }
  sha256sum "$BUNDLE"
  mkdir -p "$PW_HOME" && tar -xzf "$BUNDLE" -C "$PW_HOME"
  cat "$PW_REPO/BUNDLE_INFO.txt"
}
s_base() {  # apt basics + uv + a small venv for the Hub client (download / upload)
  if ! command -v curl >/dev/null || ! command -v git >/dev/null; then
    apt-get update -y && DEBIAN_FRONTEND=noninteractive apt-get install -y curl ca-certificates git
  fi
  command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
  uv --version
  [ -x "$HUBPY" ] || uv venv --python 3.12 "$PW_HOME/venvs/hub"
  # T-016b: fetch + convert + guard run here BEFORE bootstrap, so this venv carries the converter's needs too
  uv pip install --python "$HUBPY" "huggingface_hub>=0.24" numpy pillow "jsonschema>=4.18,<5" tzdata opencv-python-headless
}
s_torch_smoke() {
  [ -x "$PW_HOME/venvs/smoke/bin/python" ] || uv venv --python 3.12 "$PW_HOME/venvs/smoke"
  uv pip install --python "$PW_HOME/venvs/smoke/bin/python" torch==2.5.1 --index-url https://download.pytorch.org/whl/cu124
  "$PW_HOME/venvs/smoke/bin/python" - <<'PY'
import time, torch
assert torch.cuda.is_available(), "CUDA not available"
print(torch.__version__, torch.version.cuda, torch.cuda.get_device_name(0))
x = torch.randn(8192, 8192, device="cuda"); torch.cuda.synchronize(); t = time.time()
for _ in range(10): y = x @ x
torch.cuda.synchronize(); print(f"matmul 10x8192^2: {time.time() - t:.2f} s, {torch.cuda.get_device_properties(0).total_memory / 2**30:.1f} GiB")
PY
}
s_bootstrap() {
  export PW_VENVS="$PW_HOME/venvs" PW_EXT="$PW_HOME/ext"
  bash "$PW_REPO/recon/eval/server/bootstrap.sh" "${BOOT_ARGS[@]}"
  cp "$PW_DATA/bootstrap.log" "$LOGS/" 2>/dev/null || true   # _env/ goes straight to $PW_REPORTS/_env (exported above)
}
s_selftest() {
  export PW_VENVS="$PW_HOME/venvs" PW_EXT="$PW_HOME/ext"
  if [ "$SELFTEST" = quick ]; then bash "$PW_REPO/recon/eval/server/selftest_gpu.sh" --quick
  else bash "$PW_REPO/recon/eval/server/selftest_gpu.sh"; fi
}
s_fetch() {  # $1 = hash
  if [ -n "$DATA_MOUNT" ]; then
    [ -d "$DATA_MOUNT/$1" ] || { echo "no $DATA_MOUNT/$1"; return 1; }
    echo "using mounted $DATA_MOUNT/$1"; return 0
  fi
  local extra=()
  [ -n "$IMAGE_DIRS" ] && extra=(--image-dirs "$IMAGE_DIRS")
  cd "$PW_REPO" && timeout "${FETCH_TIMEOUT_S:-900}" "$HUBPY" -m tools.open_data.fetch_dl3dv --repo "$DATASET" --scene "$1" --dest "$RUN/data" --frames "$FRAMES" "${extra[@]}" \
    || { echo "HINT: GatedRepoError / 403 = the HF account behind HF_TOKEN has not accepted the DL3DV terms (https://huggingface.co/datasets/$DATASET)"; return 1; }
}
s_convert() {  # $1 = hash, $2 = first seq
  local root="$RUN/data" args=()
  [ -n "$DATA_MOUNT" ] && root="$DATA_MOUNT"
  if [ -f "$root/$1/fetch.json" ]; then
    args+=(--layout "$("$HUBPY" -c "import json,sys;print(json.load(open(sys.argv[1]))['layout'])" "$root/$1/fetch.json")")
    args+=(--image-dir "$("$HUBPY" -c "import json,sys;print(json.load(open(sys.argv[1]))['image_dir'])" "$root/$1/fetch.json")")
  fi
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$HUBPY" -m tools.open_data.dl3dv_to_session --scene "$root/$1" --out "$PW_SESSIONS" --frames "$FRAMES" \
    --long-side "$LONG_SIDE" --seq-start "$2" --dataset "$DATASET" "${args[@]}"
}
s_guard() {
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$HUBPY" - "$PW_SESSIONS" <<'PY'
import sys
from pathlib import Path
from tools.open_data.dl3dv_to_session import guard_public_only
bad = guard_public_only(Path(sys.argv[1]))
print("\n".join(bad) or "guard ok: only zz-misc open-data sessions")
sys.exit(3 if bad else 0)
PY
}
s_eval() {  # $@ = session folders
  local extra=(--ref "$REF" --skip-existing)
  [ "$RUN_SFM" = 1 ] && extra+=(--run-sfm)
  cd "$PW_REPO" && export PYTHONPATH="$PW_REPO" PW_VENVS="$PW_HOME/venvs" PATCHWORK_VENVS="$PW_HOME/venvs" \
    PATCHWORK_PY_FF="$PW_HOME/venvs/ff/bin/python" PATCHWORK_PY_DA3="$PW_HOME/venvs/da3/bin/python" HF_HOME="$PW_HOME/hf"
  local rc=0 s
  for s in "$@"; do
    "$FFPY" -m recon.eval run --sessions "$s" --out "$PW_REPORTS" --methods "$METHODS" --durations "$DURATIONS" "${extra[@]}" || rc=1
  done
  return $rc
}
s_report() {
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$FFPY" -m recon.eval report --results "$PW_REPORTS" --out "$PW_REPORTS/report.html" --duration 30
}

over_budget_or_time() {  # 0 = stop before the next scene
  local cost total
  cost=$(job_cost); total=$(awk -v a="$SPENT_USD" -v b="$cost" 'BEGIN{printf "%.2f", a+b}')
  if awk -v t="$total" -v c="$BUDGET_CAP_USD" -v per="$1" 'BEGIN{exit !(t+per>c)}'; then
    say "STOP: estimated total $total USD + next scene ~$1 USD would pass the cap $BUDGET_CAP_USD USD"; return 0
  fi
  if [ "$STAGE" != dry ] && [ "$DEADLINE_MIN" -gt 0 ] && [ $(( $(elapsed_s) / 60 )) -ge "$DEADLINE_MIN" ]; then
    say "STOP: DEADLINE_MIN=$DEADLINE_MIN reached"; return 0
  fi
  return 1
}

finish() {
  local state="ok"
  [ -n "$FAILED" ] && state="failed:$FAILED"
  [ -n "${STOPPED:-}" ] && [ -z "$FAILED" ] && state="stopped:$STOPPED"
  do_upload "$state"
  say "done: $state, ~$(job_cost) USD this job (estimate)"
  [ -n "${STOPPED_FIRST:-}" ] && return 3   # nothing was run: not a success
  [ -z "$FAILED" ]
}
trap 'FAILED="${FAILED:-signal}"; finish; exit 1' INT TERM

# ------------------------------------------------------------------ plan
# T-016b order: env, unpack, base, [torch_smoke], first scene fetch/convert/guard (CPU), bootstrap, selftest,
# first scene eval/report, then fetch..report for every further scene.
run_step env s_env
run_step unpack s_unpack
run_step base s_base
case "$STAGE" in
  dry|smoke)
    run_step torch_smoke s_torch_smoke
    if [ "$STAGE" = dry ]; then
      say "[dry] plan = every step of every stage (smoke: env..torch_smoke; one/batch: + first scene fetch/convert/guard, bootstrap, selftest, eval, report)"
    fi ;;
esac
SCENE_RUN=0
if [ "$STAGE" = one ] || [ "$STAGE" = batch ] || { [ "$STAGE" = dry ] && [ "${#SCENE_LIST[@]}" -ge 1 ]; }; then SCENE_RUN=1; fi
SEQ=1
NF=$(awk -F, '{print NF}' <<< "$FRAMES")
PER_SCENE_USD=1.0
scene_sessions() {  # $1 = first seq -> session folders in SESSIONS[]
  SESSIONS=()
  local k
  for k in $(seq 0 $((NF - 1))); do SESSIONS+=("$PW_SESSIONS/zz-misc/20240101_open_$(printf %03d $(($1 + k)))"); done
}
prepare_scene() {  # $1 = hash, $2 = seq
  local short="${1:0:8}"
  run_step "fetch_$short" s_fetch "$1" && run_step "convert_$short" s_convert "$1" "$2" && run_step "guard_$short" s_guard
}
if [ "$SCENE_RUN" = 1 ]; then
  # the cost cap is checked before EVERY scene, the first one too (T-015); before the first scene that is also before bootstrap
  if over_budget_or_time "$PER_SCENE_USD"; then
    STOPPED="budget_or_deadline_before_${SCENE_LIST[0]:0:8}"; STOPPED_FIRST=1
  else
    T_SCENE0=$(date +%s)
    prepare_scene "${SCENE_LIST[0]}" "$SEQ"
    PREP0_S=$(( $(date +%s) - T_SCENE0 ))   # the first scene's cost estimate leaves the install out
  fi
fi
if [ -z "${STOPPED_FIRST:-}" ] && { [ "$STAGE" = install ] || [ "$STAGE" = one ] || [ "$STAGE" = batch ] || [ "$STAGE" = dry ]; }; then
  run_step bootstrap s_bootstrap
  [ "$SELFTEST" != none ] && run_step selftest s_selftest
fi
if [ "$SCENE_RUN" = 1 ] && [ -z "${STOPPED_FIRST:-}" ]; then
  for i in "${!SCENE_LIST[@]}"; do
    h="${SCENE_LIST[$i]}"; short="${h:0:8}"
    if [ "$i" -gt 0 ]; then
      if over_budget_or_time "$PER_SCENE_USD"; then STOPPED="budget_or_deadline_before_${short}"; break; fi
      t_scene=$(date +%s)
      prepare_scene "$h" "$SEQ"
    else
      t_scene=$(( $(date +%s) - ${PREP0_S:-0} ))
    fi
    scene_sessions "$SEQ"
    run_step "eval_$short" s_eval "${SESSIONS[@]}" && run_step "report_$short" s_report
    SEQ=$((SEQ + NF))
    [ -n "$FAILED" ] && break
    [ "$STAGE" != dry ] && PER_SCENE_USD=$(awk -v s="$(( $(date +%s) - t_scene ))" -v p="$PRICE_PER_H" 'BEGIN{printf "%.2f", s*p/3600}')
    [ "$STAGE" = batch ] && do_upload "running:after_${short}"
  done
fi
finish
exit $?
