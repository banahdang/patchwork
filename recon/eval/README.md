# recon/eval — P0 평가 하네스 (T-003, S2 RECON)

블러된 export 세션(계약 1.2.x) 하나를 넣으면 모델별로 복원을 돌리고, 같은 규칙으로 지표를 재서
**결과 JSON + CSV**와 **비교 페이지(HTML)**를 만든다. 지표 정의는 `research/protocols/p0_eval.md`(rc3, rc4 개정 중) 5장을 따른다.

- 기본값으로 **보류 프레임 TTPO는 끈다**(HD-23 누출 지적). 1차 외관 점수는 "이웃 입력 자세 보간"으로 잰다.
  `--ttpo split`(왼쪽 반으로 자세 맞춤 → 오른쪽 반 채점, 맞바꿔 평균; 채점 쪽에서 경계 5화소는 뺀다)과 `--ttpo full`(rc3 방식, `heldout_leak=true` 표시)은 민감도용이다.
- 좌표 변환은 `contracts/conventions.py`만 쓴다. 모델 출력(OpenCV c2w/w2c, COLMAP)은 모두 여기서 `patchwork-gl-c2w-v1`로 바뀐다.
- GPU 작업은 사용자가 맥 터미널에서 스크립트를 실행하는 방식이다(HD-20). 서버로는 **블러된 export만** 간다(HD-12). `push_sessions.sh`는 보내기 전에 세션마다 export 매니페스트 내용(sha256), 블러 플래그와 blur_report, 계약 1.2.1 검증, 확장자 허용 목록(jpg·png·csv·json·txt)을 검사하고 하나라도 어기면 아무것도 보내지 않는다(`server/push_guard.py`).

---

## 1. 구성

| 파일 | 하는 일 |
|---|---|
| `run_all.py` | 세션 → (참조 SfM) → 세션 정렬 → 길이별 분할 → 모델별 worker → 지표 → JSON/CSV |
| `worker.py` | 모델 하나를 그 모델의 파이썬 환경에서 실행(콜드 로드·워밍업·반복 측정, OOM/CRASH 분류) |
| `splits.py` | 0.5초 후보 격자, 보류 `k mod 8 = 4`, 길이 절단 15/30/60초, 참조 SfM 프레임, **누출 검사**(id·파일 내용) |
| `metrics/appearance.py` | PSNR(이미지별 평균, 상한 100 dB), SSIM(가우시안 11, σ 1.5), LPIPS(alex, 0.1), 구멍 비율, 색 보정 PSNR |
| `metrics/pose.py` | ATE(Sim3/SE3), ARE(코달 회전 정렬), RPE(1프레임·1초), 시각·id 대응, 기저선 부족 판정 |
| `metrics/geometry.py` | C2C 점-면(k=10)·점-점, 정확도·완전도, 점-면 ICP(7/6/4 자유도), 관측 가능성, 범위·높이 기준 검사 |
| `metrics/resources.py` | 단계별 시간(`cuda.synchronize`), NVML 10 Hz GPU 메모리, 크기 |
| `geo_align.py` | 세션 1회 정렬: 참조 희소점 → T-004 정답 ENU (지면 평면·카메라 높이 1.45 m·GPS 진행 방향 → ICP, 4c 대체, 4d 점검) |
| `gaussians.py` | 가우시안 컨테이너, 3DGS PLY 읽기·쓰기, **점 → 가우시안 규칙**(4.4, 여기서 동결), SPZ 저장 |
| `render.py` | gsplat 렌더(서버) / CPU z-버퍼 렌더(시험·예시용, 수치 비교 금지) |
| `heldout.py` | 보류 자세 보간, 평가 해상도(긴 변 512, 면적 평균), TTPO(옵션) |
| `sfm.py` | 참조 SfM: pycolmap 4.2.1 `global_mapping`(GLOMAP) + `incremental_mapping`(COLMAP), σ_S |
| `methods/` | 모델 래퍼(아래 표) + `SYN-*`(CPU 가짜 방법, 시험·예시 전용) |
| `report/build.py` | 결과 폴더 → 자급식 HTML(표, 보류 프레임 대 실제 사진, 3D 스플랫 뷰어) |
| `server/` | Verda 서버 스크립트(`bootstrap.sh`, `run_batch.sh`, `selftest_gpu.sh`, `costlog.py`, `freeze_pins.sh`), `server/push_guard.py`(HD-12 전송 관문), `server/mac/`(맥 쪽) |
| `synth_scene.py` | 합성 장면 → 계약 통과 세션 + 정답 LiDAR + 참값 (CPU) |

## 2. 모델 (공식 저장소·라이선스 확인 2026-11-23)

| 코드 | 모델 | 저장소 | 기본 가중치 | 코드 라이선스 | 가중치 라이선스 | 설치(공식 안내 요약) | 서버 환경 | 단계 | 자세 입력 |
|---|---|---|---|---|---|---|---|---|---|
| FF-MA | MapAnything | facebookresearch/map-anything | `facebook/map-anything` | Apache-2.0 | **CC-BY-NC-4.0** / `map-anything-apache`는 Apache-2.0 | py3.12, `pip install -e .`, torch는 시스템에 맞게 | ff | 1 | C-pose 지원 |
| FF-DA3 | Depth Anything 3 | ByteDance-Seed/Depth-Anything-3 | `depth-anything/DA3NESTED-GIANT-LARGE-1.1` | Apache-2.0 | **CC-BY-NC-4.0** (GIANT/LARGE/NESTED) / BASE·SMALL·METRIC·MONO는 Apache-2.0 | `pip install xformers torch>=2`, `pip install -e .` (numpy<2) | da3 | 1 | **지원 확인**(`inference(extrinsics, intrinsics)`) → p0_eval 4.1 "T-003 확인" 항목 답 |
| FF-VG | VGGT | facebookresearch/vggt | `facebook/VGGT-1B` | VGGT License v1 (상업 허용, 군사 제외) | **CC-BY-NC-4.0** / `VGGT-1B-Commercial`은 신청제(gated) | `pip install -r requirements.txt` (torch 2.3.1 고정) | ff | 1 | 없음 |
| FF-PI3 | π3 | yyfz/Pi3 | `yyfz233/Pi3` | BSD-3 형식 | **BSD-2-Clause** / Pi3X는 CC-BY-NC-4.0 | `pip install -r requirements.txt` (torch 2.5.1) | ff | 1 | 없음(Pi3X는 있음, 미연결) |
| FF-AS | AnySplat | InternRobotics/AnySplat | `lhjiang/anysplat` | MIT | MIT | py3.10, torch 2.2.0+cu121, pytorch3d 소스 빌드, gsplat 1.4 휠 | anysplat | **2** | 없음 |
| B1 | gsplat 짧은 3DGS(3k, 자세 공동 최적화) | nerfstudio-project/gsplat | – | Apache-2.0 | – | `pip install gsplat` | ff | 1(모델 선택 뒤) | 선택 모델 출력으로 시작 |
| B2 | SfM + 3DGS(30k, 60초만) | gsplat + pycolmap | – | Apache-2.0 / BSD | – | 위와 같음 | ff | 1 | 참조 SfM 자세 고정 |
| 참조 | GLOMAP(주) + COLMAP 증분식(교차) | colmap/colmap (`pycolmap` 4.2.1) | – | BSD-3 | – | `pip install pycolmap==4.2.1` (CPU 휠) | ff | 1 | – |
| 뷰어 | three.js r187 + Spark 2.4.0 | sparkjsdev/spark | – | MIT / MIT | – | `report/viewer_src/build.sh`(esbuild 번들) | – | – | – |
| SPZ | nianticlabs/spz | – | – | MIT | – | 서버에서 소스 빌드(파이썬 바인딩) | ff | 1 | – |

- **GLOMAP 저장소는 폐기되고 COLMAP에 통합됐다.** 그래서 GLOMAP은 `pycolmap.global_mapping`으로 부른다(HD-03 그대로, 도구 이름만 바뀜).
- **1단계 3종 + 나중 추가**: 1단계 = MapAnything·DA3·VGGT·π3(설치가 가볍다). AnySplat은 torch 2.2·pytorch3d 빌드가 무거워 `--phase2`로 따로 넣는다.
- **라이선스 주의(HUB 결정 필요)**: 성능이 좋은 기본 가중치 다수가 **비상업(CC-BY-NC)**이다. P0는 독립 연구라 사용할 수 있지만, 제품(P3)에 쓸 모델을 고를 때는 상업 가능한 변형(MapAnything-apache, DA3-BASE/METRIC, VGGT-1B-Commercial, π3, AnySplat)으로 다시 재야 한다. `--weights FF-MA=facebook/map-anything-apache`로 바꿔 돌릴 수 있다.
- 래퍼는 이미지 축소를 직접 한다(긴 변 518/504, 14의 배수, 자르지 않음). 그래서 모델 내부 크기 → 원본 프레임 내부 파라미터 변환이 정확하다. AnySplat만 상류 방식대로 448 정사각 중앙 자르기를 쓴다(보류 렌더에서 잘린 부분은 구멍으로 남음).
- 점·깊이만 내는 모델(MA, DA3, VGGT, π3)은 `gaussians.py`의 동결 규칙으로 가우시안을 만든다: 픽셀마다 등방 가우시안, 반경 = 깊이/초점거리, 불투명도 0.9, 색 = 픽셀 색, 복셀 = 카메라–점 거리 중앙값의 0.5 %, 병합 반경 = max(평균 반경, 0.5 × 복셀). 신뢰도 거름은 각 모델 기본값(MA: 출력 마스크, DA3: conf 40 백분위, VGGT: depth_conf 50 백분위, π3: sigmoid(conf) > 0.1).
  - T-016: 하늘·먼 건물이 중앙값을 지배하면 이 복셀이 가까운 영역에서 수십 픽셀이 되어 입력 뷰도 흐리고 부풀어 보인다. 진단용 v2 규칙(깊이 대역별 복셀 = 2.5 × 픽셀 발자국)을 `gaussians_alt_v2.ply`로 함께 만들고 입력 뷰 PSNR만 따로 잰다(`sanity.input_view_psnr_alt_v2_db`, 점수는 계속 v1). `PW_P2G_ALT=none`으로 끈다. 래퍼 진단(`diagnostics.wrapper`: 입력·모델 해상도, K, 자기 점 재투영 오차, 암시 초점 비)도 결과 JSON에 남는다.

## 3. 지표 (p0_eval ID ↔ 결과 JSON)

| ID | 결과 JSON 키 | 비고 |
|---|---|---|
| SPD-1/2/3 | `timing_s.total_warm`, `preprocess/infer/postprocess/spz`, `load_cold` | 웜 측정 전 4장 워밍업. S1–S4 × 30초는 3회 반복 중앙값 |
| SPD-4 | `gpu_mem_peak_gib.nvml`(주), `.torch`(보조) | worker 프로세스 단위 |
| SPD-5 | `size.n_gaussians`, `ply_mib`, `spz_mib`, `spz_writer` | 공식 spz 라이브러리가 없으면 대체 작성기 표시(크기 통계에 쓰지 말 것) |
| SPD-6 | `status` = OK/OOM/CRASH/TIMEOUT/EMPTY | 시간 제한: 피드포워드 10분, B1 30분, B2 4시간 |
| POS-2/4/7 | `pose.ate_pct`, `pose.rpe_1s.rot_rmse_deg`, `pose.are_deg` | ARE > 5°면 `ARE_ALARM` 플래그. **자세를 입력으로 준 실행(C-pose)은 `pose_given_as_input=true`**이고 이 값들은 비워지며(`pose.values_not_comparable`에만 보관) 표에 "입력 자세 — 비교 불가"로 나오고 강조·순위에서 빠진다 |
| POS-1/3/5 | `pose.ate_se3_m`, `rpe_1s.trans_rmse`, `scale_err_pct` | A 경로(미터 기준)만 |
| POS-0S/POS-R | `sfm_ref.sigma_s_pct`, `registered_pct`, `reproj_px`, `n_points`, `mean_track_len` | GLOMAP 대 COLMAP(같은 특징 DB → 하한) |
| APP-1~5 | `appearance.psnr_db`, `ssim`, `lpips_alex`, `hole_pct`, `psnr_cc_db` | 보류 프레임 평균, 긴 변 512 |
| GEO-1/3/4 | `geometry.ground_med_m`, `acc025_pct`, `rmse_m`(2 m 절단), `p90_m`, `completeness_pct` | 지면 후보 ≥ 2,000점일 때만. 스케일 관측 불가면 `geometry.judgeable="relative_only"`(표에 `*`, "상대 비교만", 강조 제외). 값이 없으면 `geometry.reason`(GT없음·미구현·정렬실패·점부족)을 표에 약어로 보인다 |
| GEO-2 | `geometry.facade_med_m` | **미연결**(건물 윤곽 자료 필요) → `null` |
| GEO-5/7 | `geometry.align_*`, `scale_observable`, `horizontal_observable`; `session_alignment.json`의 `geo7` | 세션 정렬은 방법과 무관하게 1회 |
| 점검 | `sanity.input_view_psnr_db` | 입력 시점 재렌더 < 12 dB면 래퍼 규약 오류 의심 플래그 |
| 기록 | `params` | 지표·분할·변환 규칙 매개변수를 결과마다 기록 |

결과 폴더:
```
eval_reports/
  results.csv                         모든 실행 한 줄씩
  report.html                         비교 페이지
  costlog/costlog_<host>.csv          GPU 비용 기록
  _env/                               GPU·드라이버·pip freeze·상류 커밋·가중치 sha256·자체 점검
  <region>/<session_id>/
    session.json                      세션 정보, 분할, 참조, 정렬
    session_alignment.json            세션 → ENU 정렬(ICP, 관측 가능성, 4d 점검)
    alignment_topview.png             위에서 본 겹침 그림(정답 회색, 참조 점군 빨강, 카메라 노랑) — QA 20 % 육안 확인용
    <method>_<config>_<dur>s.json     결과 1건 (schema p0-eval-result/1.0-draft)
    <method>_<config>_<dur>s/         method_out/(cameras.npz, gaussians.ply, splat.spz, status.json), renders/(보류 프레임 전부), per_frame.csv
```

## 4. 작업 공간·맥에서 (GPU 없이)

```bash
cd <저장소 루트>                                   # recon/ 폴더가 보이는 곳
pip install -r recon/eval/requirements-cpu.txt     # 맥에서는 아래 5절의 ~/.patchwork-venv를 쓰면 된다
pip install pycolmap==4.2.1                        # 선택. 없으면 시험 298 통과·5 건너뜀, 있으면 299 통과·4 건너뜀 (SfM 시험 1건 차이)
python3 -m pytest contracts/tests recon/tests recon/eval/tests    # 합성 시험 + 끝-끝, 약 1분
python3 -m recon.eval demo --root /tmp/pw_demo     # 합성 장면 → SYN-* 3종 → /tmp/pw_demo/report.html
```
건너뛰는 4건은 LPIPS 3건(가중치를 서버에서만 받을 수 있음)과 EgoBlur 데모 이미지 1건이다.

---

## 5. GPU 서버 (Verda) — 처음 1회

> **전체 시간·비용(첫날)**: 맥 준비 20–30분(비용 없음) + 서버 준비(②) 30–60분 + 점검 10–20분 + 첫 세션 실행 약 1시간.
> 인스턴스는 약 2–3시간 켜 둔다 → L40S $2.079/h 기준 **약 $5–7**(추정). **②는 인스턴스를 새로 만들 때마다 다시 한다**(30–60분, 약 $1–2). "처음 1회"는 키·설정 파일 만들기(1-0~1-3)만 뜻한다.
> 블록은 위에서부터 맥 **터미널**(Terminal.app)에 그대로 붙여 넣는다. `<IP>`만 바꾼다. **모든 블록은 첫 줄의 `cd`로 시작하니, 새 터미널 창을 열어도 그 블록부터 실행하면 된다.**
> 이 절차는 T-003 코드가 맥에 있어야(1-0) 쓸 수 있고, 서버는 GitHub `banahdang/patchwork`에서 코드를 받는다(HUB가 푸시한 뒤).

**1-0. 맥: 저장소 위치와 파이썬 환경 확인** (아래에서 `저장소 루트` = `~/Claude/PATCHWORK_data/_code/patchwork`)
```bash
cd ~/Claude/PATCHWORK_data/_code/patchwork && ls recon/eval/server/mac     # push_sessions.sh 등 5개 파일이 보이면 코드는 이미 있다
```
- 폴더가 없으면 GitHub에서 받는다(비공개 저장소라 맥에도 GitHub 로그인이 필요하다):
  ```bash
  brew install gh && gh auth login                       # 이미 되어 있으면 건너뜀. 질문은 GitHub.com → HTTPS → 브라우저 로그인
  mkdir -p ~/Claude/PATCHWORK_data/_code
  git clone https://github.com/banahdang/patchwork.git ~/Claude/PATCHWORK_data/_code/patchwork
  ```
- 파이썬 환경은 블러 설정 스크립트(`bash ~/Claude/PATCHWORK_data/_code/mac_blur_setup.sh`)가 만든 **`~/.patchwork-venv`**를 그대로 쓴다. 맥 기본 명령은 `python3`이고 `python`은 없을 수 있다.
  ```bash
  cd ~/Claude/PATCHWORK_data/_code/patchwork
  ~/.patchwork-venv/bin/python -m recon.io.export --help     # 사용법이 나오면 준비 끝
  ```
  `No such file`이면 위 설정 스크립트를 먼저 실행한다. `ModuleNotFoundError`면 `~/.patchwork-venv/bin/pip install -r recon/requirements.txt`.
  (이 환경에서 push 스크립트도 검사 코드를 돌린다. 다른 파이썬을 쓰려면 `PW_PY=/경로/python3 bash ...`.)

**1-1. 맥: 서버 접속용 SSH 키 만들기** (이미 있으면 건너뜀)
```bash
ssh-keygen -t ed25519 -C "verda" -f ~/.ssh/verda_ed25519
pbcopy < ~/.ssh/verda_ed25519.pub        # 공개 키가 클립보드에 복사됨
```
Verda 콘솔 → **Credentials**(또는 인스턴스 만들기 화면의 SSH key) → 키 추가 → 붙여 넣기 → 이름 `verda-mac`. (화면 이름이 다르면 "SSH keys" 메뉴를 찾는다. 막히면 화면을 S2에 보낸다.)

**1-2. 맥: GitHub 읽기 전용 배포 키 만들기** (서버가 비공개 저장소를 받을 때 씀)
```bash
ssh-keygen -t ed25519 -N "" -C patchwork-readonly -f ~/.ssh/patchwork_deploy
pbcopy < ~/.ssh/patchwork_deploy.pub
```
GitHub → `banahdang/patchwork` → Settings → Deploy keys → **Add deploy key** → 붙여 넣기 → **Allow write access는 체크하지 않음**.
이 개인 키는 서버 볼륨에 복사된다(읽기 전용 키). 인스턴스와 볼륨을 지우면 같이 사라지고, 의심되면 GitHub의 같은 화면에서 이 키를 Delete 하면 즉시 무효가 된다.

**1-3. 맥: 접속 설정 파일**
```bash
cd ~/Claude/PATCHWORK_data/_code/patchwork
mkdir -p ~/Claude/PATCHWORK_data/admin
cp recon/eval/server/mac/verda.env.example ~/Claude/PATCHWORK_data/admin/verda.env
open -e ~/Claude/PATCHWORK_data/admin/verda.env      # VERDA_HOST는 인스턴스를 만들 때마다 그 IP로 바꾼다
```
맥 스크립트 3개(`setup_server.sh`, `push_sessions.sh`, `pull_results.sh`)는 저장소 루트에서 `bash recon/eval/server/mac/<이름>.sh`로 실행한다(어느 폴더에서 불러도 동작한다).

## 6. GPU 서버 — 매번 (세션 묶음마다)

> **순서 권고**: 비용은 인스턴스를 만든 순간부터 나간다. **③의 export(맥, 무료)를 먼저 끝내고 ①을 시작한다.**
> 실제 세션이 아직 없으면 ①②만 먼저 해서 서버 점검(selftest, 합성 장면)만 돌릴 수도 있다. 이때도 인스턴스 비용이 드니 점검이 끝나면 지우고, 세션이 준비된 날 다시 만든다.
> **인스턴스를 만든 직후 휴대폰 알람을 2시간 뒤로 맞춘다**(삭제를 잊지 않도록). Verda 콘솔의 청구/알림 설정에서 예산 알림도 켠다.

**① 인스턴스 만들기** — Verda 콘솔 → **Deploy Instance** (화면 이름은 바뀔 수 있다)
- 계약: **On-demand**(Pay As You Go, 10분 단위 선불 과금). Spot은 절반 가격이지만 언제든 회수된다 → 쓸 때는 `run_batch.sh --resume`으로 이어 돌린다.
- GPU: **1× L40S 48GB** (권장). 60초 세션이 많거나 L40S에서 OOM이 나면 **1× A100 SXM4 80GB**.
- 위치: 자동(핀란드/아이슬란드). OS 이미지: 이름에 **Ubuntu 22.04/24.04 + CUDA 12.4 이상**(드라이버·nvcc 포함)이 들어간 것. 부트스트랩이 torch cu124 휠을 쓰므로 **드라이버 550 이상**이어야 한다. 저장공간: **200 GB**.
- SSH key: `verda-mac` 선택 → **Deploy now**. 화면의 IP를 `verda.env`의 `VERDA_HOST`에 넣는다. 로그인 사용자 이름은 콘솔의 SSH 명령에 나온 것(`root`가 아니면 `verda.env`의 `VERDA_USER`).
- 접속 확인: `ssh -i ~/.ssh/verda_ed25519 root@<IP> 'nvidia-smi | head -4; nvcc --version | tail -2'` — GPU 이름과 `release 12.x`가 나와야 한다. 안 나오면 이미지를 잘못 고른 것이니 지우고 다시 만든다(S2에 `nvidia-smi` 출력을 보낸다).
- **같은 IP가 다시 배정되면** `Host key verification failed`로 접속이 막힌다. `ssh-keygen -R <IP>`를 한 번 실행하고 다시 한다.

**② 서버 준비** (인스턴스를 새로 만들 때마다 1회, 30–60분, 무인으로 진행)
```bash
cd ~/Claude/PATCHWORK_data/_code/patchwork
bash recon/eval/server/mac/setup_server.sh       # 배포 키 복사 → clone → bootstrap.sh를 tmux 'boot'에서 시작
ssh -i ~/.ssh/verda_ed25519 -t root@<IP> tmux attach -t boot    # 진행 보기 (빠져나오기: Ctrl-b 다음 d)
```
마지막에 `GPU checks: N/N passed`가 나와야 한다. FAIL이 있으면 실제 세션을 돌리지 말고 S2에 알린다(아래 점검표). 알릴 때 보낼 것(서버 `~/pw/data/` 아래):
`eval_reports/_env/selftest_<시각>.json`, `bootstrap.log`, `eval_reports/_env/gpu.txt`. 맥으로 가져오기:
`scp -i ~/.ssh/verda_ed25519 'root@<IP>:pw/data/bootstrap.log' 'root@<IP>:pw/data/eval_reports/_env/selftest_*.json' ~/Desktop/` (Desktop의 파일을 S2에 올린다).

**③ 맥: 블러된 export 만들기 → 보내기**
```bash
cd ~/Claude/PATCHWORK_data/_code/patchwork
D=~/Claude/PATCHWORK_data
~/.patchwork-venv/bin/python -m recon.io.export --sessions $D/sessions --out $D/export --all
bash recon/eval/server/mac/push_sessions.sh      # 보낼 세션 이름을 보여 준 뒤 export/ 와 gt_lidar/<지역>/clip/*_enu.laz 만 보낸다
```
`PUSH BLOCKED (HD-12)`가 나오면 아무것도 보내지 않은 것이다. 이유 목록(블러 미확인, 매니페스트 불일치, 허용되지 않은 확장자 등)대로 고치고 export를 다시 만든다(`export/`의 해당 세션 폴더를 지우고 다시 export). 우회하지 않는다.

**④ 서버: 평가 실행** (tmux 안에서)
```bash
ssh -i ~/.ssh/verda_ed25519 root@<IP>
tmux new -s eval
bash ~/pw/patchwork/recon/eval/server/run_batch.sh             # 1단계 4종 × 15/30/60초 (+ 참조 SfM)
# 선택: --with-b2 (B2 추가)  --phase2 (AnySplat)  --b1 FF-VG (모델 선택 뒤)  --resume (이어 하기)
```
끝나면 화면에 결과 위치와 이 인스턴스의 비용 추정이 나온다. (Ctrl-b d로 빠져나와도 계속 돈다.)
`run_batch.sh`가 "no price for GPU"로 멈추면 모르는 GPU라서 비용 기록이 $0이 되는 것을 막은 것이다: `export VERDA_PRICE_PER_H=<시간당 가격>` 후 다시 실행한다.

**⑤ 맥: 결과 받기**
```bash
cd ~/Claude/PATCHWORK_data/_code/patchwork
bash recon/eval/server/mac/pull_results.sh       # → ~/Claude/PATCHWORK_data/eval_reports/ , 끝에 누적 비용과 남은 예산 표시
open ~/Claude/PATCHWORK_data/eval_reports/report.html
```
**결과를 받은 것을 확인한 뒤에만 ⑥으로 간다.** 확인: `report.html`이 열리고, `eval_reports/results.csv`에 줄이 있고, 서버에서 돌린 세션 수만큼 `eval_reports/<지역>/<세션>/` 폴더가 있다. 인스턴스를 지우면 서버의 결과는 복구할 수 없다.

**⑥ 인스턴스 삭제 (비용 주의)**
- Verda 콘솔 → 인스턴스 → **Delete**. 대화창에서 **볼륨을 모두 체크**한다. 기본값은 아무것도 선택되지 않은 상태이고, 선택하지 않은 볼륨은 계속 과금된다.
- **Shutdown은 과금을 멈추지 않는다**(GPU 포함). 멈추려면 Delete.
- 오늘 더 돌릴 예정이 없으면 바로 삭제한다. 다시 만들면 ②부터(약 30–60분, 약 $1–2) 반복한다.

### 첫 서버 실행 점검표 (F-01~F-20)

`selftest_gpu.sh`(②의 끝에서 자동 실행, 수동: 서버에서 `bash ~/pw/patchwork/recon/eval/server/selftest_gpu.sh`)가 ●표 항목을 합성 장면으로 돌리고 `eval_reports/_env/selftest_<UTC>.json`에 남긴다.
**F-01~F-12가 모두 PASS여야 실제 세션을 돌린다.** FAIL이면 위 파일 3개를 S2에 보낸다. F-13 이후는 실제 세션을 돌린 뒤 확인한다.

| ID | 항목 | 통과 기준 | 자동 |
|---|---|---|---|
| F-01 | bootstrap 완료: GPU·드라이버·디스크, env ff/da3 import, pip freeze, 상류 커밋 기록 | `_env/` 파일 생성, 오류 없음 | ● |
| F-02 | 가중치 다운로드(게이트 없음 확인), sha256 기록 | `_env/weights_sha.txt` | ● |
| F-03 | gsplat 렌더 규약(뷰 행렬·K)이 CPU 기준과 같음 | 알파 IoU > 0.85 (3시점) | ● |
| F-04 | SSIM: 하네스 대 torchmetrics (QA A5c) | 차이 ≤ 0.002 | ● |
| F-05 | LPIPS(lpips 0.1, alex) + pytest LPIPS 3건(A1·A3m·A6) | 동일 이미지 ≤ 1e-6, 단조, 대칭 | ● |
| F-06 | 공식 SPZ 작성기(nianticlabs/spz 빌드) 왕복, 보고 페이지 뷰어에서 열림 | 점 수 일치 / 육안 | ●/육안 |
| F-07 | MapAnything 래퍼: 입력 크기 유지(`fixed_size`), c2w(OpenCV) 변환 | 합성 세션 OK, ARE < 5°, 입력 시점 PSNR > 12 dB | ● |
| F-08 | DA3 래퍼: 재축소 여부, extrinsics(w2c) 모양(N,3,4)/(N,4,4) | 위와 같음 | ● |
| F-09 | VGGT 래퍼: `pose_encoding_to_extri_intri` w2c, depth_conf 마스크 | 위와 같음 | ● |
| F-10 | π3 래퍼: c2w, 초점거리 맞춤 | 위와 같음 | ● |
| F-11 | B2(500단계 축약) 학습·렌더 / B1은 모델 선택 뒤 수동 | OK | ●(B2) |
| F-12 | TTPO split 옵션 실행(기본은 off 유지). 결과에 `appearance.ttpo_split`이 생기고 `ttpo_split.psnr_db`가 1차 `psnr_db`와 크게 다르지 않음 | `ttpo_split` 값 존재 | ● |
| F-13 | **실제 세션 1개** 실측: SPD-1~4, 105장 60초 입력의 OOM 여부(L40S) → A100 필요 여부, 7절 비용표 갱신 | 기록 | – |
| F-14 | 실제 세션 참조 SfM: 등록률 ≥ 90 %, 재투영 ≤ 1.5 px(3.4), 소요 시간, σ_S | 기록 | – |
| F-15 | T-004 정답(.laz, lazrs) 읽기, 세션 정렬 성공(적합도 ≥ 0.3, 잔차 ≤ 0.30 m), `alignment_topview.png` 육안 | 기록 | – |
| F-16 | 반복 3회 변동계수 ≤ 10 %(5.2), 같은 실행 두 번 ±1 %(4.7, 세션 3개) | 기록 | – |
| F-17 | QA 독립 재측정: 실제 gsplat 렌더 결과에서 PSNR·ATE·ARE·C2C 4개를 ±1 %로 다시 잼 | ±1 % | QA |
| F-18 | `costlog/` 생성, `pull_results.sh` 끝의 누적·잔여 예산 표시, 인스턴스·볼륨 삭제 | 확인 | – |
| F-19 | 서버 세션 폴더에 원본 없음(run_batch 가드) | 가드 통과 | ●(run_batch) |
| F-20 | (2단계) AnySplat env 빌드, F-07과 같은 점검(448 중앙 자르기, 불투명도 [0,1] 처리) | 위와 같음 | ●(`--methods FF-AS`) |

F-01~F-10이 통과하고 첫 실행까지 끝나면 서버에서 `bash ~/pw/patchwork/recon/eval/server/freeze_pins.sh`로 상류 저장소 커밋을 고정(`server/pins.env`)하고 저장소에 커밋한다(재현성, QA K2).

## 7. 사양과 비용 추정 (상한 300달러, HD-20)

가격: L40S **$2.079/h**, A100 SXM4 80GB **$2.470/h** (verda.com/gpu-instances, 2026-11-23 확인), 10분 단위 과금.
아래 시간은 **추정**이고, 첫 서버 실행(점검표 F-13)에서 실측해 다시 계산한다. 근거는 제출보고 7절.

| 작업 | L40S 분/세션 (추정) |
|---|---|
| 참조 SfM (225장, CPU SIFT·순차 매칭 + GLOMAP + COLMAP) | 8–15 |
| 1단계 4종 × 3길이 (콜드 로드·워밍업 포함, S1–S4 30초는 3회 반복) | 20–30 |
| 지표(gsplat 렌더, LPIPS, 정렬·C2C) | 5–10 |
| **소계 (기본 실행)** | **35–55** |
| B2 (30k, 60초만) | +15–25 |
| AnySplat (2단계) | +5 |
| B1 (모델 선택 뒤, 3길이) | +8–12 |

**세션 수는 HD-25(독립 게이트 8세션 추가)로 최소 57 / 전체 93이다**(이전 표는 약 49). L40S, 준비(bootstrap) 회당 약 $1–2 × 약 6회 ≈ $10, 점검·재실행 여유 20 %를 넣은 합계:

| 범위 | 기본 실행만 | B2를 모든 세션에 추가 |
|---|---|---|
| 최소 57세션 | 인스턴스 $69–109 → **합계 약 $95–142** | $99–158 → **합계 약 $131–202** |
| 전체 93세션 | $113–177 → **합계 약 $147–225** | $161–258 → **합계 약 $205–321** |

- 전체 93세션에 B2까지 모두 더하면 상한 300달러를 **넘을 수 있다**. B2는 60초 세션과 일부 세션에만 쓰거나(`--with-b2` 선택 사용) F-13 실측 뒤 다시 계산한다. 실측으로 세션당 시간이 달라지면 이 두 표를 새 세션 수로 다시 계산한다.
- `run_batch.sh`가 실행마다 GPU 종류·시간·비용을 `costlog/`에 남기고, `pull_results.sh`가 누적과 남은 예산을 보여 준다. 모르는 GPU(단가 없음)이면 $0으로 조용히 기록하지 않고 경고와 종료 코드 3을 낸다(`VERDA_PRICE_PER_H`로 단가를 준다).
- 실제 청구액은 `python3 recon/eval/server/costlog.py manual --usd <금액> --note "Verda 청구"`로 넣는다(저장소 루트에서).
  `total`은 기본으로 추정치와 수동 입력을 **합산**한다(이중 계상, 보수적). 청구서 금액을 넣은 뒤에는 `costlog.py total --dir ~/Claude/PATCHWORK_data/eval_reports --prefer-manual`로 추정 대신 청구액을 쓴다.

## 8. 알려진 한계·확인 필요

- GPU에서만 확인되는 항목(래퍼 API·규약, gsplat·LPIPS·SPZ, 시간·메모리)은 위 **첫 서버 실행 점검표**로 확인한다. `selftest_gpu.sh`가 대부분을 자동 확인한다.
- GEO-2(외벽)는 건물 윤곽 자료가 아직 없어 `null`이다(표에는 "연결대기"). A 경로의 중립 점군(AR 자세 고정 삼각측량)도 아직 없어 A 경로 C2C는 "미구현 → 판정 불가"이며 세션 정렬 실패와 구분해 표시한다.
- 스케일이 관측 불가(정면 + 측면만 보이는 장면)이면 카메라 높이 1.45 m 사전값 오차가 GEO-1에 그대로 들어간다(합성 시험: 사전값 2.9 % 오차 → 지면 C2C 0.2 m). 이 장면의 지면 C2C 칸은 `*`("스케일=사전값, 상대 비교만")로 표시하고 강조하지 않는다. 방법끼리의 상대 비교만 유효하다.
- 자세를 입력으로 준 실행(C-pose)의 ATE·ARE·RPE는 입력 자세를 되돌려 받은 값이라 비교할 수 없다. 표에 "입력 자세 — 비교 불가"로 나오고 강조·순위에서 빠진다(외관·기하 지표는 그대로 비교한다).
- 이미 있는 `derived/sfm_*` 폴더를 B1/B2의 입력으로 쓸 때 그 폴더가 보류 프레임을 등록했으면 그 실행은 `LEAK_SFM_INCLUDES_HELDOUT`로 거부한다(하네스가 만든 폴더는 보류 후보를 뺀다).
- CPU 렌더러(`cpu-zbuffer`) 수치는 시험·예시용이다. 실제 결과는 gsplat 렌더러로만 낸다.
- 보낼 수 없는 파일: export에는 jpg·png·csv·json·txt만 허용한다(`derived/` 아래 `.npy`만 예외). 참조 SfM의 COLMAP 이진 모델(`.bin`) 등은 맥에서 push하지 않는다(서버에서 만든다).
- 맥 화면 스크린숏은 아직 없다(콘솔 화면 이름은 Verda가 바꿀 수 있음). 막히면 화면을 S2에 보낸다.

## T-018: 보류 자세 진단 (`--heldout-pose`, HF 작업 `HELDOUT_POSE`)

(T-019 이후) 채점 배치는 아래 T-019 절의 `appearance.heldout_pose_primary`를 따른다. 이 진단은 채점 값을 바꾸지 않는다. 기본값 `interp`이면 아무것도 더하지 않는다.
`--heldout-pose interp,ref_sim3,ttpo`(또는 `all`)이면 실행마다 `appearance.heldout_pose_diag`, `heldout_pose_diag.csv`,
`diag/heldout_pose_<id>.jpg`가 생긴다(`recon/eval/heldout_diag.py`).

- `ref_sim3`: 기준 자세 k를 자세 지표의 Sim3 역변환으로 모델 좌표계에 옮긴 값. 공정성: 모든 방법에 같은 규칙, Sim3는 **입력 프레임만**으로
  추정(ATE와 같은 정렬), 보류 프레임의 픽셀·자세는 변환 추정에 쓰지 않는다. 성질 차이: 방법의 k 자세 오차가 외관 값에서 빠진다(Sim3 잔차만 남음).
  "카메라를 바로 줬을 때의 렌더 품질"로 읽고, 자세 품질은 POS 지표로만 본다. 보류 프레임의 기준 자세가 있어야 한다(DL3DV: 있음, S 경로 참조 SfM: 없음, 4.2-5).
- `ttpo`: 현행 TTPO(SA1a, 프레임 전체, 누출 있음), gsplat + CUDA에서만.
- 2D 정합 상한, interp 대 기준 자세 차(°, 장면 크기 대비 %, px), 기준 궤적 자체의 중간값 오차, 판정 `PLACEMENT`(ref_sim3가 3 dB 이상 높음) /
  `PLACEMENT_MINOR` / `QUALITY` / `UNDECIDED`.

`python -m recon.eval.heldout_sim --out <dir>`: 걸으며 2 fps로 찍을 때 중간값 오차를 합성 궤적으로 추정한다.

## T-019: 보류 프레임 외관의 1차 배치 = ref_sim3 (결과 스키마 `p0-eval-result/1.1-draft`)

사용자 결정(2026-12-17). 1차 외관 값(`appearance.psnr_db`, `ssim`, `lpips_alex`, `hole_pct`, `psnr_cc_db`)은 **ref_sim3** 배치로 계산한다:
보류 프레임 k의 기준 자세를 **입력 프레임 대응만으로** 맞춘 Sim3(방법 → 기준, 카메라 중심 Umeyama, 자세 지표와 같은 min_spread)의 역변환으로
모델 좌표계에 옮겨 놓는다. 보류 프레임은 방법이 자세를 돌려줘도 변환 추정에서 뺀다(`run_all.placement_sim3`). 내부 파라미터는 이웃 평균(종전과 같음).
옛 1차(이웃 중간값)는 `appearance.interp_*`로 항상 함께 낸다. `--heldout-pose-primary interp`(HF `HELDOUT_PRIMARY=interp`)로 되돌릴 수 있다.

- 기록: `heldout_pose_primary`, `heldout_pose_status`(OK / NO_REFERENCE / SIM3_DEGENERATE / SIM3_FAILED / HELDOUT_REF_MISSING),
  `ref_sim3_status`, `heldout_ref_source`, `heldout_sim3`(쓴 입력 프레임 id, 배율, 중심 RMSE), `ref_sim3_*`, `interp_*`.
  1차 상태가 OK가 아니면 1차 값은 비우고(None) 플래그만 낸다. 실패 처리(절단 대입)는 프로토콜이 정한다.
- `renders/<id>_render.png` = 1차 렌더(QA 재측정용), `<id>_render_interp.png`(또는 `_render_ref_sim3.png`) = 다른 배치. `per_frame.csv`에 두 배치의 값.
- 보류 기준 자세의 출처: A 경로 기기 자세, DL3DV 자체 모델(모든 프레임). **S 경로 참조 SfM은 보류 프레임을 뺀다(4.2-5)** →
  `sfm.register_heldout_for_eval`: 참조 모델(sparse/)을 **고정**하고 보류 프레임만 등록(pycolmap SIFT, 이웃 입력 프레임의 삼각측량 관측과
  2D–3D 대응, `estimate_and_refine_absolute_pose`, 인라이어 ≥ 30·≥ 25 %). 결과는 `derived/sfm_eval_<tool>-<version>/`(입력 자세는 그대로 복사).
  `--eval-register auto`(기본)면 필요할 때 하네스가 만든다.
- 분리: `session.py`는 `sfm_eval_*`(또는 `purpose = evaluation_only_heldout_registration`)를 `sess.sfm`이 아니라 `sess.sfm_eval`에만 싣는다.
  방법·B1·B2·자세 기준은 `sess.sfm`만 본다. 넘기는 곳에서 `assert_not_eval_sfm`이 한 번 더 막는다(`LEAK_EVAL_SFM_AS_INPUT`).
  `LEAK_SFM_INCLUDES_HELDOUT`는 지금처럼 방법 입력 SfM에만 걸린다.
- 옛 결과(1.0-draft)는 `results.upgrade_view`(하네스)와 `research/analysis/loader.py`가 "interp가 1차"로 표시해 읽는다(파일은 고치지 않음).
  두 정의를 한 분석에 섞지 말 것(`loader.primary_mix`).
- 합성 장면(`synth_scene.build`)은 `derived/sfm_eval_synthetic-1.0.0/`(보류 포함 참값 자세)를 함께 쓴다(`eval_reference=False`로 끔).

## T-019: DL3DV 연속 구간 추출 (`--sampling contig`, HF `SAMPLING=contig`)

`tools/open_data/dl3dv_to_session.py --sampling contig [--segment-start 0.25]`: 영상 전체에서 고르게(`uniform`) 대신 **연속 구간**을 실제 촬영 간격(2 fps)으로 뽑는다.
DL3DV 등록 프레임의 원래 비율 = 프레임 번호 범위 / 라벨의 영상 길이(`duration_s`)(transforms.json에 fps 키가 있으면 그것). 간격 = round(비율 / 2),
실제 비율은 `capture.video.extraction.fps`에 넣는다(예: 3.75 fps → 2장마다, 1.876 fps). 세션 날짜는 20240102(uniform 20240101)라 id가 겹치지 않는다.
`frames.csv`의 t_device는 하네스 0.5 초 격자에 맞춰 index/2로 두고, 실제 간격은 meta notes·`extensions.open_data.contig`에 적는다.
