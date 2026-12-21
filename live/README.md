# live/ — PATCHWORK-LIVE (실시간 3D 복원 독립 모듈)

폰 영상(나중에는 카메라)을 **한 프레임씩 받으면서** 지도를 조금씩 키우는 모듈. 디지털 트윈 본 프로젝트(`recon/eval` P0 하네스)의
모델 래퍼를 그대로 빌려 쓰되, 저장소 안의 **독립 패키지**로 따로 검증한다.

- 현재 단계: **L0 재생 스트림**(카드 L-001) + **L0b 상주 worker·GPU 단계**(카드 L-002). 녹화된 계약 세션을 실시간 속도(가상 시계)로 흘려보내고, 창(window) 단위로 기존 래퍼를 반복 호출한다.
- 새 모델 설치 없음. 작업 공간(CPU 2코어, GPU 없음)에서는 합성 장면 + 가짜 방법 `SYN-PTS`로만 끝까지 시험했다. **실제 모델(FF-MA)은 L-002의 `STAGE=live` GPU 작업으로 처음 돈다(아래 5절). 그 전까지 모든 수치는 합성 값이다.**
- 의존 방향 고정: `live → contracts, recon`만. 저장소의 다른 최상위 패키지(목록은 시험이 저장소를 훑어 자동으로 만든다; 동적 import 포함)는 `live`를 import하지 않는다(`tests/test_dependency_direction.py`). GPU 진입점 `tools/open_data/hf_job_entry.sh`는 `python -m live.run`을 **별도 프로세스로 실행**할 뿐 import하지 않는다.

## 1. 구조

```
ReplaySource ──패킷──▶ KeyframeSelector ──키프레임──▶ WindowCaller ──창 결과──▶ 정렬(Sim3) ──▶ GlobalMap ──▶ 스냅숏/계측
 (source.py)            (keyframes.py)                 (window.py)                  (map.py)         (map.py)     (telemetry.py)
                                                         │ 스테이징 폴더 → python -m recon.eval.worker → method_out
조절기 controls.py (감도·정도 → 설정 묶음)   오프라인 비교 evaluate.py   CLI run.py   타임라인 timeline_page.py   루프 pipeline.py
```

| 파일 | 하는 일 |
|---|---|
| `source.py` | `StreamSource`(인터페이스) · `ReplaySource`: 세션 → `FramePacket`(frame_id, t, 이미지, 있으면 기기 자세·내부 파라미터, 도착 시각). 가상 시계 기본, `realtime=True`면 실제 속도. 결함 주입: 프레임 탈락 비율, 지연 급증(씨앗 고정) |
| `keyframes.py` | v0 키프레임: 최소/최대 시간 간격 + (기기 자세 있으면) 이동·회전, 없으면 32×24 회색 축소 영상 차이 |
| `window.py` | 최근 N장·보폭 S로 래퍼 호출. **P0와 같은 경로**(입력 프레임만 담긴 스테이징 폴더 → 래퍼 → 카메라 + 프레임별 점). runner 3가지: `worker`(호출마다 새 프로세스 `recon.eval.worker`, L-001), `resident`(L-002: `live.resident` 서버 1개, 모델 1회 적재), `inproc`(이 프로세스에서 1회 적재). 호출마다 적재 / 추론 / 나머지 시간을 나눠 기록 |
| `resident.py` | 상주 worker(L-002). 서버 `python -m live.resident`는 방법 환경의 파이썬(`PATCHWORK_PY_FF` 등)으로 떠서 모델을 한 번 적재하고, 표준입출력 JSON 줄로 창 요청을 받는다(라이브러리 출력은 stderr로 돌려 프로토콜을 보호). 클라이언트 `ResidentWorker`: 시작·적재 시간 제한, 호출 시간 제한, 죽거나 시간 초과면 다음 호출에서 재시작(그 호출에 적재 시간 기록) |
| `probe.py` | GPU 단계 사전 점검: 상주 worker 시작 + 워밍업 + 첫 3장 호출, 파이썬 경로·HF_HOME·프레임별 점 확인 → `probe.json` |
| `compare_page.py` | 여러 실행 → `live_summary.md/.csv`, 한 페이지 `live_compare.html` |
| `map.py` | 창 → 전역 정렬, 다시점 일치 점수, 복셀 누적, 신뢰도, 메모리 상한 |
| `controls.py` | 감도·정도(0~1) → 구체 설정, 프리셋 `preview`·`balanced`·`precise` |
| `telemetry.py` | 단계별 지연, 첫 지도까지 시간, 갱신 빈도, 점 수·커버리지 추이, 최대 메모리(가상·벽시계 둘 다) |
| `evaluate.py` | 같은 키프레임을 **한 번에** 넣은 배치와 비교 → "실시간 손실" |
| `pipeline.py` | 위를 잇는 루프 |
| `run.py` | CLI, 결과 JSON(`live-run/0.1-draft`) |
| `timeline_page.py` | 외부 CDN 없는 단일 HTML(재생·슬라이더·궤적·신뢰도 색·감도 슬라이더·지연 그래프·요약), 4시점 PNG |

## 2. 핵심 규칙 (v0)

- **창 일정**: 키프레임이 N장 모이면 첫 호출, 이후 새 키프레임 S장마다 최근 N장으로 호출, 스트림이 끝나면 남은 키프레임으로 한 번 더. N장이 안 되면 끝에서 한 번. (`window.plan_windows`)
- **작게 시작하는 첫 창**(`--warm-start K`, L-002): 첫 호출을 키프레임 K장(2..N)에서 하고, 창이 S장씩 자라 N장이 된 뒤부터 미끄러진다. 첫 창의 프레임당 점 예산은 N장 창과 같다. 합성 30초(SYN-PTS, N=8 S=4): 첫 지도 8.36 s → K=3 2.60 s → K=2 1.30 s, ATE 0.82→0.80 %, 배치 지도와 2 % 안 비율 96.5→93.6 %(합성에서만 잰 값).
- **늦은 프레임 정책**(`--late-policy wait|drop`, L-002): `wait`(기본)는 창을 줄 세운다. `drop`은 (1) 도착이 촬영보다 `--late-frame-s`(기본 1 s) 넘게 늦은 프레임을 키프레임 선택 전에 버리고, (2) 처리기가 바빠 새 키프레임이 S장보다 많이 쌓이면 가장 새로운 S장만 남기고 나머지를 버린다(지도와 겹치는 앵커 N−S장은 유지). 버린 수는 결과 JSON `late`. 처리기 시간이 측정값이므로 `drop` 실행은 기계마다 결과가 다를 수 있다(`wait`는 결정적).
- **정렬**: 창과 지도가 공유하는 키프레임(N−S장)으로 Sim3.
  - `centres+depth`(기본): 축척 = 공유 프레임별 "점까지 거리 중앙값" 비의 중앙값, 회전 = 공유 카메라 회전의 코달 평균, 이동 = 카메라 중심.
  - `centres`: 카메라 중심 Umeyama(`recon.eval.metrics.pose.align`). 인접 키프레임 몇 장은 기저선이 짧아 **축척이 창마다 표류**한다(합성 장면 20초: ATE 3.9 % vs 배치 0.55 %). `centres+depth`로 0.68 %(배치의 약 1.2배)로 줄었다 — 합성 장면에서만 잰 값.
  - 좌표 변환은 `contracts.conventions`만 쓴다(정준 자세 `patchwork-gl-c2w-v1`).
- **다시점 일치**: 한 창 안에서 프레임 f의 점은, 다른 프레임 g에 점의 거리 × 허용 폭 % 안에 점이 있으면 g의 지지를 받는다. 점수 = 지지 프레임 수 / min(3, 비교 프레임 수). 0이면 버린다.
- **누적**: 창마다 지도에 아직 없는 **새 프레임의 점만** 넣는다(각 프레임은 한 번만 적분 → `n_views` = 복셀을 본 서로 다른 프레임 수). 복셀 = `voxel_frac × 첫 창의 카메라–점 거리 중앙값`(모델 세계는 축척이 임의라서 상대 크기).
- **신뢰도**(0~1) = 0.5 × min(n_views/4, 1) + 0.5 × 평균 일치 점수.
- **메모리 상한** `max_points`(복셀 수): `coarsen`(기본) = 복셀 1.5배로 키워 다시 병합(상한 아래로 내려갈 때까지, n_views는 병합 복셀 중 최댓값 = 하한), `evict_low_conf` = 신뢰도 낮은 복셀부터 상한의 90 %까지 버림. 사건은 `map.cap_events`에 남는다.

## 3. 조절기: 감도와 정도

| 축 | 0 → 1 | 적용 |
|---|---|---|
| 감도 | 키프레임 영상 차이 0.10→0.01, 이동 0.5→0.05 m, 회전 15→2°, 최소 간격 0.75→0.125 s, 최대 간격 3→1 s | 적용 |
| 감도 | 점 신뢰도 문턱 0.8→0.1, 일치 허용 폭 0.5→5 %, 최소 관측 3→1 | 적용(신뢰도 문턱·최소 관측은 내보내기·표시 기준) |
| 정도 | 창 길이 4→16(보폭 기본 N/2), 복셀 2 %→0.5 %, 지도 상한 5만→40만, 프레임당 점 2,500→20,000 | 적용 |
| 정도 | 입력 해상도 252→518, 표현(점→가우시안), 정제 스텝 0→2000 | **자리표시**(`placeholders`, `applied: false`) — L3 |

프리셋: `preview`(감도 0.7, 정도 0.1) · `balanced`(0.5, 0.5) · `precise`(0.3, 0.9). 모든 결과 JSON의 `settings`에 전체 설정이 남는다.
감도↑ → 통과 점 수↑ 단조성은 시험으로 확인(합성 장면, 감도 0.1/0.5/0.9). 본격 민감도 실험은 L2.

## 4. 실행

```bash
cd <저장소 루트>
pip install -r recon/eval/requirements-cpu.txt
python3 -c "from recon.eval import synth_scene; print(synth_scene.build('/tmp/pw_syn', duration_s=30))"   # 합성 세션 + truth
python3 -m live.run --session /tmp/pw_syn/export/zz-misc/20261207_iph13mini_001 --method SYN-PTS \
    --truth /tmp/pw_syn/truth/20261207_iph13mini_001.npz --window 8 --stride 4 --preset balanced --out /tmp/pw_live
# 선택: --drop 0.1 --spike-prob 0.1 --spike-s 2 --seed 0 --realtime --runner resident|inproc --align centres --overflow evict_low_conf --max-points 50000
#       --warm-start 3 --late-policy drop --late-frame-s 1 --syn-world per_call --no-prewarm --call-timeout 600 --load-timeout 1800
python3 -m pytest -q live
```

산출: `<out>/live_run.json`, `<out>/timeline.html`, `<out>/map_final.npz`(점·색·신뢰도·관측 수).

### 결과 JSON `live-run/0.1-draft` 주요 키

| 키 | 내용 |
|---|---|
| `session` | 소스 설명(탈락·지연 주입 수, 시계 종류) |
| `method` | 코드, runner(worker/inproc), 호출 경로 |
| `settings` | 감도·정도·프리셋과 구체 설정 전체 |
| `keyframes` | 키프레임 id, 채택/거부 사유 집계 |
| `windows[]` | 창별 프레임, 상태, 시간(load/preprocess/infer/postprocess/overhead/stage/wall), 정렬(모드·공유 수·축척·중심 RMSE), 점 수(입력·일치 탈락·적분), 계측 |
| `map` | 복셀 수, 복셀 크기, 상한 사건, 내보내기 통과 수 |
| `telemetry` | `first_map_s`(가상·벽시계), `latency_s`, `update_interval_s`, `update_rate_hz`, `stages_s`, `keeps_up`, `memory` |
| `offline_comparison` / `realtime_loss` | 라이브 vs 배치: 궤적 ATE %·ARE °, 점 정확도·완성도(합성 정답 있을 때), 차이 |
| `metrics` (L-002) | 실데이터 비교: `trajectory`(기준 자세 대비 라이브·배치 ATE·ARE), `map_agreement`(라이브 지도 ↔ 배치 지도: 키프레임 중심 Sim3 후 최근접 거리 중앙값, 장면 크기 대비 %, 1·2·5 % 안 비율, 양방향), `timing`(첫 지도, 지연 중앙·p90, 창당 추론 첫/이후, 부하율, 입력 따라감, GPU 메모리), `limits`(기하 정답 없음) |
| `resident` (L-002) | 상주 worker: 파이썬 경로, 시작·import·적재·워밍업 시간, 첫 창 추론, 이후 창 추론 중앙·최대, 재시작 수, GPU 메모리 최대 |
| `late` (L-002) | 늦은 프레임 정책과 버린 프레임·키프레임 수 |
| `determinism.digest` | 키프레임·전역 자세·지도 해시(같은 세션·설정·씨앗 → 같은 값; 시간은 제외) |

**시간 해석**: 가상 시계 = 재생 일정 + 이 컴퓨터에서 잰 계산 시간, 처리기 1개(직렬) 가정. 지연 = 창의 마지막 키프레임 도착 → 지도 갱신 완료.
`worker` runner는 호출마다 새 프로세스라 SYN-PTS에서도 호출당 약 0.4 s가 프로세스 시작·import에 든다(`overhead`). `resident`는 이 비용이 없다(합성 12초 장면 지연 중앙 0.73 → 0.26 s, 이 CPU).

## 5. GPU에서 실제 모델로 돌리기 (L-002, `STAGE=live`)

Hugging Face Jobs(L40S)에서 한 작업으로 돈다. 제출 인자는 `pw-out/L-002/GPU_제출안내.md`.

```
env → unpack(코드가 $PW_HOME/patchwork에 있으면 그대로, BUNDLE_INFO.txt 없어도 됨) → base → fetch → convert → guard(zz-misc 공개 데이터만)
 → bootstrap(ff 환경만, 가중치 미리 받기 없음) → live_weights(라이브 방법 가중치만 HF_HOME으로, soft)
 → live_probe(상주 worker 시작 + 워밍업 + 3장 호출; 실패하면 실행은 건너뛰고 로그·probe.json 업로드)
 → live_<실행> × LIVE_RUNS(각각 soft: 하나가 실패해도 다음 실행) → live_summary → 업로드(runs/live-<UTC>/)
```

| 실행(`LIVE_RUNS`) | 설정 |
|---|---|
| `main`(주 실행) | balanced + warm start(`LIVE_WARM`=3) |
| `preview` / `precise` | 해당 프리셋 + warm start |
| `nowarm` | balanced, warm start 없음(비교) |
| `drop30` | balanced + warm start + 프레임 탈락 30 %(`LIVE_DROP`, 씨앗 0) — 결함이 실제 모델 품질에 주는 영향(L-001 검수 M1) |

- 모든 실행은 `python -m live.run --runner resident --device cuda`를 ff 환경 파이썬(`$PW_HOME/venvs/ff/bin/python` = `PATCHWORK_PY_FF`)으로 실행하고, 상주 worker도 같은 파이썬으로 뜬다(`run_all.python_for_env("ff")`). `PYTHONPATH`=저장소, `HF_HOME`=`$PW_HOME/hf`.
- 상주 worker는 래퍼에 `PW_WRAPPER_OUTPUT=frame_points`를 준다: MapAnything 래퍼의 `run()`(같은 전처리·`infer` 인자·`pred['mask']`)은 그대로이고, 후처리에서 점→가우시안 규칙과 진단만 건너뛴다. 프레임별 점 배열은 기존 `frame_points.npz`와 같다(시험으로 비트 단위 확인).
- 실행마다 상주 worker가 새로 떠서 모델을 다시 적재한다(실행 사이 공유 없음). 적재·워밍업은 스트림 전이라 가상 시계 지연에 넣지 않고 따로 기록한다.
- 결과: `reports/live/<실행>/live_run.json`, `timeline.html`, `_work/resident_worker.log`; `reports/live/probe.json`, `live_compare.html`, `live_summary.csv`; `logs/live_summary.md`(업로더가 .md는 logs 아래만 올림), 단계별 `logs/live_*.log`. `map_final.npz`는 올리지 않는다.
- CPU 사전 검증: `live/tests/test_gpu_stage.py`가 GPU 전용 단계(env·base·bootstrap)와 내려받기만 스텁으로 바꾸고, 합성 DL3DV 장면의 실제 변환·guard·probe·5실행(SYN-PTS, resident, cpu)·요약·업로드 스테이징까지 끝까지 돌린다. `DRY_LIVE=1 STAGE=dry`는 단계 목록만 찍는다.
- 실데이터 지표의 한계: DL3DV에는 기하 정답(라이다 등)이 없다. 궤적은 DL3DV 제공 자세 대비, 지도는 같은 키프레임을 한 번에 처리한 배치 지도와의 일치도일 뿐 정확도가 아니다.

직접 돌릴 때(P0 서버 준비가 된 GPU 기계):

```bash
cd ~/patchwork
PATCHWORK_PY_FF=/path/to/venvs/ff/bin/python HF_HOME=/path/to/hf \
  /path/to/venvs/ff/bin/python -m live.run --session <export 세션> --method FF-MA --device cuda --runner resident \
  --preset balanced --warm-start 3 --out /data/live/main
```

## 6. 다음 단계

| 단계 | 내용 |
|---|---|
| L0b (L-002) | 상주 worker(`--runner resident`), warm start, 늦은 프레임 정책, 실데이터 지표, GPU 단계 `STAGE=live` — **GPU 결과 대기** |
| L1 | 스트리밍 모델 비교(창 호출 FF-* vs 스트리밍 전용 모델 — 후보는 별도 조사, 라이선스 확인 필요), 실제 GPU에서 지연·손실 측정 |
| L2 | 조절기 실험: 감도·정도 격자 × 세션 → 손실·지연·점 수 곡선, 프리셋 재조정 |
| L3 | 점진 스플랫: 창 결과를 가우시안으로, 짧은 정제 스텝, 자리표시 설정(해상도·표현·정제) 활성화 |
| L4 | 라이브 카메라 소스(`StreamSource` 구현: 폰 → 서버 전송, 기기 자세 사용) |
| L5 | 트윈 연결: 라이브 지도를 지도 블록(OSM 정렬, `geo_align`)에 올리기 |

## 7. 범위 밖 (이 카드)

- 사생활(블러): 사용자 결정으로 런칭 때 적용. 지금 `ReplaySource`는 계약 세션(이미 블러된 export)을 읽는다. GPU 단계는 공개 데이터(zz-misc) guard를 그대로 쓴다.
- 합성 방법의 창별 임의 세계(`PW_SYN_WORLD=per_call`)는 창마다 다른 Sim3만 준다. 실제 모델처럼 창마다 **모양**이 다르게 틀어지는 것은 흉내 내지 않는다.
- 루프 닫기·전역 최적화, 점 기반 정렬 정제, 다중 처리 레인.
