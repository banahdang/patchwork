#!/usr/bin/env bash
# T-013: entry point INSIDE a Hugging Face Job (public DL3DV data only). HUB submits the job; nothing here submits jobs.
#
#   STAGE=dry|smoke|install|one|batch|compare|live|serve  bash hf_job_entry.sh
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
#   live     L-002/L-003: one contiguous session per scene of SCENES (first FRAMES value, default 60 frames, SAMPLING default contig):
#            first scene fetch -> convert -> guard -> bootstrap (ff env only, no weight prefetch) -> live_weights (the live
#            method's weights into HF_HOME, soft) -> live_probe (resident worker start + warm-up + one call; a failure stops here)
#            -> one soft step per LIVE_RUNS entry (python -m live.run --runner resident -> reports/live/<hash8>/<run>/), then every
#            further scene (soft: fetch, convert, guard, LIVE_RUNS_MORE), then live_grid (LIVE_GRID settings on the first scene, one
#            model load), then live_summary (live_summary.md/.csv, live_compare.html). Results are uploaded after every run
#            (state running:after_<step>). Upload under runs/<RUN_TAG> (default live-<UTC>).
#            With DRY_LIVE=1 and STAGE=dry the live step plan is printed.
#
#   serve    L-007: live server for a real phone. env -> unpack -> base -> cloudflared (pinned, sha256) -> [gpu: bootstrap + weights as in live]
#            -> python -m live.net.serve (random key, quick tunnel, self check through the public address, sessions, end). Its output IS
#            the job log: look for PHONE_URL= SELFCHECK= SESSION. No SCENES. Photos stay on this machine's disk and are deleted after each
#            session; runs/serve-<tag>/ gets numbers and point maps only (tools/open_data/serve_upload.py refuses anything else).
#            With DRY_SERVE=1 and STAGE=dry the serve step plan is printed.
#            Not started (exit 3) when SPENT_USD + JOB_TIMEOUT_MIN / 60 x PRICE_PER_H (gpu 1.80, cpu 0.01) would pass BUDGET_CAP_USD.
#            OUT_REPO must exist and be private: it is not created. Start this file with `exec bash ...` at the end of the job
#            command, so that it gets the platform's signals: SIGTERM / SIGINT end the session, delete the photos and upload the numbers.
#
# L-007 settings (STAGE=serve):
#   SERVE_MODE=cpu|gpu     cpu = synthetic stand-in (checks camera, transport and page; the 3D is NOT the camera's), gpu = LIVE_METHOD
#   SERVE_MINUTES=10       time for phones after the self check; 0 = self check only
#   JOB_TIMEOUT_MIN=60     the platform timeout of this job: everything ends 6 min before it
#   SERVE_SESSION_S=300    longest session   SERVE_T2=0  1 = refine segments in the pauses of T1, the rest after the session (one more GPU process)
#   SERVE_T2_WAIT_S=1      while somebody films, a refinement piece without an answer for this long is given up and T2 is off for that session
#   SERVE_ACCURACY=0       1 = after each session one batch call on its keyframes, live against batch (self-consistency, no ground truth),
#                          at most 60 s, then the photos are deleted
#   CLOUDFLARED_VERSION / CLOUDFLARED_SHA256 / CLOUDFLARED_URL   CLOUDFLARED_BIN = a binary that is already there
#   SERVE_PRESETS=preview,balanced,precise   what a session may choose in its hello (L-010); empty = only the server's own
#   SERVE_PREVIEW=4        quick preview of 4 frames between two windows (provisional points, yellow on the phone); empty / 0 = off
#   When the windows cannot keep up they queue (LIVE_LATE_POLICY=wait, as everywhere; drop = skip to the newest keyframes, but keep those
#   that only a transport stall delayed); load and skipped windows are in the SESSION lines and on the phone's last screen
#   LIVE_PREVIEW_FIRST=2   with a preview: first provisional points from so many keyframes, before the first window (0 = off)
#   LIVE_START_FAST=0      1 = until the first map a keyframe every 0.4 s even if the picture hardly changes (other keyframes, another map)
#   SERVE_PUBLIC=cloudflared   local = test path without a tunnel (only with NO_UPLOAD=1)
#
# L-002 settings (STAGE=live):
#   LIVE_RUNS=main,seg,anchor,seg10,seg600,seg10x600,balseg   runs of the first scene, any subset of (all at the wrapper's own
#       input size)
#       main = the default preset preview (10/2, accel fast; before L-008 r2: 10/5 without) + warm start + --diag (oracle, per-window errors, alignment replay,
#              harness-equivalent call) + timeline
#       seg = preview + T2 beside the stream (segments of 20 keyframes or 12 s, 300 steps, L-005) + timeline with the segment pictures;
#       seg10 = seg with 10 keyframes, seg600 = seg with 600 steps, seg10x600 = both, balseg = seg on the balanced preset,
#       anchor = main with LIVE_ANCHORS older keyframes in every full window, balanced = balanced (15/7) + --diag,
#       preview = main without a page, prevauto = preview with --align auto, prevpose = preview with --align pose,
#       dense15 = balanced with sensitivity 0.5 (keyframes twice as often), precise = precise preset (20/9),
#       t2 = preview without the harness's held-out frames, then live.refine (one short optimisation AFTER the stream, soft),
#       alignpts = main with --align points, nowarm = main without warm start, drop30 = main with LIVE_DROP frame loss,
#       final = L-012: the live run, the calculation after the session and the mesh of both, against the reference poses; numbers and renders only
#               LIVE_FINAL_CALLS=60,100 (frames per call)  LIVE_FINAL_QUALITY=standard  LIVE_FINAL_TIMEOUT_S=900
#       native = main with --input-long-side 0 (the same as main since L-004)
#   LIVE_RUNS_MORE=main,seg,anchor   runs of every further scene (empty string = none)
#   LIVE_ANCHORS=1
#   LIVE_T2_STEPS=300,1000  LIVE_T2_STEPS_MORE=300 (further scenes)  LIVE_T2_TIMEOUT_S=600
#   LIVE_GRID=window:stride:long_side,...   settings grid on the first scene (empty string = none)
#   LIVE_METHOD=FF-MA  LIVE_DEVICE=cuda  LIVE_WARM=3 (first map from 3 keyframes)  LIVE_DROP=0.3  LIVE_WINDOW= LIVE_STRIDE= (preset)
#   LIVE_WEIGHTS=      (empty = the wrapper default, facebook/map-anything; e.g. facebook/map-anything-apache)
#   LIVE_CALL_TIMEOUT_S=300  LIVE_LOAD_TIMEOUT_S=600  LIVE_RUN_TIMEOUT_S=480 (whole live.run, shell timeout; a run takes about 70 s)
#   LIVE_GRID_TIMEOUT_S=900  LIVE_RUN_EST_USD=0.05  UPLOAD_TIMEOUT_S=180 (each upload)
#   DEADLINE_MIN: default 40 for this stage. No step starts after it, so the job ends before DEADLINE_MIN + 15 (the longest step)
#   + 1 (kill) + 2 x 3 (uploads) min: keep the platform timeout at DEADLINE_MIN + 25 or more.
# L-008 settings (latency). For every live.run of STAGE=live and for the server of STAGE=serve; empty = the preset (10/2, accel fast).
# The run before that default: LIVE_WINDOW=10 LIVE_STRIDE=5 LIVE_ACCEL=off. All of them are checked before the first step (live.options):
#   LIVE_ACCEL=fast|off|... (recon.eval.methods.accel)  LIVE_PREVIEW=4 LIVE_PREVIEW_ANCHORS=2 LIVE_PREVIEW_EVERY=1 (quick preview between windows)
#   LIVE_LATE_POLICY=wait|drop  LIVE_KF_S=0.5 (a keyframe every so many seconds)  LIVE_SEND_FORMAT=full|compact  LIVE_SEND_MAX_POINTS=40000
#   (LIVE_WINDOW / LIVE_STRIDE above also reach the server)
# STAGE=live only, the comparison (live.lat_grid: many settings, one model load per scene; the first setting is the baseline):
#   LIVE_LAT_GRID=10:5,10:5+fast,8:4+fast+pv4,...   every scene; empty = no comparison
#   LIVE_LAT_FIRST=10:5+fast+compile                 more settings for the first scene only
#   LIVE_LAT_CURVE=3,4,6,8,10  frames per call of the inference time curve, first scene (empty string = none)
#   LIVE_LAT_KF_S=0.5  LIVE_LAT_TIMEOUT_S=900 (each scene)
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
SERVE_PLAN=0
[ "$STAGE" = serve ] && SERVE_PLAN=1
[ "$STAGE" = dry ] && [ "${DRY_SERVE:-0}" = 1 ] && SERVE_PLAN=1
if [ "$SERVE_PLAN" = 1 ]; then
  SERVE_MODE="${SERVE_MODE:-}"
  RUN_TAG="${RUN_TAG:-$(date -u +%Y%m%dT%H%M%S)}"; RUN_TAG="serve-${RUN_TAG#serve-}"   # one folder per run, easy to delete
  UPLOAD_TIMEOUT_S="${UPLOAD_TIMEOUT_S:-180}"
  [ "$SERVE_MODE" = cpu ] && PRICE_PER_H="${PRICE_PER_H:-0.01}"
fi
LIVE_PLAN=0
[ "$STAGE" = live ] && LIVE_PLAN=1
[ "$STAGE" = dry ] && [ "${DRY_LIVE:-0}" = 1 ] && LIVE_PLAN=1
if [ "$LIVE_PLAN" = 1 ]; then   # L-002: one contiguous 2 fps segment unless set
  SAMPLING="${SAMPLING:-contig}"
  FRAMES="${FRAMES:-60}"
  DEADLINE_MIN="${DEADLINE_MIN:-40}"
  UPLOAD_TIMEOUT_S="${UPLOAD_TIMEOUT_S:-180}"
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
LIVE_RUNS="${LIVE_RUNS:-main,seg,anchor,seg10,seg600,seg10x600,balseg}"
LIVE_RUNS_MORE="${LIVE_RUNS_MORE-main,seg,anchor}"
LIVE_ANCHORS="${LIVE_ANCHORS:-1}"
LIVE_T2_STEPS="${LIVE_T2_STEPS:-300,1000}"
LIVE_T2_STEPS_MORE="${LIVE_T2_STEPS_MORE:-300}"
LIVE_T2_TIMEOUT_S="${LIVE_T2_TIMEOUT_S:-600}"
LIVE_GRID="${LIVE_GRID-10:5:518,15:7:518,20:9:518}"
LIVE_METHOD="${LIVE_METHOD:-FF-MA}"
LIVE_DEVICE="${LIVE_DEVICE:-cuda}"
LIVE_WARM="${LIVE_WARM:-3}"
LIVE_DROP="${LIVE_DROP:-0.3}"
LIVE_WINDOW="${LIVE_WINDOW:-}"
LIVE_STRIDE="${LIVE_STRIDE:-}"
LIVE_WEIGHTS="${LIVE_WEIGHTS:-}"
LIVE_CALL_TIMEOUT_S="${LIVE_CALL_TIMEOUT_S:-300}"
LIVE_LOAD_TIMEOUT_S="${LIVE_LOAD_TIMEOUT_S:-600}"
LIVE_RUN_TIMEOUT_S="${LIVE_RUN_TIMEOUT_S:-480}"
LIVE_FINAL_CALLS="${LIVE_FINAL_CALLS:-60,100}"; LIVE_FINAL_QUALITY="${LIVE_FINAL_QUALITY:-standard}"; LIVE_FINAL_TIMEOUT_S="${LIVE_FINAL_TIMEOUT_S:-900}"   # L-012
LIVE_GRID_TIMEOUT_S="${LIVE_GRID_TIMEOUT_S:-900}"
LIVE_RUN_EST_USD="${LIVE_RUN_EST_USD:-0.05}"
LIVE_ACCEL="${LIVE_ACCEL:-}"
LIVE_PREVIEW="${LIVE_PREVIEW:-}"
LIVE_PREVIEW_ANCHORS="${LIVE_PREVIEW_ANCHORS:-}"
LIVE_PREVIEW_EVERY="${LIVE_PREVIEW_EVERY:-}"
LIVE_LATE_POLICY="${LIVE_LATE_POLICY:-}"
LIVE_PREVIEW_FIRST="${LIVE_PREVIEW_FIRST:-}"; LIVE_START_FAST="${LIVE_START_FAST:-}"   # L-009
LIVE_KF_S="${LIVE_KF_S:-}"
LIVE_SEND_FORMAT="${LIVE_SEND_FORMAT:-}"
LIVE_SEND_MAX_POINTS="${LIVE_SEND_MAX_POINTS:-}"
LIVE_LAT_GRID="${LIVE_LAT_GRID:-}"
LIVE_LAT_FIRST="${LIVE_LAT_FIRST:-}"
LIVE_LAT_CURVE="${LIVE_LAT_CURVE-3,4,6,8,10}"
LIVE_LAT_KF_S="${LIVE_LAT_KF_S:-0.5}"
LIVE_LAT_TIMEOUT_S="${LIVE_LAT_TIMEOUT_S:-900}"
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
SERVE_PREVIEW="${SERVE_PREVIEW:-}"
if [ "$SERVE_PLAN" = 1 ] && [ -n "$SERVE_PREVIEW" ]; then
  [[ "$SERVE_PREVIEW" =~ ^[0-9]+$ ]] || { echo "ERROR: SERVE_PREVIEW must be empty or a whole number of frames like 4 (got '$SERVE_PREVIEW')" >&2; exit 2; }
  [ -z "$LIVE_PREVIEW" ] || [ "$LIVE_PREVIEW" = "$SERVE_PREVIEW" ] || { echo "ERROR: SERVE_PREVIEW=$SERVE_PREVIEW and LIVE_PREVIEW=$LIVE_PREVIEW differ: set one of them" >&2; exit 2; }
  LIVE_PREVIEW="$SERVE_PREVIEW"
fi
LIVE_OPTS=()   # L-008: the latency settings as arguments of live.run / live.net.serve; empty when none is set
if [ "$LIVE_PLAN" = 1 ] || [ "$SERVE_PLAN" = 1 ]; then
  [ -z "$LIVE_ACCEL" ] || [[ "$LIVE_ACCEL" =~ ^[a-z0-9_]+(\+[a-z0-9_]+)*$ ]] || { echo "ERROR: LIVE_ACCEL must be off or switches joined with + like fast or prep+direct (got '$LIVE_ACCEL')" >&2; exit 2; }
  for _v in LIVE_PREVIEW LIVE_PREVIEW_ANCHORS LIVE_PREVIEW_EVERY LIVE_PREVIEW_FIRST LIVE_SEND_MAX_POINTS; do
    [ -z "${!_v}" ] || [[ "${!_v}" =~ ^[0-9]+$ ]] || { echo "ERROR: $_v must be empty or a whole number (got '${!_v}')" >&2; exit 2; }
  done
  case "$LIVE_START_FAST" in ""|0) ;; 1) LIVE_OPTS+=(--start-fast) ;; *) echo "ERROR: LIVE_START_FAST must be 0 or 1 (got '$LIVE_START_FAST')" >&2; exit 2 ;; esac
  for _v in LIVE_KF_S LIVE_LAT_KF_S; do
    [ -z "${!_v}" ] || [[ "${!_v}" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "ERROR: $_v must be seconds like 0.5 (got '${!_v}')" >&2; exit 2; }
  done
  case "$LIVE_LATE_POLICY" in ""|wait|drop) ;; *) echo "ERROR: LIVE_LATE_POLICY must be wait or drop (got '$LIVE_LATE_POLICY')" >&2; exit 2 ;; esac
  case "$LIVE_SEND_FORMAT" in ""|full|compact) ;; *) echo "ERROR: LIVE_SEND_FORMAT must be full or compact (got '$LIVE_SEND_FORMAT')" >&2; exit 2 ;; esac
  for _v in "accel $LIVE_ACCEL" "preview $LIVE_PREVIEW" "preview-anchors $LIVE_PREVIEW_ANCHORS" "preview-every $LIVE_PREVIEW_EVERY" "preview-first $LIVE_PREVIEW_FIRST" "late-policy $LIVE_LATE_POLICY" \
            "kf-interval $LIVE_KF_S" "send-format $LIVE_SEND_FORMAT" "send-max-points $LIVE_SEND_MAX_POINTS"; do
    [ -z "${_v#* }" ] || LIVE_OPTS+=("--${_v%% *}" "${_v#* }")
  done
fi
if [ "$LIVE_PLAN" = 1 ]; then
  for _v in LIVE_LAT_GRID LIVE_LAT_FIRST; do
    [ -z "${!_v}" ] || [[ "${!_v}" =~ ^[0-9]+:[0-9]+(:[0-9]+)?(\+[a-z0-9_.]+)*(,[0-9]+:[0-9]+(:[0-9]+)?(\+[a-z0-9_.]+)*)*$ ]] \
      || { echo "ERROR: $_v must be empty or window:stride[:side][+switch...],... like 10:5,8:4+fast+pv4 (got '${!_v}')" >&2; exit 2; }
  done
  [ -z "$LIVE_LAT_FIRST" ] || [ -n "$LIVE_LAT_GRID" ] || { echo "ERROR: LIVE_LAT_FIRST needs LIVE_LAT_GRID" >&2; exit 2; }
  [ -z "$LIVE_LAT_CURVE" ] || [[ "$LIVE_LAT_CURVE" =~ ^[0-9]+(,[0-9]+)*$ ]] || { echo "ERROR: LIVE_LAT_CURVE must be empty or frame counts like 3,4,6,8,10 (got '$LIVE_LAT_CURVE')" >&2; exit 2; }
  _names='(main|alignpts|preview|prevauto|prevpose|t2|dense15|precise|nowarm|drop30|native|balanced|seg|seg10|seg600|seg10x600|balseg|anchor|final)'
  [[ "$LIVE_RUNS" =~ ^$_names(,$_names)*$ ]] \
    || { echo "ERROR: LIVE_RUNS must be a comma list of main|alignpts|preview|prevauto|prevpose|t2|dense15|precise|nowarm|drop30|native|balanced|seg|seg10|seg600|seg10x600|balseg|anchor|final (got '$LIVE_RUNS')" >&2; exit 2; }
  [ -z "$LIVE_RUNS_MORE" ] || [[ "$LIVE_RUNS_MORE" =~ ^$_names(,$_names)*$ ]] \
    || { echo "ERROR: LIVE_RUNS_MORE must be empty or a comma list like LIVE_RUNS (got '$LIVE_RUNS_MORE')" >&2; exit 2; }
  for _v in LIVE_T2_STEPS LIVE_T2_STEPS_MORE; do
    [[ "${!_v}" =~ ^[1-9][0-9]{0,3}(,[1-9][0-9]{0,3})*$ ]] || { echo "ERROR: $_v must be steps 1..9999 like 300,1000 (got '${!_v}')" >&2; exit 2; }
  done
  [ -z "$LIVE_GRID" ] || [[ "$LIVE_GRID" =~ ^[0-9]+:[0-9]+:[0-9]+(,[0-9]+:[0-9]+:[0-9]+)*$ ]] \
    || { echo "ERROR: LIVE_GRID must be empty or window:stride:long_side,... (got '$LIVE_GRID')" >&2; exit 2; }
  [[ "$LIVE_METHOD" =~ ^[A-Z0-9-]+$ ]] || { echo "ERROR: LIVE_METHOD must be one method code (got '$LIVE_METHOD')" >&2; exit 2; }
  [[ "$LIVE_WARM" =~ ^[0-9]+$ ]] && { [ "$LIVE_WARM" = 0 ] || [ "$LIVE_WARM" -ge 2 ]; } \
    || { echo "ERROR: LIVE_WARM must be 0 (off) or a whole number >= 2 (got '$LIVE_WARM')" >&2; exit 2; }
  [[ "$LIVE_DROP" =~ ^0?\.[0-9]+$|^0$ ]] || { echo "ERROR: LIVE_DROP must be a fraction 0..<1 (got '$LIVE_DROP')" >&2; exit 2; }
  [[ "$LIVE_ANCHORS" =~ ^[1-9]$ ]] || { echo "ERROR: LIVE_ANCHORS must be 1..9 (got '$LIVE_ANCHORS')" >&2; exit 2; }
  for _v in LIVE_WINDOW LIVE_STRIDE; do
    [ -z "${!_v}" ] || [[ "${!_v}" =~ ^[0-9]+$ ]] || { echo "ERROR: $_v must be empty or a whole number (got '${!_v}')" >&2; exit 2; }
  done
  [[ "$LIVE_FINAL_CALLS" =~ ^[1-9][0-9]{1,2}(,[1-9][0-9]{1,2})*$ ]] || { echo "ERROR: LIVE_FINAL_CALLS must be frames per call like 60,100 (got '$LIVE_FINAL_CALLS')" >&2; exit 2; }
  case "$LIVE_FINAL_QUALITY" in draft|standard|fine) ;; *) echo "ERROR: LIVE_FINAL_QUALITY must be draft, standard or fine (got '$LIVE_FINAL_QUALITY')" >&2; exit 2 ;; esac
  for _v in LIVE_FINAL_TIMEOUT_S LIVE_CALL_TIMEOUT_S LIVE_LOAD_TIMEOUT_S LIVE_RUN_TIMEOUT_S LIVE_GRID_TIMEOUT_S LIVE_LAT_TIMEOUT_S LIVE_T2_TIMEOUT_S UPLOAD_TIMEOUT_S; do
    [[ "${!_v}" =~ ^[0-9]+$ ]] && [ "${!_v}" -ge 10 ] || { echo "ERROR: $_v must be whole seconds >= 10 (got '${!_v}')" >&2; exit 2; }
  done
  FRAMES="${FRAMES%%,*}"
  DURATIONS=30
  METHODS="$LIVE_METHOD"
  SELFTEST=none
  PW_BOOT_ENVS=ff
  BOOT_ARGS+=(--no-weights)   # only the live method's weights are fetched (step live_weights)
fi
if [ "$SERVE_PLAN" = 1 ]; then
  SERVE_MINUTES="${SERVE_MINUTES:-10}"; JOB_TIMEOUT_MIN="${JOB_TIMEOUT_MIN:-60}"; SERVE_SESSION_S="${SERVE_SESSION_S:-300}"; SERVE_T2="${SERVE_T2:-0}"; SERVE_ACCURACY="${SERVE_ACCURACY:-0}"; SERVE_T2_WAIT_S="${SERVE_T2_WAIT_S:-1}"
  SERVE_PUBLIC="${SERVE_PUBLIC:-cloudflared}"; SERVE_PRESETS="${SERVE_PRESETS-preview,balanced,precise}"
  # sha256 from the release notes of cloudflare/cloudflared 2026.10.7 (2026-10-30)
  CLOUDFLARED_VERSION="${CLOUDFLARED_VERSION:-2026.10.7}"
  CLOUDFLARED_SHA256="${CLOUDFLARED_SHA256:-1f99fb518b83dec2ba8d870a7cc991d82a77e6196295a3d2754ba17ab9f91872}"
  CLOUDFLARED_URL="${CLOUDFLARED_URL:-https://github.com/cloudflare/cloudflared/releases/download/$CLOUDFLARED_VERSION/cloudflared-linux-amd64}"
  CLOUDFLARED_BIN="${CLOUDFLARED_BIN:-}"
  case "$SERVE_MODE" in cpu|gpu) ;; *) echo "ERROR: SERVE_MODE must be cpu or gpu (got '$SERVE_MODE')" >&2; exit 2 ;; esac
  case "$SERVE_ACCURACY" in 0|1) ;; *) echo "ERROR: SERVE_ACCURACY must be 0 or 1 (got '$SERVE_ACCURACY')" >&2; exit 2 ;; esac
  [[ "$SERVE_PRESETS" =~ ^((preview|balanced|precise)(,(preview|balanced|precise))*)?$ ]] || { echo "ERROR: SERVE_PRESETS must be names out of preview,balanced,precise joined with commas, or empty (got '$SERVE_PRESETS')" >&2; exit 2; }
  case "$SERVE_T2" in 0|1) ;; *) echo "ERROR: SERVE_T2 must be 0 or 1 (got '$SERVE_T2')" >&2; exit 2 ;; esac
  [[ "$SERVE_T2_WAIT_S" =~ ^([1-9]|1[0-9]|20)$ ]] || { echo "ERROR: SERVE_T2_WAIT_S must be a whole number from 1 to 20 (got '$SERVE_T2_WAIT_S')" >&2; exit 2; }
  for _v in SERVE_MINUTES JOB_TIMEOUT_MIN SERVE_SESSION_S; do
    [[ "${!_v}" =~ ^[0-9]+$ ]] || { echo "ERROR: $_v must be a whole number (got '${!_v}')" >&2; exit 2; }
  done
  [ "$JOB_TIMEOUT_MIN" -ge 10 ] || { echo "ERROR: JOB_TIMEOUT_MIN must be at least 10 (got '$JOB_TIMEOUT_MIN')" >&2; exit 2; }
  [ "$SERVE_SESSION_S" -ge 20 ] || { echo "ERROR: SERVE_SESSION_S must be at least 20 (got '$SERVE_SESSION_S')" >&2; exit 2; }
  [[ "$RUN_TAG" =~ ^serve-[A-Za-z0-9_.-]+$ ]] || { echo "ERROR: RUN_TAG: letters, digits, _ . - only (got '$RUN_TAG')" >&2; exit 2; }
  case "$SERVE_PUBLIC" in
    cloudflared) ;;
    local) [ "$NO_UPLOAD" = 1 ] || { echo "ERROR: SERVE_PUBLIC=local is a test path (needs NO_UPLOAD=1)" >&2; exit 2; } ;;
    *) echo "ERROR: SERVE_PUBLIC must be cloudflared or local (got '$SERVE_PUBLIC')" >&2; exit 2 ;;
  esac
  SELFTEST=none
  PW_BOOT_ENVS=ff
  BOOT_ARGS+=(--no-weights)
fi
if [ "$LIVE_PLAN" = 1 ] || [ "$SERVE_PLAN" = 1 ]; then   # the values themselves, by the code that will read them (standard library only)
  _root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  [ -f "$_root/live/options.py" ] || _root="$PW_REPO"
  _chk=("${LIVE_OPTS[@]}" ${LIVE_WINDOW:+--window "$LIVE_WINDOW"} ${LIVE_STRIDE:+--stride "$LIVE_STRIDE"})
  if [ "$LIVE_PLAN" = 1 ]; then
    _presets=preview
    [[ ",$LIVE_RUNS,$LIVE_RUNS_MORE," =~ ,(balanced|balseg|dense15), ]] && _presets+=,balanced
    [[ ",$LIVE_RUNS,$LIVE_RUNS_MORE," == *,precise,* ]] && _presets+=,precise
    _chk+=(--presets "$_presets" --warm "$LIVE_WARM" --l003-grid "$LIVE_GRID" --grid "$LIVE_LAT_GRID${LIVE_LAT_FIRST:+,$LIVE_LAT_FIRST}" --grid-kf "$LIVE_LAT_KF_S" --curve "$LIVE_LAT_CURVE")
    [[ ",$LIVE_RUNS,$LIVE_RUNS_MORE," == *,anchor,* ]] && _chk+=(--anchors "$LIVE_ANCHORS")
  else
    _chk+=(--warm 3)
    [ -n "$LIVE_PREVIEW" ] && [ "$LIVE_PREVIEW" != 0 ] && [ -z "$LIVE_PREVIEW_FIRST" ] && _chk+=(--preview-first 2)
  fi
  if [ ! -f "$_root/live/options.py" ]; then
    LIVE_CHECK="NOT checked: no code next to this script yet"; echo "WARNING: live settings $LIVE_CHECK" >&2
  elif ! LIVE_CHECK="$(cd "$_root" && PYTHONPATH="$_root" PYTHONDONTWRITEBYTECODE=1 python3 -m live.options "${_chk[@]}" 2>&1)"; then
    echo "ERROR: live settings: $(tail -1 <<< "$LIVE_CHECK")" >&2; exit 2
  fi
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
case "$STAGE" in dry|smoke|install|one|batch|compare|live|serve) ;; *) usage_error "STAGE must be dry|smoke|install|one|batch|compare|live|serve (got '${STAGE}')" ;; esac
case "$DATASET" in DL3DV/DL3DV-Benchmark|DL3DV/DL3DV-10K-Sample) ;; *) usage_error "DATASET '$DATASET' is not an allowed public dataset" ;; esac
case "$SELFTEST" in full|quick|none) ;; *) usage_error "SELFTEST must be full|quick|none" ;; esac
IFS=',' read -r -a SCENE_LIST <<< "$SCENES"
for h in "${SCENE_LIST[@]}"; do
  [[ "$h" =~ ^[0-9a-f]{64}$ ]] || usage_error "SCENES: '$h' is not a 64-hex DL3DV scene hash"
done
[ "$DIAG_ONLY" = 1 ] && [ "${#SCENE_LIST[@]}" -gt 1 ] && SCENE_LIST=("${SCENE_LIST[0]}")   # DIAG_ONLY: one scene
[ "$COMPARE_PLAN" = 1 ] && [ "${#SCENE_LIST[@]}" -gt 1 ] && SCENE_LIST=("${SCENE_LIST[0]}")   # compare: one scene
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
  [ "$LIVE_PLAN" = 1 ] && echo "live: runs=$LIVE_RUNS runs_more=${LIVE_RUNS_MORE:-none} grid=${LIVE_GRID:-none} t2_steps=$LIVE_T2_STEPS/$LIVE_T2_STEPS_MORE method=$LIVE_METHOD device=$LIVE_DEVICE warm=$LIVE_WARM anchors=$LIVE_ANCHORS drop=$LIVE_DROP window=${LIVE_WINDOW:-preset} stride=${LIVE_STRIDE:-preset} weights=${LIVE_WEIGHTS:-default} timeouts call/load/run=$LIVE_CALL_TIMEOUT_S/$LIVE_LOAD_TIMEOUT_S/$LIVE_RUN_TIMEOUT_S s grid=$LIVE_GRID_TIMEOUT_S s t2=$LIVE_T2_TIMEOUT_S s upload=$UPLOAD_TIMEOUT_S s"
  [ "$LIVE_PLAN" = 1 ] && [ -n "$LIVE_LAT_GRID" ] && echo "live latency grid: every scene $LIVE_LAT_GRID first scene ${LIVE_LAT_FIRST:-nothing more} curve=${LIVE_LAT_CURVE:-none} keyframe every ${LIVE_LAT_KF_S} s timeout $LIVE_LAT_TIMEOUT_S s"
  [ -n "${LIVE_CHECK:-}" ] && echo "live settings: $LIVE_CHECK"
  [ "${#LIVE_OPTS[@]}" -gt 0 ] && echo "live latency options: ${LIVE_OPTS[*]}"
  [ "$SERVE_PLAN" = 1 ] && echo "serve: mode=$SERVE_MODE minutes=$SERVE_MINUTES job_timeout_min=$JOB_TIMEOUT_MIN session_s=$SERVE_SESSION_S t2=$SERVE_T2 accuracy=$SERVE_ACCURACY session_presets=${SERVE_PRESETS:-none} public=$SERVE_PUBLIC cloudflared=$CLOUDFLARED_VERSION"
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
  local lim=()
  [ -n "${UPLOAD_TIMEOUT_S:-}" ] && lim=(timeout --kill-after=10 "$UPLOAD_TIMEOUT_S")   # L-003: a hanging upload must not eat the job
  (cd "$PW_REPO" && "${lim[@]}" "$py" -m tools.open_data.hf_upload --run "$RUN" --repo "$OUT_REPO" --tag "$RUN_TAG") >> "$LOGS/upload.log" 2>&1 \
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
  local rc=0 lim=$(( LIVE_LOAD_TIMEOUT_S + LIVE_CALL_TIMEOUT_S + 60 ))
  timeout --kill-after=30 "$lim" "$FFPY" -m live.probe --method "$LIVE_METHOD" --device "$LIVE_DEVICE" \
    --session "$LIVE_SESSION" --out "$PW_REPORTS/live/probe.json" --load-timeout "$LIVE_LOAD_TIMEOUT_S" --call-timeout "$LIVE_CALL_TIMEOUT_S" "${extra[@]}" \
    || rc=$?
  live_cleanup "$PW_REPORTS/live/_probe" "$rc" "live.probe" "$lim"
  return $rc
}
# L-003 (QA L-002 M1, L4): the steps run under `set -e`, so the command must be `cmd || rc=$?`; this then runs after success,
# failure and timeout alike. Only the server this run started is stopped: its pid is in <work>/resident_worker.pid (removed by the
# client when it closed the server itself), and the pid must still be a live.resident process.
live_cleanup() {  # $1 = work folder, $2 = exit code, $3 = what, $4 = limit in s
  local f pid
  for f in "$1/resident_worker.pid" "$1/refine_worker.pid"; do   # L-005: the T2 worker has its own process
    [ -f "$f" ] || continue
    pid="$(cat "$f" 2>/dev/null || true)"
    if [[ "$pid" =~ ^[0-9]+$ ]] && grep -qaE "live\.(resident|refiner)" "/proc/$pid/cmdline" 2>/dev/null; then
      echo "cleanup: stopping the resident worker left behind (pid $pid)"
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$f"
  done
  rm -rf "$1/_stage" "$1/_calls" "$1/t2seg"
  if [ "$2" -eq 124 ]; then echo "TIMEOUT: $3 took longer than $4 s"; fi
  if [ "$2" -eq 137 ]; then echo "TIMEOUT or out of memory: $3 was killed (exit 137; limit $4 s + 30 s)"; fi
  return 0
}
live_args() {  # $1 = run name -> LIVE_ARGS[]
  LIVE_ARGS=()
  local warm=(--warm-start "$LIVE_WARM")
  [ "$LIVE_WARM" = 0 ] && warm=()
  case "$1" in
    main) LIVE_ARGS=(--preset preview "${warm[@]}" --diag) ;;   # L-005: the default preset, T1 only, with a timeline page
    balanced) LIVE_ARGS=(--preset balanced "${warm[@]}" --diag --no-page) ;;
    # L-005: T2 beside the stream; seg = default segments (20 keyframes or 12 s, 300 steps), the only one with a page
    seg) LIVE_ARGS=(--preset preview "${warm[@]}" --t2-segments) ;;
    seg10) LIVE_ARGS=(--preset preview "${warm[@]}" --t2-segments --seg-keyframes 10 --no-page) ;;
    seg600) LIVE_ARGS=(--preset preview "${warm[@]}" --t2-segments --t2-steps 600 --no-page) ;;
    seg10x600) LIVE_ARGS=(--preset preview "${warm[@]}" --t2-segments --seg-keyframes 10 --t2-steps 600 --no-page) ;;
    balseg) LIVE_ARGS=(--preset balanced "${warm[@]}" --t2-segments --no-page) ;;
    anchor) LIVE_ARGS=(--preset preview "${warm[@]}" --anchors "$LIVE_ANCHORS" --diag --no-page) ;;
    alignpts) LIVE_ARGS=(--preset preview "${warm[@]}" --align points --no-page) ;;
    preview) LIVE_ARGS=(--preset preview "${warm[@]}" --diag --no-page) ;;   # --diag: every alignment rule on the same 10/5 windows
    prevauto) LIVE_ARGS=(--preset preview "${warm[@]}" --align auto --no-page) ;;
    prevpose) LIVE_ARGS=(--preset preview "${warm[@]}" --align pose --no-page) ;;
    t2) LIVE_ARGS=(--preset preview "${warm[@]}" --t2 --no-page) ;;
    dense15) LIVE_ARGS=(--preset balanced --sensitivity 0.5 "${warm[@]}" --no-page) ;;
    precise) LIVE_ARGS=(--preset precise "${warm[@]}" --no-page) ;;
    nowarm) LIVE_ARGS=(--preset preview --no-page) ;;
    drop30) LIVE_ARGS=(--preset preview "${warm[@]}" --drop "$LIVE_DROP" --seed 0 --no-page) ;;
    native) LIVE_ARGS=(--preset preview "${warm[@]}" --input-long-side 0 --no-page) ;;
  esac
  [ -n "$LIVE_WINDOW" ] && LIVE_ARGS+=(--window "$LIVE_WINDOW")
  [ -n "$LIVE_STRIDE" ] && LIVE_ARGS+=(--stride "$LIVE_STRIDE")
  LIVE_ARGS+=("${LIVE_OPTS[@]}")
  [ -n "$LIVE_WEIGHTS" ] && LIVE_ARGS+=(--weights "$LIVE_WEIGHTS")
  [ -n "${LIVE_TRUTH:-}" ] && LIVE_ARGS+=(--truth "$LIVE_TRUTH")
  return 0
}
s_live_run() {  # $1 = scene folder name, $2 = run name: python -m live.run (resident worker) -> reports/live/<scene>/<name>/
  live_env
  if [ "$2" = final ]; then s_live_final "$1"; return $?; fi
  live_args "$2"
  local rc=0 out="$PW_REPORTS/live/$1/$2"
  echo "live run $1/$2: ${LIVE_ARGS[*]}"
  timeout --kill-after=30 "$LIVE_RUN_TIMEOUT_S" "$FFPY" -m live.run --session "$LIVE_SESSION" --method "$LIVE_METHOD" --device "$LIVE_DEVICE" \
    --runner resident --out "$out" --label "$1/$2" --call-timeout "$LIVE_CALL_TIMEOUT_S" --load-timeout "$LIVE_LOAD_TIMEOUT_S" \
    "${LIVE_ARGS[@]}" || rc=$?
  live_cleanup "$out/_work" "$rc" "live.run" "$LIVE_RUN_TIMEOUT_S"
  return $rc
}
s_live_final() {  # L-012: $1 = scene folder name: live poses, the calculation after the session and both meshes -> .../final/final_check.json + renders (no photos, no meshes)
  local rc=0 out="$PW_REPORTS/live/$1/final" extra=()
  [ -n "$LIVE_WEIGHTS" ] && extra+=(--weights "$LIVE_WEIGHTS")
  [ -n "${LIVE_TRUTH:-}" ] && extra+=(--truth "$LIVE_TRUTH")
  timeout --kill-after=30 "$LIVE_FINAL_TIMEOUT_S" "$FFPY" -m live.final_check --session "$LIVE_SESSION" --method "$LIVE_METHOD" --device "$LIVE_DEVICE" --runner resident --out "$out" \
    --calls "$LIVE_FINAL_CALLS" --quality "$LIVE_FINAL_QUALITY" --call-timeout "$LIVE_CALL_TIMEOUT_S" --load-timeout "$LIVE_LOAD_TIMEOUT_S" "${extra[@]}" || rc=$?
  live_cleanup "$out/_work" "$rc" "live.final_check" "$LIVE_FINAL_TIMEOUT_S"
  rm -rf "$out/_work"   # the material file holds photos
  return $rc
}
s_live_refine() {  # $1 = scene folder name, $2 = steps: T2, short gsplat optimisation of the finished t2 run -> .../t2/t2.json, t2_compare.png
  live_env
  local rc=0 out="$PW_REPORTS/live/$1/t2"
  timeout --kill-after=30 "$LIVE_T2_TIMEOUT_S" "$FFPY" -m live.refine --run "$out" --steps "$2" --device "$LIVE_DEVICE" || rc=$?
  live_cleanup "$out/_work" "$rc" "live.refine" "$LIVE_T2_TIMEOUT_S"
  return $rc
}
s_live_grid() {  # LIVE_GRID on the current LIVE_SESSION, one model load -> reports/live/grid/grid.json
  live_env
  local rc=0 out="$PW_REPORTS/live/grid" extra=()
  [ -n "${LIVE_TRUTH:-}" ] && extra+=(--truth "$LIVE_TRUTH")
  [ -n "$LIVE_WEIGHTS" ] && extra+=(--weights "$LIVE_WEIGHTS")
  timeout --kill-after=30 "$LIVE_GRID_TIMEOUT_S" "$FFPY" -m live.grid --session "$LIVE_SESSION" --method "$LIVE_METHOD" --device "$LIVE_DEVICE" \
    --out "$out" --points "$LIVE_GRID" --warm-start "$LIVE_WARM" --call-timeout "$LIVE_CALL_TIMEOUT_S" --load-timeout "$LIVE_LOAD_TIMEOUT_S" \
    "${extra[@]}" || rc=$?
  live_cleanup "$out/_work" "$rc" "live.grid" "$LIVE_GRID_TIMEOUT_S"
  return $rc
}
s_live_lat() {  # L-008: $1 = scene folder name, $2 = settings, $3 = curve: one model load, many settings -> reports/live/lat/<scene>/lat_grid.json
  live_env
  local rc=0 out="$PW_REPORTS/live/lat/$1" extra=()
  [ -n "${LIVE_TRUTH:-}" ] && extra+=(--truth "$LIVE_TRUTH")
  [ -n "$LIVE_WEIGHTS" ] && extra+=(--weights "$LIVE_WEIGHTS")
  [ -n "$3" ] && extra+=(--curve "$3")
  timeout --kill-after=30 "$LIVE_LAT_TIMEOUT_S" "$FFPY" -m live.lat_grid --session "$LIVE_SESSION" --method "$LIVE_METHOD" --device "$LIVE_DEVICE" \
    --out "$out" --points "$2" --kf-interval "$LIVE_LAT_KF_S" --warm-start "$LIVE_WARM" --call-timeout "$LIVE_CALL_TIMEOUT_S" --load-timeout "$LIVE_LOAD_TIMEOUT_S" \
    --deadline-s "$(( LIVE_LAT_TIMEOUT_S * 85 / 100 ))" "${extra[@]}" || rc=$?
  live_cleanup "$out/_work" "$rc" "live.lat_grid" "$LIVE_LAT_TIMEOUT_S"
  return $rc
}
live_scene_json() {  # $1 = hash, $2 = position, $3 = runs: reports/live/<hash8>/scene.json with the public label of the scene
  mkdir -p "$PW_REPORTS/live/${1:0:8}"
  awk -F, -v h="$1" -v n="$2" -v runs="$3" 'NR>1 && $1==h {env=$5; cat=$9; dev=$11}
    END{gsub(/,/, "\", \"", runs); ko=(env=="indoor"?"실내":(env=="outdoor"?"실외":"공개 영상"));
        printf "{\"hash\": \"%s\", \"n\": %d, \"label\": \"%s %s (%s)\", \"runs\": [\"%s\"]}\n", h, n, ko, cat, substr(h,1,8), runs}' \
    "$PW_REPO/tools/open_data/dl3dv_labels_public.csv" > "$PW_REPORTS/live/${1:0:8}/scene.json" 2>/dev/null || true
}
s_live_summary() {
  live_env
  local py="$FFPY"
  [ -x "$py" ] || py="$(command -v python3)"
  "$py" -m live.compare_page --runs "$PW_REPORTS/live" --out "$PW_REPORTS/live" --order "$LIVE_RUNS" --main main
  cp "$PW_REPORTS/live/live_summary.md" "$LOGS/live_summary.md"   # hf_upload keeps *.md only under logs/
  if [ -n "$LIVE_LAT_GRID" ]; then
    "$py" -m live.lat_page --lat "$PW_REPORTS/live/lat" --out "$PW_REPORTS/live" --scenes "$PW_REPORTS/live" || return 1
    cp "$PW_REPORTS/live/lat_compare.md" "$LOGS/lat_compare.md"
  fi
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

# ------------------------------------------------------------------ L-007 serve: live server for a real phone
if [ "$SERVE_PLAN" = 1 ]; then
  s_serve_env() {
    if [ "$SERVE_MODE" = gpu ]; then s_env; return; fi
    echo "cpus: $(nproc) arch: $(uname -m)"; free -g | head -2 || true; df -h /; head -2 /etc/os-release; python3 --version || true
  }
  s_serve_base() {
    s_base
    # the stand-in method and the synthetic check scene run in this venv in cpu mode (in gpu mode the ff env has all of it)
    [ "$SERVE_MODE" = gpu ] || uv pip install --python "$HUBPY" scipy "laspy[lazrs]>=2.5,<3" "pyproj>=3.6,<4"
    s_serve_repo
  }
  s_serve_repo() {  # a wrong OUT_REPO stops here, before the GPU installation and before anybody films
    [ "$NO_UPLOAD" = 1 ] || (cd "$PW_REPO" && timeout 60 "$HUBPY" -m tools.open_data.serve_upload --check-repo "$OUT_REPO") || [ $? = 124 ]
  }
  drop_photos() {  # also after a crash or a kill of the server; says what is really left (QA L-007 L2)
    rm -rf "$RUN/live"
    [ ! -e "$RUN/live" ] || say "PHOTOS=NOT deleted: $(find "$RUN/live" -type f | wc -l) files left in $RUN/live"
  }
  s_cloudflared() {
    if [ -n "$CLOUDFLARED_BIN" ]; then "$CLOUDFLARED_BIN" --version; return; fi
    local d="$PW_HOME/bin" got
    [ "$(uname -m)" = x86_64 ] || { echo "CLOUDFLARED=fail(this machine is $(uname -m), the pinned binary is for x86_64)"; return 1; }
    mkdir -p "$d"
    curl -fsSL --retry 5 --retry-all-errors --connect-timeout 15 --max-time 180 -o "$d/cloudflared.part" "$CLOUDFLARED_URL" \
      || { echo "CLOUDFLARED=fail(download, curl exit $?: $CLOUDFLARED_URL)"; return 1; }
    got="$(sha256sum "$d/cloudflared.part" | cut -d' ' -f1)"
    if [ "$got" != "$CLOUDFLARED_SHA256" ]; then
      echo "CLOUDFLARED=fail(sha256 $got, expected $CLOUDFLARED_SHA256; $(stat -c %s "$d/cloudflared.part") bytes; not run)"; rm -f "$d/cloudflared.part"; return 1
    fi
    chmod 755 "$d/cloudflared.part" && mv "$d/cloudflared.part" "$d/cloudflared"
    echo "CLOUDFLARED=ok sha256 $got"; "$d/cloudflared" --version
  }
  do_upload() {  # replaces the general one: only the public folder, only through the allow list
    write_status "$1"
    [ "$STAGE" = dry ] && { say "[dry] upload: $RUN/public -> ${OUT_REPO:-<OUT_REPO>}/runs/$RUN_TAG"; return 0; }
    local py="$HUBPY" f args=(--repo "$OUT_REPO")
    [ "$NO_UPLOAD" = 1 ] && args=(--dry)
    [ -x "$py" ] || { say "UPLOAD=fail(no python yet: nothing uploaded)"; return 0; }
    mkdir -p "$RUN/public/job"
    for f in status.json cost.json timings.csv plan.txt; do [ -f "$RUN/$f" ] && cp "$RUN/$f" "$RUN/public/job/"; done
    say "UPLOAD: $( (cd "$PW_REPO" && timeout --kill-after=10 "$UPLOAD_TIMEOUT_S" "$py" -m tools.open_data.serve_upload --folder "$RUN/public" --logs "$LOGS" --tag "$RUN_TAG" "${args[@]}") 2>&1 | tail -1)"
  }
  serve_step() {  # step with more of its log shown when it fails: the job log is all the HUB sees
    "$@" && return 0
    [ "$STAGE" = dry ] || { echo "---- last lines of $2"; tail -n 40 "$LOGS/$2.log" 2>/dev/null | cut -c1-300; echo "SERVE=fail(step $2)"; }
    return 1
  }
  SERVE_PID=""
  s_serve() {
    local py="$HUBPY" args=(--mode "$SERVE_MODE" --run "$RUN" --tag "$RUN_TAG" --minutes "$SERVE_MINUTES" --max-session-s "$SERVE_SESSION_S"
      --hard-end "$(( T_START + JOB_TIMEOUT_MIN * 60 - 360 ))" --public "$SERVE_PUBLIC" --cloudflared "${CLOUDFLARED_BIN:-$PW_HOME/bin/cloudflared}"
      --upload-timeout "$UPLOAD_TIMEOUT_S" --call-timeout "$LIVE_CALL_TIMEOUT_S" --load-timeout "$LIVE_LOAD_TIMEOUT_S")
    [ "$SERVE_MODE" = gpu ] && { py="$FFPY"; args+=(--method "$LIVE_METHOD" --device "$LIVE_DEVICE"); live_env; }
    [ "$SERVE_MODE" = gpu ] || cd "$PW_REPO" || return 1
    [ "$SERVE_MODE" = gpu ] && [ -n "$LIVE_WEIGHTS" ] && args+=(--weights "$LIVE_WEIGHTS")
    [ "$SERVE_T2" = 1 ] && args+=(--t2 --t2-piece-s "$SERVE_T2_WAIT_S")
    [ "$SERVE_ACCURACY" = 1 ] && args+=(--accuracy)
    args+=(--session-presets "$SERVE_PRESETS" --price-per-h "$PRICE_PER_H" --job-start "$T_START")
    args+=("${LIVE_OPTS[@]}")
    [ -n "$LIVE_WINDOW" ] && args+=(--window "$LIVE_WINDOW")
    [ -n "$LIVE_STRIDE" ] && args+=(--stride "$LIVE_STRIDE")
    [ "$NO_UPLOAD" = 1 ] || args+=(--repo "$OUT_REPO")
    PYTHONPATH="$PW_REPO" PYTHONUNBUFFERED=1 "$py" -m live.net.serve "${args[@]}" &
    SERVE_PID=$!
    local rc
    while :; do wait "$SERVE_PID"; rc=$?; kill -0 "$SERVE_PID" 2>/dev/null || break; done   # a signal interrupts wait: wait again
    return $rc
  }
  # bash runs a trap only between commands: the server runs in the background and gets the signal, ends its session and uploads
  trap 'say "signal: ending"; if [ -n "$SERVE_PID" ] && kill -0 "$SERVE_PID" 2>/dev/null; then kill -TERM "$SERVE_PID"; else FAILED="${FAILED:-signal}"; drop_photos; finish; exit 1; fi' INT TERM
  # the cost cap, before anything is started: this job can cost up to its whole timeout (as batch / live check before a scene / run)
  SERVE_EST_USD=$(awk -v m="$JOB_TIMEOUT_MIN" -v p="$PRICE_PER_H" 'BEGIN{printf "%.4f", m*p/60}')
  if awk -v a="$SPENT_USD" -v e="$SERVE_EST_USD" -v c="$BUDGET_CAP_USD" 'BEGIN{exit !(a+e>c+1e-9)}'; then
    say "STOP: SPENT_USD=$SPENT_USD + this job up to $SERVE_EST_USD USD (estimate: $JOB_TIMEOUT_MIN min x $PRICE_PER_H USD/h) would pass the cap BUDGET_CAP_USD=$BUDGET_CAP_USD: nothing is started"
    STOPPED="budget_before_serve"; STOPPED_FIRST=1
    finish_exit
  fi
  serve_step run_step env s_serve_env
  serve_step run_step unpack s_unpack
  serve_step run_step base s_serve_base
  [ "$SERVE_PUBLIC" = local ] || serve_step run_step cloudflared s_cloudflared   # before the paid-for installation
  if [ "$SERVE_MODE" = gpu ]; then
    serve_step run_step bootstrap s_bootstrap
    serve_step run_step live_weights s_live_weights
  fi
  if [ "$STAGE" = dry ]; then
    run_step serve python -m live.net.serve --mode "$SERVE_MODE"
  elif [ -z "$FAILED" ]; then
    say "start serve (its output follows)"
    _t0=$(date +%s); s_serve; _rc=$?
    STEP_N=$((STEP_N + 1))
    echo "serve,$(date -u -d "@$_t0" +%Y-%m-%dT%H:%M:%SZ),$(( $(date +%s) - _t0 )),$([ $_rc = 0 ] && echo ok || echo "FAIL($_rc)")" >> "$RUN/timings.csv"
    [ $_rc = 0 ] || FAILED=serve
    SERVE_PID=""
    live_cleanup "$RUN/live/_work" "$_rc" "live.net.serve" "-" 2>/dev/null
  fi
  drop_photos
  finish_exit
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
[ "$LIVE_PLAN" = 1 ] && PER_SCENE_USD="${LIVE_EST_USD:-1.0}"   # L-003: the whole job (see GPU_제출안내)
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
# ------------------------------------------------------------------ L-002 / L-003 live: scenes x runs, then the grid; steps independent
live_stop() {  # $1 = step name, $2 = its estimated cost: 0 = do not start it (budget / deadline)
  [ "$STAGE" = dry ] && return 1
  over_budget_or_time "${2:-$LIVE_RUN_EST_USD}" || return 1
  STOPPED="${STOPPED:-budget_or_deadline_before_$1}"; skip_step "$1" "budget / deadline"; return 0
}
live_scene_runs() {  # $1 = hash8, $2 = runs, $3 = T2 steps: every run is a soft step and is uploaded as soon as it ends
  local r names
  IFS=',' read -r -a names <<< "$2"
  for r in "${names[@]}"; do
    live_stop "live_$1_$r" && continue
    if soft_step "live_$1_$r" s_live_run "$1" "$r"; then
      if [ "$r" = t2 ] && ! live_stop "refine_$1"; then soft_step "refine_$1" s_live_refine "$1" "$3"; fi
    elif [ "$r" = t2 ]; then
      skip_step "refine_$1" "live_$1_t2 failed"
    fi
    [ "$STAGE" != dry ] && do_upload "running:after_live_$1_$r"
  done
}
live_scene_lat() {  # L-008: $1 = hash8, $2 = settings, $3 = curve
  [ -n "$2" ] || return 0
  # many runs in one step: what its timeout can cost, or LIVE_RUN_EST_USD if that is more
  live_stop "live_lat_$1" "$(awk -v t="$LIVE_LAT_TIMEOUT_S" -v p="$PRICE_PER_H" -v e="$LIVE_RUN_EST_USD" 'BEGIN{c=t*p/3600; printf "%.2f", (c>e ? c : e)}')" && return 0
  soft_step "live_lat_$1" s_live_lat "$1" "$2" "$3" || true
  [ "$STAGE" = dry ] || do_upload "running:after_live_lat_$1"
}
if [ "$LIVE_PLAN" = 1 ] && [ "$SCENE_RUN" = 1 ] && [ -z "${STOPPED_FIRST:-}" ]; then
  _session_seam="${LIVE_SESSION:-}"   # LIVE_SESSION / LIVE_TRUTH = test seams (first scene)
  _h0="${SCENE_LIST[0]}"
  scene_sessions 1
  LIVE_SESSION="${_session_seam:-${SESSIONS[0]}}"; _session0="$LIVE_SESSION"; _truth0="${LIVE_TRUTH:-}"
  for _i in "${!SCENE_LIST[@]}"; do   # what the page expects, also for a scene that later fails to prepare
    if [ "$_i" = 0 ]; then live_scene_json "${SCENE_LIST[$_i]}" 0 "$LIVE_RUNS"
    elif [ -n "$LIVE_RUNS_MORE" ]; then live_scene_json "${SCENE_LIST[$_i]}" "$_i" "$LIVE_RUNS_MORE"; fi
  done
  soft_step live_weights s_live_weights
  if ! run_step live_probe s_live_probe; then
    IFS=',' read -r -a _live_runs <<< "$LIVE_RUNS"
    for _r in "${_live_runs[@]}"; do skip_step "live_${_h0:0:8}_$_r" "live_probe failed (see logs/live_probe.log, reports/live/probe.json)"; done
  else
    live_scene_runs "${_h0:0:8}" "$LIVE_RUNS" "$LIVE_T2_STEPS"
    live_scene_lat "${_h0:0:8}" "$LIVE_LAT_GRID${LIVE_LAT_FIRST:+,$LIVE_LAT_FIRST}" "$LIVE_LAT_CURVE"
    for _i in "${!SCENE_LIST[@]}"; do
      { [ "$_i" = 0 ] || [ -z "$LIVE_RUNS_MORE$LIVE_LAT_GRID" ]; } && continue
      _h="${SCENE_LIST[$_i]}"; _s="${_h:0:8}"; _q=$(( _i + 1 ))
      live_stop "fetch_$_s" && continue
      # a further scene that cannot be prepared is reported and skipped; the others and the grid still run
      if soft_step "fetch_$_s" s_fetch "$_h" && soft_step "convert_$_s" s_convert "$_h" "$_q" && soft_step "guard_$_s" s_guard; then
        scene_sessions "$_q"; LIVE_SESSION="${SESSIONS[0]}"
        [ -n "$_truth0" ] && LIVE_TRUTH="$(dirname "$_truth0")/$(basename "$LIVE_SESSION").npz"
        [ -z "$LIVE_RUNS_MORE" ] || live_scene_runs "$_s" "$LIVE_RUNS_MORE" "$LIVE_T2_STEPS_MORE"
        live_scene_lat "$_s" "$LIVE_LAT_GRID" ""
      else
        say "scene $_s could not be prepared: its runs are skipped"
      fi
    done
    LIVE_SESSION="$_session0"; LIVE_TRUTH="$_truth0"
    if [ -n "$LIVE_GRID" ] && ! live_stop live_grid; then
      soft_step live_grid s_live_grid
      [ "$STAGE" != dry ] && do_upload "running:after_live_grid"
    fi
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
