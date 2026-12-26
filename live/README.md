# live/ — PATCHWORK-LIVE (실시간 3D 복원 독립 모듈)

폰 영상(나중에는 카메라)을 **한 프레임씩 받으면서** 지도를 조금씩 키우는 모듈. 디지털 트윈 본 프로젝트(`recon/eval` P0 하네스)의
모델 래퍼를 그대로 빌려 쓰되, 저장소 안의 **독립 패키지**로 따로 검증한다.

- 현재 단계: **L0 재생 스트림**(카드 L-001) + **L0b 상주 worker·GPU 단계**(카드 L-002). 녹화된 계약 세션을 실시간 속도(가상 시계)로 흘려보내고, 창(window) 단위로 기존 래퍼를 반복 호출한다.
- 새 모델 설치 없음. 작업 공간(CPU 2코어, GPU 없음)에서는 합성 장면 + 가짜 방법 `SYN-PTS`로만 끝까지 시험했다. 실제 모델(FF-MA)은 `STAGE=live` GPU 작업에서 돌렸다(L-002 ~ L-004). **L-005의 구간별 T2와 닻은 아직 GPU에서 돌리지 않았다**(CPU 스텁과 합성으로만 시험).
- **기본 프리셋은 `preview`**(사용자 결정 2026-12-22): 새 장면이 수 초 안에 붙는 것(T1)이 먼저고, 화질은 T2가 뒤에서 보완한다. 이름은 `preview`지만 시험용이 아니라 본 설정이다. 같은 뜻의 별칭 `default`, `fast`. 이 문서의 합성 수치에는 "합성"이라고 적는다.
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
| `evaluate.py` | 같은 키프레임을 **한 번에** 넣은 배치와 비교 → "실시간 손실". 궤적 지표는 하네스 함수 `recon.eval.metrics.pose.pose_metrics` 그대로(L-003) |
| `diagnose.py` | 평가 전용 진단(`--diag`, L-003): 오라클 정렬, 창별 오차, 정렬 방식 재연, 하네스와 같은 입력의 한 번 호출. 스트림이 끝난 뒤 저장해 둔 창 결과로만 계산한다(라이브 digest 불변) |
| `grid.py` | 설정 격자(L-003): 창:보폭:해상도 여러 점을 모델 적재 1회로 돌려 `grid.json` |
| `replay_align.py` | 기록해 둔 창별 자세(`window_poses.json`)로 정렬 방식을 다시 비교(L-004, GPU·모델 필요 없음) |
| `refine.py` | T2(L-004): 스트림이 끝난 뒤 라이브 점·자세에서 시작하는 짧은 gsplat 정제와 평가 |
| `schedule.py` | 구간 나누기와 T1/T2 스케줄러(L-005): 처리기 한 줄, T1 우선, 정제는 N스텝 조각으로 |
| `refiner.py` | 상주 정제 worker(L-005): 추론 worker와 다른 프로세스, 조각마다 GPU를 돌려줌. CPU 스텁은 정해 둔 시간 모형 |
| `segments.py` | 구간 넘겨주기, 스트림 뒤 채점(보류 프레임, 오프라인 비교, 경계 차이), 페이지 그림, 가우시안 내보내기(L-005) |
| `anchors.py` | 창에 섞을 옛 키프레임 고르기(L-005, 기본 꺼짐) |
| `pipeline.py` | 위를 잇는 루프. `on_update`로 갱신마다 알림을 받을 수 있다(L-007) |
| `breakdown.py` | 서버 구간을 같은 항목으로 나눔(L-008): 재생과 네트워크 경로 공용 |
| `preview.py` | 창 사이의 짧은 미리보기 호출, 잠정 점(L-008, 기본 꺼짐) |
| `publish.py` · `options.py` | 재생에서도 폰에 보낼 메시지를 만들어 시간·크기를 잼 · 지연 옵션(`live.run`과 서버 공용) (L-008) |
| `accuracy.py` | 폰 세션 끝에서 라이브와 배치의 **불일치**를 잼(L-009). 기준값과 비교한 정확도가 아니다 |
| `lat_grid.py` · `lat_page.py` | 지연 설정 비교: 장면마다 모델 적재 1회로 여러 설정 → 표(json, html, md) (L-008) |
| `net/` | 실제 카메라 연결(L-006)과 빌린 서버에서 띄우기(L-007). `net/README.md` |
| `run.py` | CLI, 결과 JSON(`live-run/0.2-draft`) |
| `timeline_page.py` | 외부 CDN 없는 단일 HTML(재생·슬라이더·궤적·신뢰도 색·감도 슬라이더·지연 그래프·요약), 4시점 PNG |

## 2. 핵심 규칙 (v0)

- **창 일정**: 키프레임이 N장 모이면 첫 호출, 이후 새 키프레임 S장마다 최근 N장으로 호출, 스트림이 끝나면 남은 키프레임으로 한 번 더. N장이 안 되면 끝에서 한 번. (`window.plan_windows`)
- **작게 시작하는 첫 창**(`--warm-start K`, L-002): 첫 호출을 키프레임 K장(2..N)에서 하고, 창이 S장씩 자라 N장이 된 뒤부터 미끄러진다. 첫 창의 프레임당 점 예산은 N장 창과 같다. 합성 30초(SYN-PTS, N=8 S=4): 첫 지도 8.36 s → K=3 2.60 s → K=2 1.30 s, ATE(분포 폭 %) 0.82→0.80 %, 배치 지도와 2 % 안 비율 96.5→93.6 %(합성에서만 잰 값).
- **늦은 프레임 정책**(`--late-policy wait|drop`, L-002): `wait`(기본)는 창을 줄 세운다. `drop`은 (1) 도착이 촬영보다 `--late-frame-s`(기본 1 s) 넘게 늦은 프레임을 키프레임 선택 전에 버리고, (2) 처리기가 바빠 새 키프레임이 S장보다 많이 쌓이면 가장 새로운 S장만 남기고 나머지를 버린다(지도와 겹치는 앵커 N−S장은 유지). 버린 수는 결과 JSON `late`. 처리기 시간이 측정값이므로 `drop` 실행은 기계마다 결과가 다를 수 있다(`wait`는 결정적). `drop`의 이점은 **지연**(수 초 안으로 들어옴)이지 품질이 아니다. `wait`와 `drop`은 남는 키프레임 수가 달라서 두 실행의 ATE는 서로 비교할 수 없다(L-002 표의 2.81 % 대 0.81 %는 정책 효과가 아니라 키프레임 117장 대 약 27장의 차이).
- **정렬**: 창과 지도가 공유하는 키프레임(N−S장)으로 Sim3.
  - `centres+depth`(기본): 축척 = 공유 프레임별 "점까지 거리 중앙값" 비의 중앙값, 회전 = 공유 카메라 회전의 코달 평균, 이동 = 카메라 중심.
  - `centres`: 카메라 중심 Umeyama(`recon.eval.metrics.pose.align`). 인접 키프레임 몇 장은 기저선이 짧아 **축척이 창마다 표류**한다(합성 장면 20초: ATE, 분포 폭 기준 3.9 % vs 배치 0.55 %). `centres+depth`로 0.68 %(배치의 약 1.2배)로 줄었다 — 합성 장면에서만 잰 값.
  - `points`(L-003, `--align points`): 겹치는 프레임의 **같은 화소** 3D 점끼리 맞춘 강건 Sim3. 래퍼가 프레임마다 고정 화소 격자(최대 1,200점)의 점을 따로 내서 대응 찾기가 필요 없다. 거리의 제곱 역수로 가중하고, 프레임마다 신뢰도 하위 20 %와 상대 잔차가 중앙값의 3배를 넘는 쌍을 뺀다. 쌍이 100개 미만이면 `centres+depth`로 물러난다. 합성에서 창마다 깊이가 **기울면** 이 방식이 훨씬 나쁘고(아래 표), 배율만 다르면 비슷하다. 그래서 기본값은 `centres+depth`로 두고 실제 모델에서 비교한다.
  - `pose`(L-004): 회전과 이동은 기본 방식과 같고, 축척만 깊이 비와 카메라 중심 축척의 기하평균. 합성에서 나빠서 비교용으로만 둔다.
  - `auto`(L-004): 겹침마다 두 축척의 표준오차를 재서 작은 쪽 하나를 쓴다(`scale_cues`). 깊이 비의 오차 = 프레임별 로그 비의 표준편차 ÷ √n, 중심 축척의 오차 = 중심 잔차 ÷ 기저선. 고른 쪽은 `alignment.scale_cues.picked`에 남는다. 기본값은 아직 `centres+depth`다(아래).
  - 좌표 변환은 `contracts.conventions`만 쓴다(정준 자세 `patchwork-gl-c2w-v1`).

  합성 30초, 창마다 다른 세계 + 창별 깊이 왜곡(`PW_SYN_WARP=배율 표준편차,기울기 표준편차`), 첫 창 3, 씨앗 4개 평균, ATE(궤적 길이 %):

  | 왜곡 | 창/보폭 | 중심만 | 중심+깊이 비 | 같은 화소 점 | 오라클 | 배치 |
  |---|---|---|---|---|---|---|
  | 없음 | 8/4 | 4.34 | 0.18 | 0.19 | 0.12 | 0.14 |
  | 배율 2 % | 8/4 | 4.34 | 0.22 | 0.22 | 0.12 | 0.14 |
  | 기울기 4 % | 8/4 | 4.34 | 0.22 | **0.76** | 0.12 | 0.14 |
  | 배율 3 % + 기울기 5 % | 8/4 | 4.34 | 0.30 | **0.99** | 0.12 | 0.14 |
  | 배율 5 % + 기울기 10 % | 8/4 | 4.34 | 0.47 | **2.02** | 0.12 | 0.14 |

  이 왜곡은 깊이에만 넣고 자세는 그대로 둔다. 그래서 자세를 쓰는 방식에 유리한 시험이다. 실제 모델이 어느 쪽인지는 GPU의 정렬 비교가 답한다.

  **실제 모델 기록의 재연(L-004)**: L-003 GPU 실행(FF-MA, **420 px**, 창 10 / 보폭 5, 첫 창 3)이 남긴 창별 자세를 CPU에서 방식만 바꿔 다시 이어 붙였다. ATE(길이 %) / ARE(°):

  | 방식 | 광장 | 실내 | 버스 정류장 |
  |---|---|---|---|
  | `centres` | 1.183 / 8.0 | 0.906 / 7.9 | 0.670 / 31.0 |
  | `centres+depth`(기본) | 0.747 / 5.5 | 0.779 / 1.3 | 0.642 / 1.4 |
  | `points`(GPU 실측) | 0.52 | 0.82 | 0.74 |
  | `pose` | 0.639 / 5.5 | 0.794 / 1.3 | 0.646 / 1.4 |
  | `auto` | 0.649 / 5.5 | 0.779 / 1.3 | 0.642 / 1.4 |
  | 기본 + 겹침 자세의 누적 평균에 맞춤 | 0.746 / 5.5 | 0.779 / 1.3 | 0.642 / 1.4 |
  | 기본 + 모든 창을 함께 풂(실시간 아님) | 0.755 / 5.6 | 0.787 / 1.3 | 0.645 / 1.4 |
  | 배치(GPU 실측) | 0.63 | 0.75 | 0.52 |

  세 장면 모두에서 나빠지지 않고 하나라도 뚜렷이 좋아진 것은 `auto`뿐이다. 다만 좋아진 것은 광장 하나고, 나머지 둘에서는 매번 깊이 비를 골라 기본과 같다. 회전 오차를 줄인 방식은 없다. 420 px 기록이라 518 px에서도 그런지는 GPU에서 봐야 하므로 기본값을 바꾸지 않았다. 다시 돌리기: `python3 -m live.replay_align <window_poses.json ...>`.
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
| 정도 | 모델 입력 긴 변 504→518 px(14의 배수, `--input-long-side`, 0 = 래퍼 기본값) | 적용(FF-MA와 SYN-PTS; 다른 래퍼는 자기 크기를 쓴다. 실제 크기는 `windows[].model_input.model_hw`). 프리셋은 모두 0 |
| 정도 | 표현(점→가우시안), 정제 스텝 0→2000 | **자리표시**(`placeholders`, `applied: false`) — L3 |

**입력 해상도를 504 px 아래로 낮추지 않는다(정확도 손실 실측).** 광장, 창 10 / 보폭 5, L-003 GPU:

| 입력 긴 변 | ATE 라이브 / 배치 (길이 %) | ARE | 지연 | 부하율 |
|---|---|---|---|---|
| 518 px | 0.37 / 0.17 | 0.9° | 1.99 s | 0.79 |
| 420 px | 0.75 / 0.63 | 5.5° | 1.42 s | 0.57 |
| 336 px | 1.06 / 1.16 | 10° | 1.01 s | 0.40 |

`--input-long-side 420`은 여전히 되지만 직접 적어야 한다.

**518 px 실측(L-004 GPU, L40S, 장면 3개)**: `preview` 지연 1.95~1.99 s, 부하율 0.79 / 0.79 / 0.39(광장 / 실내 / 버스), 라이브÷배치 ATE 2.13 / 1.06 / 1.00. `balanced` 지연 2.5~3.0 s, 부하율 0.43 / 0.41 / 0.24, 1.47 / 0.92 / 0.89. `precise`(광장만) 3.77 s, 1.49, GPU 14.8 GiB. 아래 표의 추정값은 L-004 이전에 적은 것이다.

프리셋(L-004, `preview`는 L-008 2회차에서 바뀜). 입력은 모두 래퍼 기본값(FF-MA 518 px), 가속은 모두 `fast`:

| 프리셋 | 감도 / 정도 | 창 / 보폭 | 키프레임 간격 | 지연 | 점이 붙기까지 최대 | 부하율 | 라이브 / 배치 ATE | 근거 |
|---|---|---|---|---|---|---|---|---|
| **`preview` (기본)** | 0.5 / 0.5 | **10 / 2** + `fast` | 약 0.5 s | 0.6 s | 약 1.6 s | 0.56 | 장면 평균 1.44배(0.30 %) | L-008 GPU 실측, 장면 3개, 키프레임을 0.5 s로 고정(사용자 결정 2026-12-23) |
| 이전 `preview` | 0.5 / 0.5 | 10 / 5, 가속 없음 | 약 0.5 s | 2.0 s | 약 4.5 s | 0.78 | 장면 평균 1.38배(0.29 %) | 같은 측정. `--window 10 --stride 5 --accel off` |
| `balanced` | 0.3 / 0.5 | 15 / 7 | 약 1 s | 약 3 s | 약 10 s | 약 0.45 | 0.20 / 0.20 % | 가속 없이 504 px, 정도 0.9에서 잰 값. 518 px, 정도 0.5는 추정. `fast`를 켠 값은 재지 않음(더 짧아질 것) |
| `precise` | 0.3 / 0.9 | 20 / 9 | 약 1 s | 약 4~4.5 s | 약 13 s | 약 0.5 | 모름 | 전부 추정. GPU 메모리도 추정으로 12~15 GiB(창 10에서 실측 11.1 GiB) |

- **`preview`를 바꾼 근거**(L-008 GPU, L40S, 장면 평균): 서버 구간이 가장 새 프레임 2.00 → 0.60 s, 모든 키프레임 2.99 → 0.73 s. ATE는 이전 기본의 1.07배(장면별 1.02 / 1.01 / 1.19), 지도 2 % 이내는 83.9 → 82.3 %.
- **가속 `fast`가 기본**(`controls.DEFAULT_ACCEL`, 프리셋과 `custom` 모두): 위 측정에서 10 / 5의 결과가 가속 없는 것과 같았다(세 장면 digest 동일). `--accel off`가 끄기다. FF-MA 래퍼에만 듣고 다른 방법에서는 아무 일도 하지 않는다. 하네스(`recon.eval`)의 다른 단계와 스트림 뒤의 배치 비교는 언제나 가속 없이 돈다. `live.lat_grid`의 설정은 이름에 적힌 가속만 쓴다(`10:5` = 없음).
- **지연**은 창의 가장 새로운 프레임이 지도에 들어가는 시간이다. 갱신 직후에 찍힌 프레임은 다음 갱신까지 기다리므로, **점이 붙기까지 최대 = 보폭 × 키프레임 간격 + 지연**이다(계산값). 몇 초 안에 점이 붙어야 하는 화면에는 `preview`가 맞는다.
- **`balanced`의 감도가 0.3인 이유**: "손실 없음, 부하율 0.45"는 감도 0.3에서 잰 값이다. 3.12 s ÷ 0.45 ≈ 7 s = 보폭 7 × 약 1 s이므로 그때 키프레임은 약 1초 간격이었다. 감도 0.5(0.5초 간격)로 15 / 7을 돌리면 예산이 3.5 s라 부하율이 약 0.85~0.9가 된다(추정). GPU 실행 `dense15`가 이 경우를 잰다.
- 손실이 사라진 것이 큰 창 덕분인지 넓은 키프레임 간격 덕분인지는 아직 가르지 못했다.
- `--degree`, `--window`, `--stride`를 직접 주면 프리셋의 창 / 보폭 대신 정도의 규칙(창 4→16, 보폭 N/2)을 쓴다. 그래서 `--window 10`만 주면 보폭이 5가 된다.
- L-004에서 프리셋 값이 바뀌었으므로 **프리셋으로 돌린 결과의 digest도 L-003과 다르다**. 설정을 직접 적으면 그대로다(`--preset custom --window 8 --stride 4 --input-long-side 0`, 합성 30초: `72a1afd6996b…`).

모든 결과 JSON의 `settings`에 전체 설정이 남는다.
감도↑ → 통과 점 수↑ 단조성은 시험으로 확인(합성 장면, 감도 0.1/0.5/0.9). 본격 민감도 실험은 L2.

### 스트림 도중의 구간별 T2 (L-005, `--t2-segments`)

- **구간**: 지도 갱신 때 아직 구간에 들지 않은 키프레임이 20장 이상이거나 12초 이상에 걸치면 닫힌다(`--seg-keyframes`, `--seg-max-s`). 나머지는 스트림 끝에서 닫힌다. 다음 구간은 앞 구간의 마지막 2장(`--seg-overlap`)을 함께 쓴다. 가장자리 시점의 양쪽에 형상이 있게 하고, 같은 프레임에서 두 정제본을 비교하기 위해서다.
- **처리기 한 줄**: 창 호출(T1)이 항상 먼저다. 정제는 25스텝(`--t2-chunk`) 조각으로 빈 시간에만 돈다. 시작한 조각은 끝까지 가므로 T1은 최대 한 조각을 기다린다. 0이면 나누지 않는다.
- **나누는 이유**(모의, `pw-out/L-005/sched_sim.py`: L-004에서 잰 창 시간 + 300스텝 4.4 s 가정, 광장): T1 지연 증가가 최대 0.37 s. 나누지 않으면 최대 3.4 s. 대신 정제본은 늦어진다(첫 구간 4.4 → 8.4 s).
- **구간 길이의 근거와 한계**: 조각의 합이 창 사이 빈 시간에 들어가려면 구간 길이 ≥ 정제 시간 ÷ (1 − 부하율)이어야 한다. 부하율 0.79, 0.5초 간격, 4.4 s면 **약 42장**, 버스(0.39, 1초)면 약 7장이다. 20장은 30초 시험에서 도중 전환을 보이려고 고른 값이라 광장 같은 **긴** 스트림에서는 정제가 계속 밀린다. 실제 구간 정제 시간을 잰 뒤 다시 정한다. 실행마다 `t2_segments.load.keep_up.keyframes_needed_per_segment`에 필요한 길이가 나온다.
- **다른 프로세스**: 정제가 메모리 부족으로 죽어도 라이브 지도는 산다. CUDA 문맥이 하나 더 든다.
- **결정성**: 구간 내용은 닫힐 때의 점·자세 복사본이라 끼어드는 시점과 무관하고, `wait` 정책의 라이브 지도는 T2를 켜도 같다(시험). 언제 준비되는지는 잰 시간에 달려 있다(스텁은 모형 시간이라 재현됨). `drop` 정책에서는 정제가 버리는 키프레임을 바꿀 수 있다. GPU의 정제 결과 자체는 비트 단위로 같다고 보장하지 않는다.
- **일관성**: 구간은 따로 최적화한다. 겹친 프레임을 같은 자세에서 두 정제본으로 그려 PSNR을 잰다(`t2_segments.json`의 `seams`).
- **채점**: 보류 프레임, L-004와 같은 `ref_sim3`(전체 입력 프레임으로 맞춘 Sim3 하나), 구간 단위와 전체, 오프라인 경로 비교. `heldout_own_sim3`는 구간의 프레임만으로 맞춘 값이다.
- **페이지**: 고정 시점의 그림이 시간에 따라 점(T1) → 정제본(T2)으로 바뀐다. 1.2 MB 이하.
- `--export-gaussians`: 구간별 `.ply`와 `.spz`를 `<out>/_stage_gaussians/`에 쓴다(y축 위, 축척은 라이브 지도 단위이며 미터가 아님). `_stage_`로 시작하는 폴더는 업로더가 올리지 않는다. three.js + Spark에서 여는 것은 아직 확인하지 않았다.
- 결과: `live_run.json`의 `t2_segments`(구간별 `t2_latency_s`, `t1_delay`, `load`, `lane`), 전체 채점은 `t2_segments.json`.

### 닻: 창에 옛 키프레임 섞기 (L-005, `--anchors A`, 기본 0)

창 N장 가운데 A장을 이미 지도에 있는 옛 키프레임으로 바꾼다. 창 길이가 같아 추론 시간은 그대로다. 최근 키프레임이 보는 곳을 함께 보는(점의 30 % 이상이 서로의 화면에 들어가는) 것 가운데 가장 오래된 것부터 고른다. 없으면 보통 창을 쓴다. 이득은 모의에서 가정에 따라 갈렸다: 창 오차가 창의 폭과 무관하면 광장 0.259 → 0.195 %(1장), 폭에 비례하면 0.238 → 0.262 %. 실제 모델이 어느 쪽인지는 GPU가 답한다.

### 실패한 창 (L-005)

겹침 ≤ 보폭(10 / 5 포함)에서 창 하나가 실패하면 다음 창이 지도와 겹치지 않아 실행 전체가 죽었다. 이제 지도에 있는 마지막 N−S장과 최신 S장으로 창을 다시 만들고, 사이에 낀 키프레임은 버린다(`windows[].recovery`). 배치는 라이브 지도에 든 키프레임만 쓴다(`offline_comparison.frames`).

### 서버 구간 분해와 단축 (L-008)

**서버 구간이 무엇의 합인가.** 폰 시험 로그의 `server`는 네트워크 경로의 `server_wait + server_process + server_send_wait`다(가장 새 프레임). 재생의 `latency_s`보다 넓다: 지도 갱신 뒤의 기록(커버리지 계산, 페이지용 스냅숏)과 메시지 만들기가 더 들어 있다. 이제 두 경로 모두 같은 항목으로 낸다(`server_breakdown`, 정의는 `breakdown.py`).

| 항목 | 내용 |
|---|---|
| `fill_wait` | 창이 찰 때까지 기다림. 가장 새 프레임은 0, 모든 키프레임 기준에만 들어간다 |
| `queue_wait` | 창은 찼는데 앞 계산이 끝나기를 기다림(네트워크 경로에서는 순서 맞추기와 키프레임 선택 포함) |
| `preprocess` | 입력 폴더, JPEG 디코드, 크기 조정 |
| `infer` | 모델 호출. `infer_split` = 신경망(`forward`) / 옮겨 계산한 가장자리 마스크(`mask`) / 나머지(`rest`) |
| `postprocess` | 모델 출력 → 점, 프로세스 사이 전달 |
| `map` | Sim3 정렬, 일치 필터, 지도 갱신 |
| `other` | 갱신 뒤 기록, 모델 재시작 |
| `publish` | 보낼 점 복사 + 차이 계산 + 묶기(점 수·바이트는 `message`) |
| `send_wait` | 네트워크 경로만: 폰이 앞의 메시지를 그리기를 기다림 |

더하면 서버 구간과 정확히 같다(중앙값끼리는 아니다). 스트림 끝의 자투리 호출은 뺀다. 가상 처리기는 전처럼 `latency_s`만큼만 바쁘다고 친다. 실제 서버에서는 `other`와 메시지용 점 복사도 같은 스레드를 쓴다.

**추론 단계에는 CPU 계산이 들어 있다.** MapAnything의 `infer()`는 신경망 뒤에 프레임마다 가장자리 마스크를 numpy로 하나씩 계산한다. 이 작업 공간 CPU에서 294×518 10장에 약 1.0~1.2 s였다. GPU 기계(L40S)에서도 컸다: 10장 추론 1.47 s 가운데 신경망은 0.30 s. `fast`로 0.25 s가 된다. autocast는 원래 켜져 있다(bf16).

옵션(`--accel`만 기본 `fast`, 나머지는 기본 꺼짐. `--window 10 --stride 5 --accel off`면 L-007까지의 기본과 digest가 같다):

| 옵션 | 하는 일 |
|---|---|
| `--window N --stride S` | 창과 보폭(원래 있음). 부하율이 1을 넘으면 `wait`는 줄이 길어진다 |
| `--late-policy drop` | 원래 있던 "늦으면 최신으로 건너뛰기"(L-002). 실제 카메라에서는 이제 앞 계산이 끝나는 즉시 가장 새 키프레임으로 시작한다(전에는 다음 프레임이 올 때까지 기다렸다) |
| `--accel fast` | 래퍼 가속(`recon/eval/methods/accel.py`): `prep`(겹치는 프레임의 디코드 재사용) + `mask_gpu`(가장자리 마스크를 GPU에서) + `direct`(헤드의 메모리 절약 경로 끄기). `safe` = `prep` + `mask_threads`(원래 함수를 여러 스레드로, 숫자가 같다). 그 밖에 `fp16`, `channels_last`, `compile` |
| `--preview K` | 미리보기: 지도의 최신 키프레임 `--preview-anchors`장(기본 2)과 새 키프레임으로 K장짜리 작은 호출을 먼저 돌려 **잠정** 점을 낸다. 다음 창이 끝나면 확정된 점으로 바뀐다 |
| `--send-format compact` | 새 점 14 → 9바이트, 바뀐 점 14 → 13바이트. 합성 30초 재생의 전체 메시지는 10 / 5에서 23 %, 10 / 2에서 19 % 줄었다. `--send-max-points`는 메시지 하나의 점 상한(나머지는 다음 메시지) |
| `--kf-interval 0.5` | 화면 변화와 상관없이 0.5초마다 키프레임(폰 시험과 같은 속도) |

- **가속이 실패하면 기본 경로로 돌아간다**: 스위치 하나가 오류(메모리 부족 포함)를 내면 같은 창을 그 스위치 없이 바로 다시 계산하고, 그 실행 동안 꺼 둔다. 추론 안의 오류는 어느 스위치 탓인지 알 수 없어 `compile` → `channels_last` → `fp16` → `direct` → 마스크 순서로 하나씩 끈다. 기본 경로도 실패하면 스위치 탓으로 적지 않는다. GPU가 없으면 `prep`과 `mask_threads`만 쓴다. worker 프로세스가 통째로 죽으면 다시 띄우고 가속 없이 이어 간다. 기록: `live_run.json`의 `accel`(`asked`, `on`, `dropped`), worker 로그의 `[accel] … is OFF`, 서버 로그의 `ACCEL=`와 `SESSION … accel=`.
- **부하율과 건너뛴 창**: `late.n_windows_skipped` = `drop`이 버린 키프레임 때문에 하지 않은 창 계산 수. 가속이 모두 꺼지면 10 / 2의 부하율은 약 1.9가 된다(가속 없는 10 / 5의 0.78에서 계산). 창당 1.75 s로 모의하면(합성 30초) `wait`는 서버 구간 중앙값이 10 s로 늘고 `drop`은 1.8 s에 머물렀다. L-008 2회차에서는 서버 단계만 `drop`이 기본이었으나 L-009에서 `wait`로 되돌렸다(아래).
- **미리보기는 확정 결과를 바꾸지 않는다**: 잠정 점은 지도와 따로 두며, `wait`에서는 미리보기를 켜도 digest가 같다(시험).
- **우선순위**: 창 > 미리보기 > T2. 창이 기다리면 미리보기를 시작하지 않는다. 시작한 것은 끝까지 가므로, 다음 창이 찰 시각보다 0.1 s 넘게 늦게 끝날 것 같으면 시작하지 않는다.
- 그래서 부하율이 높으면 미리보기가 낄 틈이 없다. 창 10/5, 창당 1.98 s로 모의하면(합성, 30초) 미리보기는 3번뿐이고 가장 새 프레임의 첫 점은 1.99 s 그대로다. 추론을 먼저 줄여야 효과가 난다. 창당 1.0 s로 가정하면 36번, 첫 점 0.40 s다(모형 시간, 시간이 장수에 비례한다고 가정).
- 갱신 메시지는 원래 바뀐 점만 보낸다(증분).
- 커버리지 계산을 같은 값이 나오는 빠른 식으로 바꿨다(20만 점에서 0.26 → 0.02 s, 이 CPU).

### 라이브 서버에 붙은 것들 (L-009)

- **전송 정지와 서버 밀림의 구분**(`source.LinkDelay`, `drop`에서만 뜻이 있다): 서버에 도착한 시각으로 잰 전송 지연이 최근 60장의 최솟값보다 0.5초 넘게 크면 "전송이 막혔다 몰려온 프레임"이다. 서버 부하율이 1 미만이면 쌓인 키프레임을 버리지 않고 차례로 계산한다. 1 이상이면 제때 온 것만 버린다. `--late-frame-s`보다 늦은 프레임은 여전히 버린다(`wait`는 버리지 않는다).
- **첫 창 전의 미리보기**(`--preview-first 2`): 키프레임 2장이 모이면 그 2장만으로 잠정 점을 낸다. 지도 좌표가 아니라 그 호출 자신의 좌표라 첫 창이 오면 지운다. digest는 같다. 서버는 기본 2, 재생은 기본 0.
- **`--start-fast`**(기본 꺼짐): 첫 지도 전에는 화면이 거의 안 바뀌어도 최소 간격마다 키프레임을 뽑는다. 키프레임이 달라지므로 지도도 달라진다. 정확도 영향은 재지 않았다.
- **서버의 T2**(`schedule.BudgetScheduler`): 다음 키프레임이 올 시각을 예측해 그 앞에 들어가는 만큼만(5~25스텝) 정제한다. 처리기 여유가 20 % 미만이거나 150스텝도 못 넣을 것 같으면 시작하지 않고 스트림 끝으로 미룬다. 앞 구간이 남아 있으면 다음 구간을 40장까지 늘린다. 스트림 뒤에는 최대 30초 동안 남은 것을 처리하고, 못 한 것은 `left_out`으로 센다. 촬영 중 한 조각이 1초(`piece_s`) 안에 답하지 않으면 worker를 끊고 그 세션의 정제를 끈다(`summary.switched_off`). 그래서 멈춘 worker가 T1을 미는 시간은 세션에 한 번, 최대 1초다. T1이 정제를 기다린 시간은 실제 시계로 `t2_segments.t1_delay_ms`에 남는다. 재생(`--t2-segments`)의 스케줄은 그대로다.
- **같은 값, 짧은 시간**: `agreement`는 이미 3장이 뒷받침한 점을 더 묻지 않는다(점수가 완전히 같다). 래퍼의 `frame_points` 경로는 남길 화소만 모은다(점·색·프레임이 같고 `radius`는 float32 마지막 자리까지).

## 4. 실행

```bash
cd <저장소 루트>
pip install -r recon/eval/requirements-cpu.txt
python3 -c "from recon.eval import synth_scene; print(synth_scene.build('/tmp/pw_syn', duration_s=30))"   # 합성 세션 + truth
python3 -m live.run --session /tmp/pw_syn/export/zz-misc/20261207_iph13mini_001 --method SYN-PTS \
    --truth /tmp/pw_syn/truth/20261207_iph13mini_001.npz --window 8 --stride 4 --preset preview --out /tmp/pw_live
# 선택: --drop 0.1 --spike-prob 0.1 --spike-s 2 --seed 0 --realtime --runner resident|inproc --align centres --overflow evict_low_conf --max-points 50000
#       --t2-segments --t2-backend stub --t1-model-s 1.98 --export-gaussians --anchors 1
#       --align points --input-long-side 420 --diag --no-page --syn-warp 0.03,0.05
#       --accel fast --preview 4 --kf-interval 0.5 --send-format compact
#       --warm-start 3 --late-policy drop --late-frame-s 1 --syn-world per_call --no-prewarm --call-timeout 600 --load-timeout 1800
python3 -m pytest -q live
```

산출: `<out>/live_run.json`, `<out>/timeline.html`(1 MB 이하), `<out>/map_final.npz`(점·색·신뢰도·관측 수), `--diag`면 `<out>/window_poses.json`(창별 원래 자세 + 적용한 Sim3 + 기준 자세: GPU 없이 자세 분석을 다시 할 수 있다).

### 결과 JSON `live-run/0.2-draft` 주요 키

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
| `diagnosis` (L-003, `--diag`) | `loss_split`(연쇄 정렬 = 라이브 − 오라클, 작은 창 = 오라클 − 배치), `align_replay`(정렬 방식별), `windows[]`(창별 오차·축척 비·회전 변화·잔차), `harness_equivalent` |
| `server_breakdown`, `previews`, `preview_quality` (L-008) | 서버 구간 분해(`newest_frame`·`all_keyframes`·`previews`별 항목의 중앙값·p90·평균, `infer_split`, `first_points`, `message`), 미리보기 호출 기록, 잠정 자세와 확정 자세의 차이. 창마다 `fill_wait_s`, `book_s`, `publish`, 끝의 자투리는 `flush` |
| `late` (L-002) | 늦은 프레임 정책과 버린 프레임·키프레임 수 |
| `determinism.digest` | 키프레임·전역 자세·지도 해시(같은 세션·설정·씨앗 → 같은 값; 시간은 제외) |

**궤적 오차 정의(L-003에서 바뀜)**: `ate_pct` = Sim3 정렬 뒤 위치 오차 RMSE ÷ **기준 궤적 길이** × 100. 하네스와 같은 함수, 같은 정의다. L-002까지의 `ate_pct`는 **분포 폭**(중심에서의 RMS 거리)으로 나눈 값이고 지금은 `ate_spread_pct`로 남긴다. 환산: 새 값 = 예전 값 ÷ `path_over_spread`. 광장 구간은 약 5.5(그래서 L-002의 배치 0.96 % ≈ 0.175 %, 라이브 2.05 % ≈ 0.37 %), 합성 30초 장면은 3.74. 키프레임 수가 다른 실행끼리는 분모가 같은 `ate_pct_session_path`(세션 전체 프레임의 길이)로 비교한다.

**하네스 값과 비교할 때**: 함수는 같지만 분모가 되는 프레임 집합이 다르다. live의 `ate_pct`는 키프레임 경로, 하네스는 입력 53장의 경로로 나눈다(합성 장면의 길이 ÷ 폭 3.74 대 3.55). 하네스 값과 직접 견줄 때는 `diagnosis.harness_equivalent`를 쓴다(L-003 GPU: 0.168 % 대 하네스 0.17 %).

**손실의 출처**: 합성에서는 연쇄 손실이 축척인지 회전인지 정할 수 없다. 창 8 / 보폭 4에서 회전을 기준값으로 바꾸면 씨앗 0은 손실의 약 90 %가 사라지지만 다른 씨앗은 20~35 %뿐이고, 10 / 7에서는 거의 줄지 않는다. 실제 모델 값은 장면별 `ref_scale`·`ref_rotation`을 따로 읽는다.

**오라클 읽는 법**: 창마다 기준 자세에 Sim3를 따로 맞추므로 배치보다 작게 나올 수 있다. 공정한 비교 상대는 배치 자세를 같은 구간으로 잘라 똑같이 맞춘 `batch_piecewise`다.

**입력 따라감 판정(`keep_up_state`)**: 부하율 < 0.9이고 갱신 예산(보폭 × 키프레임 간격)보다 오래 줄 선 호출이 없으면 `yes`(예), 0.9~1.0이거나 줄이 길었으면 `marginal`(한계), 1.0 초과면 `behind`(아니오). 스트림 끝의 자투리 호출은 앞 호출 뒤에 줄 서는 것이 당연하므로 판정에서 뺀다. 예전 `keeps_up`(마지막 갱신이 스트림 끝에서 max(2 s, 10 %) 안)은 그 자투리 호출 때문에 같은 부하율에서도 갈렸다. 값은 남기지만 판정에 쓰지 않는다. 폰 세션의 시각은 0.5초 격자라서, DL3DV(실제 간격 0.533초)에서는 실제 부하율이 표시값보다 약 6 % 낮다.

**지도 일치 읽는 법**: 중앙값의 바닥은 복셀 크기의 절반 안팎이고 표면을 따라 미끄러진 어긋남은 거의 보이지 않는다. 2 % 안 비율의 1~2 %p 차이는 차이로 읽지 않는다. 일부만 어긋난 지도는 `*_p90_pct`·`*_p99_pct`에서 드러난다. 어긋난 부분이 10 % 안팎이면 p90도 놓치므로 p99를 함께 본다(반례: 10 %만 5 % 어긋나면 p90 1.16→1.33, p99 1.51→4.06).

**시간 해석**: 가상 시계 = 재생 일정 + 이 컴퓨터에서 잰 계산 시간, 처리기 1개(직렬) 가정. 지연 = 창의 마지막 키프레임 도착 → 지도 갱신 완료.
`worker` runner는 호출마다 새 프로세스라 SYN-PTS에서도 호출당 약 0.4 s가 프로세스 시작·import에 든다(`overhead`). `resident`는 이 비용이 없다(합성 12초 장면 지연 중앙 0.73 → 0.26 s, 이 CPU).

## 5. GPU에서 실제 모델로 돌리기 (`STAGE=live`)

Hugging Face Jobs(L40S)에서 한 작업으로 돈다. 제출 인자는 `pw-out/L-005/GPU_제출안내.md`.

```
env → unpack → base → 첫 장면 fetch·convert·guard(zz-misc 공개 데이터만) → bootstrap(ff 환경만) → live_weights(soft)
 → live_probe(실패하면 실행을 모두 건너뛰고 로그·probe.json 업로드)
 → 첫 장면 LIVE_RUNS → 다음 장면마다 fetch·convert·guard + LIVE_RUNS_MORE → live_grid(첫 장면) → live_summary → 업로드
```

- 실행·장면·격자는 서로 독립이다(하나가 실패해도 계속). **실행 하나가 끝날 때마다 업로드**한다(`running:after_<단계>`).
- 시간 제한: 실행 480 s, T2 정제 600 s, 격자 900 s, 업로드 180 s, `DEADLINE_MIN` 기본 40(그 뒤로는 새 단계를 시작하지 않음). 플랫폼 `timeout`은 `DEADLINE_MIN` + 25분 이상으로 둔다.
- 실패·시간 초과 때도 정리가 돈다: 그 실행이 띄운 상주 worker만 `_work/resident_worker.pid`로 찾아 끝내고 임시 폴더를 지운다(`pkill`을 쓰지 않는다).

| 실행 이름 | 설정 |
|---|---|
| `main`(주 실행) | preview(기본) + 첫 창 3장(`LIVE_WARM`) + `--diag` + 타임라인 |
| `seg` | preview + 구간별 T2 300스텝 + 구간 전환이 보이는 타임라인 |
| `seg10` / `seg600` / `seg10x600` | seg에서 구간 10장 / 600스텝 / 둘 다 |
| `balseg` | balanced + 구간별 T2 |
| `anchor` | main + 닻 `LIVE_ANCHORS`장(기본 1) |
| `balanced` | balanced + `--diag` |
| `preview` | main과 같고 페이지 없음 |
| `prevauto` / `prevpose` | preview와 같고 `--align auto` / `--align pose` |
| `t2` | preview에서 하네스의 보류 프레임을 스트림에서 뺀 실행 + 이어서 `refine_<장면>` 단계(`live.refine`, soft) |
| `dense15` | balanced에서 감도 0.5(키프레임 두 배) |
| `precise` | precise + 첫 창 3장 |
| `alignpts` / `nowarm` / `drop30` / `native` | main에 `--align points` / 첫 창 = 창 길이 / 프레임 탈락 30 % / 입력 0(지금은 main과 같음). 기본 목록에는 없음 |

- 모든 실행은 `python -m live.run --runner resident --device cuda`를 ff 환경 파이썬(`$PW_HOME/venvs/ff/bin/python` = `PATCHWORK_PY_FF`)으로 실행하고, 상주 worker도 같은 파이썬으로 뜬다(`run_all.python_for_env("ff")`). `PYTHONPATH`=저장소, `HF_HOME`=`$PW_HOME/hf`.
- 상주 worker는 래퍼에 `PW_WRAPPER_OUTPUT=frame_points`를 준다: MapAnything 래퍼의 `run()`(같은 전처리·`infer` 인자·`pred['mask']`)은 그대로이고, 후처리에서 점→가우시안 규칙과 진단만 건너뛴다. 프레임별 점 배열은 기존 `frame_points.npz`와 같다(시험으로 비트 단위 확인).
- 실행마다 상주 worker가 새로 떠서 모델을 다시 적재한다(실행 사이 공유 없음). 적재·워밍업은 스트림 전이라 가상 시계 지연에 넣지 않고 따로 기록한다.
- 결과: `reports/live/<장면 앞 8자리>/<실행>/live_run.json`, `_work/resident_worker.log`, `main`과 `seg`는 `timeline.html`, T2 실행은 `t2_segments.json`, `--diag` 실행은 `window_poses.json`, `t2`는 `t2.json`·`t2_compare.png`; `reports/live/grid/grid.json`, `reports/live/probe.json`, `live_compare.html`, `live_summary.csv`; `logs/live_summary.md`(업로더가 .md는 logs 아래만 올림), 단계별 `logs/live_*.log`. `map_final.npz`는 올리지 않는다.
- **지연 비교(L-008)**: `LIVE_LAT_GRID=10:5,10:5+fast,8:4+fast+pv4,...`를 주면 장면마다 `live_lat_<장면>` 단계가 생긴다(모델 적재 1회, 설정 하나가 끝날 때마다 `lat_grid.json` 갱신, 장면이 끝나면 업로드). 첫 설정이 기준이다. `LIVE_LAT_FIRST`는 첫 장면에만 더할 설정, `LIVE_LAT_CURVE`는 입력 장수별 추론 시간(첫 장면), `LIVE_LAT_KF_S`는 키프레임 간격(기본 0.5초). 요약은 `lat_compare.json/.html`과 `logs/lat_compare.md`. 배치 비교는 가속을 끈 모델로 한 번만 계산한다. 문법은 `live/lat_grid.py`.
- `LIVE_ACCEL`, `LIVE_PREVIEW`, `LIVE_PREVIEW_ANCHORS`, `LIVE_PREVIEW_EVERY`, `LIVE_LATE_POLICY`, `LIVE_KF_S`, `LIVE_SEND_FORMAT`, `LIVE_SEND_MAX_POINTS`는 모든 `live.run` 실행과 `STAGE=serve`의 서버에 그대로 전해진다(비우면 프리셋 값). `LIVE_WINDOW`·`LIVE_STRIDE`도 서버에 전해진다. 이전 기본은 `LIVE_WINDOW=10 LIVE_STRIDE=5 LIVE_ACCEL=off`. 값이 잘못됐으면 첫 단계 전에 멈춘다(`python3 -m live.options`, 종료 코드 2). `STAGE=live`의 모든 실행도 새 기본(10 / 2 + `fast`)을 따르므로 L-007까지의 결과와 바로 비교하지 않는다.
- CPU 사전 검증: `live/tests/test_gpu_stage.py`가 GPU 전용 단계(env·base·bootstrap)와 내려받기만 스텁으로 바꾸고, 합성 DL3DV 장면의 실제 변환·guard·probe·장면 2개·격자(SYN-PTS, resident, cpu)·요약·업로드 스테이징까지 끝까지 돌린다. `DRY_LIVE=1 STAGE=dry`는 단계 목록만 찍는다.
- 실데이터 지표의 한계: DL3DV에는 기하 정답(라이다 등)이 없다. 궤적은 DL3DV 제공 자세 대비, 지도는 같은 키프레임을 한 번에 처리한 배치 지도와의 일치도일 뿐 정확도가 아니다.

직접 돌릴 때(P0 서버 준비가 된 GPU 기계):

```bash
cd ~/patchwork
PATCHWORK_PY_FF=/path/to/venvs/ff/bin/python HF_HOME=/path/to/hf \
  /path/to/venvs/ff/bin/python -m live.run --session <export 세션> --method FF-MA --device cuda --runner resident \
  --preset balanced --warm-start 3 --out /data/live/main
```

### T2: 스트림이 끝난 뒤의 짧은 정제 (`live/refine.py`, L-004)

```bash
python -m live.run --session <세션> --method FF-MA --device cuda --runner resident --preset preview --warm-start 3 --t2 --out <폴더>
python -m live.refine --run <폴더> --steps 300,1000 --device cuda     # ff 환경(gsplat은 bootstrap.sh가 이미 설치한다)
```

- 시작점 = 라이브 지도에 들어간 프레임별 점(복셀 병합 전)과 라이브 자세. 최적화는 하네스의 X-REF `lowop`(불투명도 0.3에서 시작, 자세도 함께 조정)을 고치지 않고 쓴다. 점의 크기는 화소 하나 × √(점을 건너뛴 간격)이다.
- **가정**: 정제는 추론과 같은 GPU를 쓰므로 스트림과 동시에 돌리지 않는다. 구간(지금은 재생 전체, 약 30초)이 끝난 뒤 한 번 돌린다. 동시 실행은 다음 카드다.
- T2 지연 = 스트림 끝 → 마지막 지도 갱신 → 점 넘겨주기 → 최적화 → 정제본. 프로세스 시작과 CUDA·커널 준비(`prewarm_s`)는 빼고 따로 적는다(정제기도 상주한다고 가정).
- 비교 = 같은 프레임을 한 번에 추론한 배치 결과를 같은 필터·점 예산·스텝으로 정제한 것. 정제 전 점 지도도 같은 화면으로 채점한다.
- 평가 화면 = 하네스의 보류 프레임(8장마다 1장, 스트림에 넣지 않음)을 `ref_sim3`로 배치 + 입력 키프레임 12장. 기록은 `t2.json`(`live-t2/0.1`), 그림은 `t2_compare.png`.
- `--device cpu`면 **스텁**이다: 최적화 없이 처음 점을 그대로 돌려준다. GPU인데 gsplat이 없으면 스텁으로 넘어가지 않고 실패한다.
- 그림과 비교 페이지에는 데이터셋 사진이 들어간다. DL3DV는 재배포 금지이므로 공개하지 않는다.

## 6. 다음 단계

| 단계 | 내용 |
|---|---|
| L0d (L-004) | 프리셋을 실측에 맞춤, 정렬 `pose`·`auto`와 기록 재연, T2 정제 최소 구현 — **GPU 결과 대기** |
| L0c (L-003) | 하네스와 같은 ATE 정의, 손실 분해·정렬 비교, 입력 해상도, 설정 격자, 장면 3개 — GPU 실행 완료 |
| L0b (L-002) | 상주 worker(`--runner resident`), warm start, 늦은 프레임 정책, 실데이터 지표, GPU 단계 `STAGE=live` — 첫 GPU 실행 완료(광장 1장면) |
| L1 | 스트리밍 모델 비교(창 호출 FF-* vs 스트리밍 전용 모델 — 후보는 별도 조사, 라이선스 확인 필요), 실제 GPU에서 지연·손실 측정 |
| L2 | 조절기 실험: 감도·정도 격자 × 세션 → 손실·지연·점 수 곡선, 프리셋 재조정 |
| L3 | 점진 스플랫: 스트림과 나란히 도는 구간별 정제, 자리표시 설정(표현·정제) 활성화 |
| L4 | 라이브 카메라 소스(`StreamSource` 구현: 폰 → 서버 전송, 기기 자세 사용) |
| L5 | 트윈 연결: 라이브 지도를 지도 블록(OSM 정렬, `geo_align`)에 올리기 |

## 7. 범위 밖 (이 카드)

- 사생활(블러): 사용자 결정으로 런칭 때 적용. 지금 `ReplaySource`는 계약 세션(이미 블러된 export)을 읽는다. GPU 단계는 공개 데이터(zz-misc) guard를 그대로 쓴다.
- 합성 방법의 창별 임의 세계(`PW_SYN_WORLD=per_call`)는 창마다 다른 Sim3만 준다. `PW_SYN_WARP`(L-003)는 창별 깊이 배율·기울기만 더한다. 자세가 창 안에서 휘는 것 같은 실제 모델의 오차 모양은 흉내 내지 않는다.
- 루프 닫기·전역 최적화, 점 기반 정렬 정제, 다중 처리 레인.
