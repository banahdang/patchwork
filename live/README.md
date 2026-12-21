# live/ — PATCHWORK-LIVE (실시간 3D 복원 독립 모듈)

폰 영상(나중에는 카메라)을 **한 프레임씩 받으면서** 지도를 조금씩 키우는 모듈. 디지털 트윈 본 프로젝트(`recon/eval` P0 하네스)의
모델 래퍼를 그대로 빌려 쓰되, 저장소 안의 **독립 패키지**로 따로 검증한다.

- 현재 단계: **L0 재생 스트림**(카드 L-001). 녹화된 계약 세션을 실시간 속도(가상 시계)로 흘려보내고, 창(window) 단위로 기존 래퍼를 반복 호출한다.
- 새 모델 설치 없음. 작업 공간(CPU 2코어, GPU 없음)에서는 합성 장면 + 가짜 방법 `SYN-PTS`로만 끝까지 시험했다. **실제 모델(FF-MA 등)로는 아직 돌려 보지 않았다.**
- 의존 방향 고정: `live → contracts, recon`만. `contracts`·`recon`·`tools`·`research`는 `live`를 import하지 않는다(`tests/test_dependency_direction.py`).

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
| `window.py` | 최근 N장·보폭 S로 래퍼 호출. **P0와 같은 경로**(입력 프레임만 담긴 스테이징 폴더 → worker → `method_out`). `frame_points.npz`(T-017, `PW_FRAME_POINTS_MAX`)에서 프레임별 점을 받는다. 호출마다 모델 적재 / 추론 / 나머지 시간을 나눠 기록. `runner="inproc"`는 래퍼를 한 번만 적재해 재사용(상주 서버 미리보기) |
| `map.py` | 창 → 전역 정렬, 다시점 일치 점수, 복셀 누적, 신뢰도, 메모리 상한 |
| `controls.py` | 감도·정도(0~1) → 구체 설정, 프리셋 `preview`·`balanced`·`precise` |
| `telemetry.py` | 단계별 지연, 첫 지도까지 시간, 갱신 빈도, 점 수·커버리지 추이, 최대 메모리(가상·벽시계 둘 다) |
| `evaluate.py` | 같은 키프레임을 **한 번에** 넣은 배치와 비교 → "실시간 손실" |
| `pipeline.py` | 위를 잇는 루프 |
| `run.py` | CLI, 결과 JSON(`live-run/0.1-draft`) |
| `timeline_page.py` | 외부 CDN 없는 단일 HTML(재생·슬라이더·궤적·신뢰도 색·감도 슬라이더·지연 그래프·요약), 4시점 PNG |

## 2. 핵심 규칙 (v0)

- **창 일정**: 키프레임이 N장 모이면 첫 호출, 이후 새 키프레임 S장마다 최근 N장으로 호출, 스트림이 끝나면 남은 키프레임으로 한 번 더. N장이 안 되면 끝에서 한 번. (`window.plan_windows`)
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
# 선택: --drop 0.1 --spike-prob 0.1 --spike-s 2 --seed 0 --realtime --runner inproc --align centres --overflow evict_low_conf --max-points 50000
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
| `offline_comparison` / `realtime_loss` | 라이브 vs 배치: 궤적 ATE %, 점 정확도·완성도(합성 정답 있을 때), 차이 |
| `determinism.digest` | 키프레임·전역 자세·지도 해시(같은 세션·설정·씨앗 → 같은 값; 시간은 제외) |

**시간 해석**: 가상 시계 = 재생 일정 + 이 컴퓨터에서 잰 계산 시간, 처리기 1개(직렬) 가정. 지연 = 창의 마지막 키프레임 도착 → 지도 갱신 완료.
지금 worker는 호출마다 새 프로세스라 SYN-PTS에서도 호출당 약 0.4 s가 프로세스 시작·import에 든다(`overhead`).

## 5. GPU에서 실제 래퍼로 돌리기 (추정 — 아직 해 보지 않음)

방법 코드만 바꾸면 같은 경로로 돈다는 것이 설계 의도다. P0 서버 준비(`recon/eval/README.md` 5절)가 된 Verda 인스턴스에서:

```bash
cd ~/patchwork
PATCHWORK_VENVS=/path/to/venvs python3 -m live.run --session <블러된 export 세션> --method FF-MA --device cuda \
    --window 8 --stride 4 --preset balanced --out /data/live/FF-MA_s1     # --truth 없음 → 궤적 손실만
```

- `PATCHWORK_VENVS`/`PATCHWORK_PY_<ENV>`로 방법별 파이썬 환경을 고르는 규칙은 `run_all.python_for_env` 그대로다.
- **예상 문제(확인 필요)**: 호출마다 가중치를 새로 적재한다(수 초~수십 초 추정) → 실시간 불가. `--runner inproc`은 한 번만 적재하지만 그 환경의 파이썬으로 `live.run`을 실행해야 한다(방법 환경에 numpy·scipy·PIL만 있으면 됨, 추정). 제대로 된 해법은 상주 서버(다음 카드).
- 피드포워드 래퍼는 worker에서 워밍업을 하므로 `live`는 `--no-warmup`을 넘긴다(첫 호출이 느릴 수 있음).
- 점 출력 모델(MA, DA3, VGGT, π3)은 `frame_points.npz`를 낸다. AnySplat처럼 가우시안만 내면 가우시안 중심을 점으로 쓰고 프레임 귀속이 없어 다시점 일치가 꺼진다(`points_source="gaussians"`).
- 실제 모델은 창마다 깊이 축척이 다를 수 있어 `centres+depth` 정렬이 더 중요해질 것으로 본다(추정). 점 기반 ICP 정제는 아직 없다.

## 6. 다음 단계

| 단계 | 내용 |
|---|---|
| L0b (다음 카드 제안) | 상주 서버 worker(모델 1회 적재, 창마다 요청) — 적재 시간이 호출마다 드는 문제 해소. 같은 `WindowCaller` 인터페이스 |
| L1 | 스트리밍 모델 비교(창 호출 FF-* vs 스트리밍 전용 모델 — 후보는 별도 조사, 라이선스 확인 필요), 실제 GPU에서 지연·손실 측정 |
| L2 | 조절기 실험: 감도·정도 격자 × 세션 → 손실·지연·점 수 곡선, 프리셋 재조정 |
| L3 | 점진 스플랫: 창 결과를 가우시안으로, 짧은 정제 스텝, 자리표시 설정(해상도·표현·정제) 활성화 |
| L4 | 라이브 카메라 소스(`StreamSource` 구현: 폰 → 서버 전송, 기기 자세 사용) |
| L5 | 트윈 연결: 라이브 지도를 지도 블록(OSM 정렬, `geo_align`)에 올리기 |

## 7. 범위 밖 (이 카드)

- 사생활(블러): 사용자 결정으로 런칭 때 적용. 지금 `ReplaySource`는 계약 세션(이미 블러된 export)을 읽는다.
- 루프 닫기·전역 최적화, 점 기반 정렬 정제, 다중 처리 레인.
