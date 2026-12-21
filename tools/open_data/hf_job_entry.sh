#!/usr/bin/env bash
# T-013: entry point INSIDE a Hugging Face Job (public DL3DV data only). HUB submits the job; nothing here submits jobs.
#
#   STAGE=dry|smoke|install|one|batch|compare|live  bash hf_job_entry.sh
#
#   dry      no GPU, no network: parse the settings, print the step plan (tests run this)
#   smoke    nvidia-smi + uv + torch 2.5.1/cu124 in a scratch venv + CUDA matmul        (target < 5 min)
#   install  bootstrap.sh (envs ff + da3, 4 phase-1 models, weights) + GPU self test (SELFTEST=full|quick|none)
#   one      first scene of SCENES: fetch -> convert -> guard, THEN install, then harness -> report -> upload
#   batch    as one for the first scene, then every further scene (upload after each; stops at DEADLINE_MIN / BUDGET_CAP_USD)
#   compare  T-017: ONE scene, ONE session (first FRAMES value, 30 s): [COMPARE_FF direct fusion] + A [X-REF sweep
#            REFINE_FROM x REFINE_STEPS x REFINE_INIT, exploratory] + B [FF-AS AnySplat, PHASE2 env]. A and B are
#            independent: A is reported and uploaded before the AnySplat install starts; a failed B leaves A in place
#            (state partial:<steps>, exit 4). Pages: report.html (no viewer), compare.html, report_3d.html (few splats).
#            With DRY_COMPARE=1 and STAGE=dry the compare step plan is printed instead of the one/batch plan.
#   live     L-002: ONE scene, ONE contiguous session (first FRAMES value, default 60 frames, SAMPLING default contig):
#            fetch -> convert -> guard -> bootstrap (ff env only, no weight prefetch) -> live_weights (the live method's
#            weights into HF_HOME, soft) -> live_probe (resident worker start + warm-up + one call; a failure stops here)
#            -> one soft step per LIVE_RUNS entry (python -m live.run --runner resident, results in reports/live/<run>/)
#            -> live_summary (live_summary.md/.csv, live_compare.html). Upload under runs/<RUN_TAG> (default live-<UTC>).
#            With DRY_LIVE=1 and STAGE=dry the live step plan is printed.
#
# L-002 settings (STAGE=live):
#   LIVE_RUNS=main,preview,precise,nowarm,drop30   any subset, in this order of preference:
#            main = balanced + warm start | preview | precise (both + warm start) | nowarm = balanced, no warm start |
#            drop30 = balanced + warm start + 30 % frame loss (fault injection on the real model)
#   LIVE_METHOD=FF-MA  LIVE_DEVICE=cuda  LIVE_WARM=3 (first map from 3 keyframes)  LIVE_DROP=0.3  LIVE_WINDOW= LIVE_STRIDE= (preset)
#   LIVE_WEIGHTS=      (empty = the wrapper default, facebook/map-anything; e.g. facebook/map-anything-apache)
#   LIVE_CALL_TIMEOUT_S=600  LIVE_LOAD_TIMEOUT_S=1800  LIVE_RUN_TIMEOUT_S=1500 (whole live.run, shell timeout)  LIVE_RUN_EST_USD=0.3
#   LIVE_SESSION / LIVE_TRUTH   test seams (default: the converted session; no truth)
#
# T-016b: the first scene is fetched and converted BEFORE bootstrap (CPU only, hub venv), so a failed download stops the job
# before the ~15-25 min GPU install is paid for.
#   DIAG_ONLY=1  quick diagnostic run (target < 10 min, most of it the ff env / gsplat build): one method (DIAG_METHOD,
#                default FF-MA), first scene only, first FRAMES value, DURATIONS=30, SELFTEST=none, bootstrap without
#                weight prefetch and without the da3 env unless DIAG_METHOD=FF-DA3. Results carry the T-016b probes
#                (sanity.diag_verdict, diag_*.jpg <= 2 MB per run).
#
# T-017 settings:
#   REFINE_FROM=FF-MA     X-REF source feed-forward codes (comma list, e.g. FF-MA,FF-PI3,FF-DA3); FF-AS not allowed
#   REFINE_STEPS=300,1000,3000   REFINE_INIT=fused (fused | lowop | fused,lowop)   FRAME_POINTS_MAX=3000000 (lowop only)
#   X-REF is an exploratory configuration (p0_eval B1 = 3,000 steps is unchanged); it runs when METHODS lists X-REF
#   after its sources (one/batch) or always (compare).
#   PHASE2=0|1   1 = also build the AnySplat env (bootstrap.sh --phase2, pytorch3d + torch_scatter source builds); needed
#                for FF-AS in METHODS. In one/batch the AnySplat install is a separate step: if it fails, FF-AS is dropped
#                and the other methods still run. compare: default 1.
#
# T-018 setting:
#   HELDOUT_POSE=interp   held-out pose DIAGNOSTICS (comma list of interp|ref_sim3|ttpo, or all). The scored held-out pose
#                         stays interp (p0_eval 5.4-1); ref_sim3 / ttpo only add appearance.heldout_pose_diag columns,
#                         heldout_pose_diag.csv and diag/heldout_pose_<id>.jpg per run.
#
# T-019 settings:
#   SAMPLING=uniform      uniform = frames spread over the whole video (T-013) | contig = CONSECUTIVE frames at the P0 capture
#                         rate (2 fps; step = nearest integer to the DL3DV frame rate / 2, actual rate recorded in
#                         capture.video.extraction.fps and fetch.json). contig sessions are 20240102_open_<seq> (uniform:
#                         20240101_open_<seq>), so the two never collide.
#   SEGMENT_START=0.25    contig: start of the segment as a fraction 0..1 of the video (moved earlier if it would run past the end)
#   HELDOUT_PRIMARY=ref_sim3   placement of the held-out camera for the PRIMARY appearance values: ref_sim3 (default, user
#                         decision 2026-12-17: reference pose through the input-frame Sim3) | interp (old primary). The other
#                         placement is always reported beside it (appearance.interp_* / ref_sim3_*).
#   COMPARE_FF=FF-MA      compare: direct-fusion runs of the A path (comma list of FF-* codes, no FF-AS); the REFINE_FROM
#                         sources are always added. T-019 comparison: COMPARE_FF=FF-MA,FF-PI3,FF-DA3,FF-VG.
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
LIVE_PLAN=0
[ "$STAGE" = live ] && LIVE_PLAN=1
[ "$STAGE" = dry ] && [ "${DRY_LIVE:-0}" = 1 ] && LIVE_PLAN=1
if [ "$LIVE_PLAN" = 1 ]; then   # L-002: one contiguous 2 fps segment unless set
  SAMPLING="${SAMPLING:-contig}"
  FRAMES="${FRAMES:-60}"
fi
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
REFINE_FROM="${REFINE_FROM:-FF-MA}"
REFINE_STEPS="${REFINE_STEPS:-300,1000,3000}"
REFINE_INIT="${REFINE_INIT:-fused}"
HELDOUT_POSE="${HELDOUT_POSE:-interp}"
FRAME_POINTS_MAX="${FRAME_POINTS_MAX:-3000000}"
SAMPLING="${SAMPLING:-uniform}"
SEGMENT_START="${SEGMENT_START:-0.25}"
HELDOUT_PRIMARY="${HELDOUT_PRIMARY:-ref_sim3}"
COMPARE_FF="${COMPARE_FF:-FF-MA}"
LIVE_RUNS="${LIVE_RUNS:-main,preview,precise,nowarm,drop30}"
LIVE_METHOD="${LIVE_METHOD:-FF-MA}"
LIVE_DEVICE="${LIVE_DEVICE:-cuda}"
LIVE_WARM="${LIVE_WARM:-3}"
LIVE_DROP="${LIVE_DROP:-0.3}"
LIVE_WINDOW="${LIVE_WINDOW:-}"
LIVE_STRIDE="${LIVE_STRIDE:-}"
LIVE_WEIGHTS="${LIVE_WEIGHTS:-}"
LIVE_CALL_TIMEOUT_S="${LIVE_CALL_TIMEOUT_S:-600}"
LIVE_LOAD_TIMEOUT_S="${LIVE_LOAD_TIMEOUT_S:-1800}"
LIVE_RUN_TIMEOUT_S="${LIVE_RUN_TIMEOUT_S:-1500}"
LIVE_RUN_EST_USD="${LIVE_RUN_EST_USD:-0.3}"
if [ "$STAGE" = compare ] || { [ "$STAGE" = dry ] && [ "${DRY_COMPARE:-0}" = 1 ]; }; then PHASE2="${PHASE2:-1}"; else PHASE2="${PHASE2:-0}"; fi
SOFT_FAILED=""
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
case "$PHASE2" in 0|1) ;; *) echo "ERROR: PHASE2 must be 0 or 1 (got '$PHASE2')" >&2; exit 2 ;; esac
[[ "$REFINE_FROM" =~ ^FF-[A-Z0-9]+(,FF-[A-Z0-9]+)*$ ]] || { echo "ERROR: REFINE_FROM must be a comma list of FF-* codes (got '$REFINE_FROM')" >&2; exit 2; }
[[ ",$REFINE_FROM," == *",FF-AS,"* ]] && { echo "ERROR: REFINE_FROM: FF-AS is not supported (its env is installed after the A path)" >&2; exit 2; }
[[ "$REFINE_STEPS" =~ ^[0-9]+(,[0-9]+)*$ ]] || { echo "ERROR: REFINE_STEPS must look like 300,1000,3000 (got '$REFINE_STEPS')" >&2; exit 2; }
IFS=',' read -r -a _steps <<< "$REFINE_STEPS"
for _n in "${_steps[@]}"; do
  [ "$_n" -ge 1 ] && [ "$_n" -le 30000 ] || { echo "ERROR: REFINE_STEPS values must be 1..30000 (got '$_n')" >&2; exit 2; }
done
[[ "$HELDOUT_POSE" =~ ^(all|(interp|ref_sim3|ttpo)(,(interp|ref_sim3|ttpo))*)$ ]] || { echo "ERROR: HELDOUT_POSE must be a comma list of interp|ref_sim3|ttpo or all (got '$HELDOUT_POSE')" >&2; exit 2; }
[[ "$REFINE_INIT" =~ ^(fused|lowop)(,(fused|lowop))*$ ]] || { echo "ERROR: REFINE_INIT must be fused, lowop or fused,lowop (got '$REFINE_INIT')" >&2; exit 2; }
[[ "$FRAME_POINTS_MAX" =~ ^[0-9]+$ ]] || { echo "ERROR: FRAME_POINTS_MAX must be a whole number (got '$FRAME_POINTS_MAX')" >&2; exit 2; }
case "$SAMPLING" in uniform|contig) ;; *) echo "ERROR: SAMPLING must be uniform or contig (got '$SAMPLING')" >&2; exit 2 ;; esac
[[ "$SEGMENT_START" =~ ^(0(\.[0-9]+)?|1(\.0+)?|\.[0-9]+)$ ]] || { echo "ERROR: SEGMENT_START must be a number in 0..1 (got '$SEGMENT_START')" >&2; exit 2; }
case "$HELDOUT_PRIMARY" in ref_sim3|interp) ;; *) echo "ERROR: HELDOUT_PRIMARY must be ref_sim3 or interp (got '$HELDOUT_PRIMARY')" >&2; exit 2 ;; esac
[[ "$COMPARE_FF" =~ ^FF-[A-Z0-9]+(,FF-[A-Z0-9]+)*$ ]] || { echo "ERROR: COMPARE_FF must be a comma list of FF-* codes (got '$COMPARE_FF')" >&2; exit 2; }
[[ ",$COMPARE_FF," == *",FF-AS,"* ]] && { echo "ERROR: COMPARE_FF: FF-AS is the B path (PHASE2), not a direct-fusion run of A" >&2; exit 2; }
if [ "$SAMPLING" = contig ]; then SESSION_DATE=20240102; else SESSION_DATE=20240101; fi
if [ "$LIVE_PLAN" = 1 ]; then
  [[ "$LIVE_RUNS" =~ ^(main|preview|precise|nowarm|drop30)(,(main|preview|precise|nowarm|drop30))*$ ]] \
    || { echo "ERROR: LIVE_RUNS must be a comma list of main|preview|precise|nowarm|drop30 (got '$LIVE_RUNS')" >&2; exit 2; }
  [[ "$LIVE_METHOD" =~ ^[A-Z0-9-]+$ ]] || { echo "ERROR: LIVE_METHOD must be one method code (got '$LIVE_METHOD')" >&2; exit 2; }
  [[ "$LIVE_WARM" =~ ^[0-9]+$ ]] && { [ "$LIVE_WARM" = 0 ] || [ "$LIVE_WARM" -ge 2 ]; } \
    || { echo "ERROR: LIVE_WARM must be 0 (off) or a whole number >= 2 (got '$LIVE_WARM')" >&2; exit 2; }
  [[ "$LIVE_DROP" =~ ^0?\.[0-9]+$|^0$ ]] || { echo "ERROR: LIVE_DROP must be a fraction 0..<1 (got '$LIVE_DROP')" >&2; exit 2; }
  for _v in LIVE_WINDOW LIVE_STRIDE; do
    [ -z "${!_v}" ] || [[ "${!_v}" =~ ^[0-9]+$ ]] || { echo "ERROR: $_v must be empty or a whole number (got '${!_v}')" >&2; exit 2; }
  done
  for _v in LIVE_CALL_TIMEOUT_S LIVE_LOAD_TIMEOUT_S LIVE_RUN_TIMEOUT_S; do
    [[ "${!_v}" =~ ^[0-9]+$ ]] && [ "${!_v}" -ge 10 ] || { echo "ERROR: $_v must be whole seconds >= 10 (got '${!_v}')" >&2; exit 2; }
  done
  FRAMES="${FRAMES%%,*}"
  DURATIONS=30
  METHODS="$LIVE_METHOD"
  SELFTEST=none
  PW_BOOT_ENVS=ff
  BOOT_ARGS+=(--no-weights)   # only the live method's weights are fetched (step live_weights)
fi
dedup_csv() { awk -v RS=',' 'NF && !seen[$1]++ {printf "%s%s", (n++ ? "," : ""), $1}' <<< "$1" | tr -d '\n'; }
has_code() { [[ ",$1," == *",$2,"* ]]; }
COMPARE_PLAN=0
[ "$STAGE" = compare ] && COMPARE_PLAN=1
[ "$STAGE" = dry ] && [ "${DRY_COMPARE:-0}" = 1 ] && COMPARE_PLAN=1
if [ "$COMPARE_PLAN" = 1 ]; then
  # one scene, one session, 30 s; A = FF-MA + REFINE_FROM sources, then X-REF; B = FF-AS
  METHODS_A_FF="$(dedup_csv "$COMPARE_FF,$REFINE_FROM")"
  METHODS="$METHODS_A_FF,X-REF"
  [ "$PHASE2" = 1 ] && METHODS="$METHODS,FF-AS"
  FRAMES="${FRAMES%%,*}"
  DURATIONS=30
  SELFTEST="${SELFTEST_COMPARE:-none}"
  BOOT_ARGS+=(--no-weights)   # each model downloads its own weights on first load
  if has_code "$METHODS_A_FF" FF-DA3; then PW_BOOT_ENVS="ff da3"; else PW_BOOT_ENVS="ff"; fi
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
case "$STAGE" in dry|smoke|install|one|batch|compare|live) ;; *) usage_error "STAGE must be dry|smoke|install|one|batch|compare|live (got '${STAGE}')" ;; esac
case "$DATASET" in DL3DV/DL3DV-Benchmark|DL3DV/DL3DV-10K-Sample) ;; *) usage_error "DATASET '$DATASET' is not an allowed public dataset" ;; esac
case "$SELFTEST" in full|quick|none) ;; *) usage_error "SELFTEST must be full|quick|none" ;; esac
IFS=',' read -r -a SCENE_LIST <<< "$SCENES"
for h in "${SCENE_LIST[@]}"; do
  [[ "$h" =~ ^[0-9a-f]{64}$ ]] || usage_error "SCENES: '$h' is not a 64-hex DL3DV scene hash"
done
[ "$DIAG_ONLY" = 1 ] && [ "${#SCENE_LIST[@]}" -gt 1 ] && SCENE_LIST=("${SCENE_LIST[0]}")   # DIAG_ONLY: one scene
[ "$COMPARE_PLAN" = 1 ] && [ "${#SCENE_LIST[@]}" -gt 1 ] && SCENE_LIST=("${SCENE_LIST[0]}")   # compare: one scene
[ "$LIVE_PLAN" = 1 ] && [ "${#SCENE_LIST[@]}" -gt 1 ] && SCENE_LIST=("${SCENE_LIST[0]}")   # live: one scene
if [ "$STAGE" = one ] || [ "$STAGE" = batch ] || [ "$STAGE" = compare ] || [ "$STAGE" = live ]; then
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
has_code "$METHODS" FF-AS && [ "$PHASE2" != 1 ] && usage_error "METHODS has FF-AS: set PHASE2=1 (AnySplat env)"
if has_code "$METHODS" X-REF; then
  IFS=',' read -r -a _ml <<< "$METHODS"; _xi=-1
  for _i in "${!_ml[@]}"; do [ "${_ml[$_i]}" = X-REF ] && _xi=$_i; done
  IFS=',' read -r -a _src <<< "$REFINE_FROM"
  for _s in "${_src[@]}"; do
    _si=-1; for _i in "${!_ml[@]}"; do [ "${_ml[$_i]}" = "$_s" ] && _si=$_i; done
    [ "$_si" -ge 0 ] && [ "$_si" -lt "$_xi" ] || usage_error "METHODS: X-REF needs its source $_s listed before it"
  done
fi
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
  echo "phase2=$PHASE2 refine_from=$REFINE_FROM refine_steps=$REFINE_STEPS refine_init=$REFINE_INIT (X-REF = exploratory, not p0_eval B1)"
  echo "heldout_pose=$HELDOUT_POSE (diagnostic columns only) heldout_primary=$HELDOUT_PRIMARY (scored placement, T-019; the other one is reported beside it)"
  echo "sampling=$SAMPLING segment_start=$SEGMENT_START session_date=$SESSION_DATE compare_ff=$COMPARE_FF"
  [ "$LIVE_PLAN" = 1 ] && echo "live: runs=$LIVE_RUNS method=$LIVE_METHOD device=$LIVE_DEVICE warm=$LIVE_WARM drop=$LIVE_DROP window=${LIVE_WINDOW:-preset} stride=${LIVE_STRIDE:-preset} weights=${LIVE_WEIGHTS:-default} timeouts call/load/run=$LIVE_CALL_TIMEOUT_S/$LIVE_LOAD_TIMEOUT_S/$LIVE_RUN_TIMEOUT_S s"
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
{"stage": "$STAGE", "tag": "$RUN_TAG", "state": "$1", "failed_step": "${FAILED}", "soft_failed": "${SOFT_FAILED}", "steps": $STEP_N, "elapsed_s": $(elapsed_s),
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

# soft_step NAME CMD... : like run_step, but a failure is recorded in SOFT_FAILED and does NOT stop later steps
# (T-017: the A and B paths of STAGE=compare, the AnySplat install of one/batch). Still skipped after a hard failure.
soft_step() {
  local before="$FAILED" rc
  run_step "$@"; rc=$?
  if [ -z "$before" ] && [ -n "$FAILED" ]; then
    SOFT_FAILED="${SOFT_FAILED:+$SOFT_FAILED,}$FAILED"; FAILED=""
  fi
  return $rc
}
skip_step() {  # NAME WHY : record a step that is not run (its prerequisite failed)
  STEP_N=$((STEP_N + 1)); echo "$1,,0,skipped" >> "$RUN/timings.csv"; say "skip  $1 ($2)"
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
s_bootstrap_as() {  # T-017: AnySplat env (python 3.10, torch 2.2 cu121, pytorch3d + torch_scatter source builds) + its weights
  export PW_VENVS="$PW_HOME/venvs" PW_EXT="$PW_HOME/ext"
  bash "$PW_REPO/recon/eval/server/bootstrap.sh" "${BOOT_ARGS[@]}" --phase2
  cp "$PW_DATA/bootstrap.log" "$LOGS/bootstrap_as_full.log" 2>/dev/null || true
  HF_HOME="$PW_HOME/hf" "$HUBPY" -c "from huggingface_hub import snapshot_download as s; print(s('lhjiang/anysplat'))"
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
  cd "$PW_REPO" && timeout "${FETCH_TIMEOUT_S:-900}" "$HUBPY" -m tools.open_data.fetch_dl3dv --repo "$DATASET" --scene "$1" --dest "$RUN/data" --frames "$FRAMES" \
    --sampling "$SAMPLING" --segment-start "$SEGMENT_START" "${extra[@]}" \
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
    --long-side "$LONG_SIDE" --seq-start "$2" --dataset "$DATASET" --sampling "$SAMPLING" --segment-start "$SEGMENT_START" --date "$SESSION_DATE" "${args[@]}"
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
s_eval() {  # $1 = methods (comma list), $2.. = session folders
  local methods="$1"; shift
  local extra=(--ref "$REF" --skip-existing)
  [ "$RUN_SFM" = 1 ] && extra+=(--run-sfm)
  [ "$HELDOUT_POSE" != interp ] && extra+=(--heldout-pose "$HELDOUT_POSE")
  extra+=(--heldout-pose-primary "$HELDOUT_PRIMARY")
  has_code "$methods" X-REF && extra+=(--refine-from "$REFINE_FROM" --refine-steps "$REFINE_STEPS" --refine-init "$REFINE_INIT")
  cd "$PW_REPO" && export PYTHONPATH="$PW_REPO" PW_VENVS="$PW_HOME/venvs" PATCHWORK_VENVS="$PW_HOME/venvs" \
    PATCHWORK_PY_FF="$PW_HOME/venvs/ff/bin/python" PATCHWORK_PY_DA3="$PW_HOME/venvs/da3/bin/python" HF_HOME="$PW_HOME/hf" \
    PATCHWORK_PY_ANYSPLAT="$PW_HOME/venvs/anysplat/bin/python" ANYSPLAT_ROOT="$PW_HOME/ext/AnySplat"
  # T-017: per-frame points for the X-REF lowop init (written by the point-map wrappers outside the timed stages)
  if [[ "$REFINE_INIT" == *lowop* ]]; then export PW_FRAME_POINTS_MAX="$FRAME_POINTS_MAX"; fi
  local rc=0 s
  for s in "$@"; do
    "$FFPY" -m recon.eval run --sessions "$s" --out "$PW_REPORTS" --methods "$methods" --durations "$DURATIONS" "${extra[@]}" || rc=1
  done
  return $rc
}
s_report() {
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$FFPY" -m recon.eval report --results "$PW_REPORTS" --out "$PW_REPORTS/report.html" --duration 30
}
s_compare_report() {  # T-017: tables without the heavy viewer + the compare page + a 3D page with a few chosen splats
  cd "$PW_REPO" && export PYTHONPATH="$PW_REPO"
  "$FFPY" -m recon.eval report --results "$PW_REPORTS" --out "$PW_REPORTS/report.html" --duration 30 --no-viewer
  "$FFPY" -m tools.open_data.compare_page --results "$PW_REPORTS" --out "$PW_REPORTS/compare.html" --duration 30 \
    --report3d "$PW_REPORTS/report_3d.html"
}

# ------------------------------------------------------------------ L-002 live steps
live_env() {  # the method env's python for both live.run and the resident worker; HF cache; repo on the path
  cd "$PW_REPO" && export PYTHONPATH="$PW_REPO" PW_VENVS="$PW_HOME/venvs" PATCHWORK_VENVS="$PW_HOME/venvs" \
    PATCHWORK_PY_FF="$FFPY" HF_HOME="$PW_HOME/hf" PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}" \
    PYTHONUNBUFFERED=1
}
s_live_weights() {  # the live method's weights into HF_HOME now, so the resident load time is not a download time
  live_env
  local repo="${LIVE_WEIGHTS:-}"
  if [ -z "$repo" ]; then
    repo="$("$FFPY" -c "import sys; from recon.eval.methods import all_specs; print(all_specs()[sys.argv[1]].weights)" "$LIVE_METHOD")"
  fi
  case "$repo" in */*) ;; *) echo "no Hugging Face weights for $LIVE_METHOD ($repo): nothing to fetch"; return 0 ;; esac
  "$FFPY" -c "import sys; from huggingface_hub import snapshot_download as s; print(s(sys.argv[1]))" "$repo"
  du -sh "$HF_HOME" 2>/dev/null || true
}
s_live_probe() {  # resident worker start (ff python) + model load + warm-up + one call on 3 frames; writes reports/live/probe.json
  live_env
  mkdir -p "$PW_REPORTS/live"
  local extra=()
  [ -n "${LIVE_TRUTH:-}" ] && extra+=(--truth "$LIVE_TRUTH")
  [ -n "$LIVE_WEIGHTS" ] && extra+=(--weights "$LIVE_WEIGHTS")
  echo "python=$FFPY PATCHWORK_PY_FF=$PATCHWORK_PY_FF HF_HOME=$HF_HOME session=$LIVE_SESSION"
  { git -C "$PW_REPO" rev-parse HEAD 2>/dev/null && git -C "$PW_REPO" status --short 2>/dev/null | head -20; } > "$PW_REPORTS/live/commit.txt" \
    || cat "$PW_REPO/BUNDLE_INFO.txt" > "$PW_REPORTS/live/commit.txt" 2>/dev/null || echo "unknown" > "$PW_REPORTS/live/commit.txt"
  echo "code: $(head -1 "$PW_REPORTS/live/commit.txt")"
  timeout --kill-after=30 "$(( LIVE_LOAD_TIMEOUT_S + LIVE_CALL_TIMEOUT_S + 60 ))" "$FFPY" -m live.probe --method "$LIVE_METHOD" --device "$LIVE_DEVICE" \
    --session "$LIVE_SESSION" --out "$PW_REPORTS/live/probe.json" --load-timeout "$LIVE_LOAD_TIMEOUT_S" --call-timeout "$LIVE_CALL_TIMEOUT_S" "${extra[@]}"
  local rc=$?
  pkill -f "[l]ive.resident" 2>/dev/null || true
  return $rc
}
live_args() {  # $1 = run name -> LIVE_ARGS[]
  LIVE_ARGS=()
  local warm=(--warm-start "$LIVE_WARM")
  [ "$LIVE_WARM" = 0 ] && warm=()
  case "$1" in
    main) LIVE_ARGS=(--preset balanced "${warm[@]}") ;;
    preview) LIVE_ARGS=(--preset preview "${warm[@]}") ;;
    precise) LIVE_ARGS=(--preset precise "${warm[@]}") ;;
    nowarm) LIVE_ARGS=(--preset balanced) ;;
    drop30) LIVE_ARGS=(--preset balanced "${warm[@]}" --drop "$LIVE_DROP" --seed 0) ;;
  esac
  [ -n "$LIVE_WINDOW" ] && LIVE_ARGS+=(--window "$LIVE_WINDOW")
  [ -n "$LIVE_STRIDE" ] && LIVE_ARGS+=(--stride "$LIVE_STRIDE")
  [ -n "$LIVE_WEIGHTS" ] && LIVE_ARGS+=(--weights "$LIVE_WEIGHTS")
  [ -n "${LIVE_TRUTH:-}" ] && LIVE_ARGS+=(--truth "$LIVE_TRUTH")
  return 0
}
s_live_run() {  # $1 = run name: python -m live.run (resident worker) -> reports/live/<name>/
  live_env
  live_args "$1"
  local rc
  echo "live run $1: ${LIVE_ARGS[*]}"
  timeout --kill-after=30 "$LIVE_RUN_TIMEOUT_S" "$FFPY" -m live.run --session "$LIVE_SESSION" --method "$LIVE_METHOD" --device "$LIVE_DEVICE" \
    --runner resident --out "$PW_REPORTS/live/$1" --label "$1" --call-timeout "$LIVE_CALL_TIMEOUT_S" --load-timeout "$LIVE_LOAD_TIMEOUT_S" \
    "${LIVE_ARGS[@]}"
  rc=$?
  pkill -f "[l]ive.resident" 2>/dev/null || true   # a killed live.run must not leave its server on the GPU
  rm -rf "$PW_REPORTS/live/$1/_work/_stage" "$PW_REPORTS/live/$1/_work/_calls"
  [ $rc -eq 124 ] && echo "TIMEOUT: live.run took longer than LIVE_RUN_TIMEOUT_S=$LIVE_RUN_TIMEOUT_S s"
  return $rc
}
s_live_summary() {
  live_env
  local py="$FFPY"
  [ -x "$py" ] || py="$(command -v python3)"
  "$py" -m live.compare_page --runs "$PW_REPORTS/live" --out "$PW_REPORTS/live" --order "$LIVE_RUNS" --main "${LIVE_RUNS%%,*}"
  cp "$PW_REPORTS/live/live_summary.md" "$LOGS/live_summary.md"   # hf_upload keeps *.md only under logs/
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
  [ -n "$SOFT_FAILED" ] && state="partial:$SOFT_FAILED"
  [ -n "$FAILED" ] && state="failed:$FAILED"
  [ -n "${STOPPED:-}" ] && [ -z "$FAILED" ] && state="stopped:$STOPPED"
  do_upload "$state"
  say "done: $state, ~$(job_cost) USD this job (estimate)"
  [ -n "${STOPPED_FIRST:-}" ] && return 3   # nothing was run: not a success
  [ -n "$FAILED" ] && return 1
  [ -n "$SOFT_FAILED" ] && return 4          # T-017: some independent part failed, the rest is uploaded
  return 0
}
trap 'FAILED="${FAILED:-signal}"; finish; exit 1' INT TERM
finish_exit() { finish; exit $?; }

# T-017 test seam: tests replace step functions (s_bootstrap, s_eval, ...) with stubs to check the step order and the
# independence of the A / B paths without a GPU. Only honoured with NO_UPLOAD=1 (never in a real job that uploads).
if [ -n "${PW_TEST_STUBS:-}" ] && [ "$NO_UPLOAD" = 1 ]; then
  # shellcheck source=/dev/null
  source "$PW_TEST_STUBS"
fi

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
if [ "$STAGE" = one ] || [ "$STAGE" = batch ] || [ "$STAGE" = compare ] || [ "$STAGE" = live ] || { [ "$STAGE" = dry ] && [ "${#SCENE_LIST[@]}" -ge 1 ]; }; then SCENE_RUN=1; fi
SEQ=1
NF=$(awk -F, '{print NF}' <<< "$FRAMES")
PER_SCENE_USD=1.0
[ "$COMPARE_PLAN" = 1 ] && PER_SCENE_USD="${COMPARE_EST_USD:-3.0}"   # T-017: A + B on one scene (see 실행안내 T-017)
[ "$LIVE_PLAN" = 1 ] && PER_SCENE_USD="${LIVE_EST_USD:-1.0}"   # L-002: install + 5 live runs on one scene (see GPU_제출안내)
scene_sessions() {  # $1 = first seq -> session folders in SESSIONS[]
  SESSIONS=()
  local k
  for k in $(seq 0 $((NF - 1))); do SESSIONS+=("$PW_SESSIONS/zz-misc/${SESSION_DATE}_open_$(printf %03d $(($1 + k)))"); done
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
if [ -z "${STOPPED_FIRST:-}" ] && { [ "$STAGE" = install ] || [ "$STAGE" = one ] || [ "$STAGE" = batch ] || [ "$STAGE" = dry ] || [ "$STAGE" = compare ] || [ "$STAGE" = live ]; }; then
  run_step bootstrap s_bootstrap
  [ "$SELFTEST" != none ] && run_step selftest s_selftest
  # T-017: AnySplat env as its own (soft) step in one/batch/install; compare installs it later, after A is uploaded
  if [ "$PHASE2" = 1 ] && [ "$COMPARE_PLAN" != 1 ]; then
    if ! soft_step bootstrap_as s_bootstrap_as && [ -z "$FAILED" ] && [ "$STAGE" != dry ]; then
      METHODS="$(awk -v RS=',' 'NF && $1 != "FF-AS" {printf "%s%s", (n++ ? "," : ""), $1}' <<< "$METHODS" | tr -d '\n')"
      say "AnySplat env failed: FF-AS dropped, methods now $METHODS"
    fi
  fi
fi
# ------------------------------------------------------------------ L-002 live: one scene, resident worker, runs independent
if [ "$LIVE_PLAN" = 1 ] && [ "$SCENE_RUN" = 1 ] && [ -z "${STOPPED_FIRST:-}" ]; then
  scene_sessions "$SEQ"
  LIVE_SESSION="${LIVE_SESSION:-${SESSIONS[0]}}"   # one session (first FRAMES value); LIVE_SESSION = test seam
  soft_step live_weights s_live_weights
  IFS=',' read -r -a _live_runs <<< "$LIVE_RUNS"
  if ! run_step live_probe s_live_probe; then
    for _r in "${_live_runs[@]}"; do skip_step "live_$_r" "live_probe failed (see logs/live_probe.log, reports/live/probe.json)"; done
  else
    for _r in "${_live_runs[@]}"; do
      if [ "$STAGE" != dry ] && over_budget_or_time "$LIVE_RUN_EST_USD"; then
        STOPPED="budget_or_deadline_before_live_$_r"; skip_step "live_$_r" "budget / deadline"; continue
      fi
      soft_step "live_$_r" s_live_run "$_r"
    done
  fi
  # the summary also runs after a failed probe or failed runs: it lists what is missing (logs are uploaded either way)
  if [ "$FAILED" = live_probe ]; then
    _f="$FAILED"; FAILED=""; soft_step live_summary s_live_summary; FAILED="$_f"
  else
    soft_step live_summary s_live_summary
  fi
  finish_exit
fi
# ------------------------------------------------------------------ T-017 compare: one scene, A then B, independent
if [ "$COMPARE_PLAN" = 1 ] && [ "$SCENE_RUN" = 1 ] && [ -z "${STOPPED_FIRST:-}" ]; then
  h="${SCENE_LIST[0]}"; short="${h:0:8}"
  scene_sessions "$SEQ"
  SESSIONS=("${SESSIONS[0]}")   # one session (first FRAMES value)
  if soft_step "eval_ff_$short" s_eval "$METHODS_A_FF" "${SESSIONS[@]}"; then
    soft_step "eval_refine_$short" s_eval X-REF "${SESSIONS[@]}"
  else
    [ -z "$FAILED" ] && skip_step "eval_refine_$short" "eval_ff_$short failed"
  fi
  soft_step "report_a_$short" s_compare_report
  [ "$STAGE" != dry ] && do_upload "running:after_A"
  if [ "$PHASE2" = 1 ]; then
    if [ "$STAGE" != dry ] && [ "$DEADLINE_MIN" -gt 0 ] && [ $(( $(elapsed_s) / 60 )) -ge "$DEADLINE_MIN" ]; then
      STOPPED="deadline_before_B"; say "STOP: DEADLINE_MIN=$DEADLINE_MIN reached before the AnySplat install (A is uploaded)"
    elif over_budget_or_time "${B_EST_USD:-1.2}"; then
      STOPPED="budget_before_B"
    else
      if soft_step bootstrap_as s_bootstrap_as; then
        soft_step "eval_as_$short" s_eval FF-AS "${SESSIONS[@]}"
      else
        [ -z "$FAILED" ] && skip_step "eval_as_$short" "bootstrap_as failed"
      fi
      soft_step "report_$short" s_compare_report
    fi
  fi
  finish_exit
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
    run_step "eval_$short" s_eval "$METHODS" "${SESSIONS[@]}" && run_step "report_$short" s_report
    SEQ=$((SEQ + NF))
    [ -n "$FAILED" ] && break
    [ "$STAGE" != dry ] && PER_SCENE_USD=$(awk -v s="$(( $(date +%s) - t_scene ))" -v p="$PRICE_PER_H" 'BEGIN{printf "%.2f", s*p/3600}')
    [ "$STAGE" = batch ] && do_upload "running:after_${short}"
  done
fi
finish
exit $?
