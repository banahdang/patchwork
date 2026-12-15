# 하네스 결과 필드 요청 (T-008 rc5 → T-003 / S2)

- 요청자: S7 RESEARCH (평가 프로토콜 `p0_eval.md` rc5, 부록 A). 날짜: 2026-12-15.
- 이 문서는 요청이다. `recon/`과 `tools/` 코드는 고치지 않았다. 반영 여부는 S2(T-003)와 HUB가 정한다.
- 근거: T-011b 분석 리허설 CR-A15(하네스가 쓰지 않는 필드), T-011 통합 리허설(D12, CR-T011-4).
- 우선순위: **필수** = 없으면 분석이 확증 세트를 읽지 못하거나 규칙을 적용할 수 없다. **권고** = 민감도·보고용.

## 1. 결과 JSON (`eval_reports/<region>/<session_id>/<method>_<config>_<dur>s.json`)에 필요한 필드

| 우선순위 | 필드 | 형식 | 출처 | 분석에서 쓰는 곳 |
|---|---|---|---|---|
| 필수 | `place_id` | 문자열 `<region>:<장면>:<번호>` (예 `se-malmo:S1:P2`, 1G는 `se-malmo:S1:G1`) | 세션 `meta.json`(변환기가 메모에서 받음) | 1차 검정의 단위(장소 평균). 지금 합성 데모는 null |
| 필수 | `block` | `pilot`, `pilot4k`, `P1`, `1G`, `1N`, `P2`, `P3`, `G2`, `S12`, `P4`, `P5`, `P6` 중 하나 (p0_eval 3.2 우선순위) | 세션 계획(메모 `block=`) | 확증 세트(P1·P2·P3), 게이트(1G·G2), 파일럿 구분. **없으면 분석은 "P?"로 읽고 확증에 넣지 않는다** |
| 필수 | `gate_block` | `1G`, `G2` 또는 null | 위 `block`에서 | 게이트 세션 식별(8.3) |
| 필수 | `actual_duration_s` | 실수(초). **컨테이너 길이**(영상) 또는 `time.end_utc − time.start_utc`. 마지막 추출 프레임의 PTS가 아님 | 변환기 | 조기 종료 판정(3.4: 조건 T는 L ≥ T − 1.0초). 지금 results.csv에 열이 없다 |
| 필수 | `early_stop` | 불리언: L < 59초 | 변환기 | 보고용 조기 종료 수 |
| 필수 | `measured_durations_s` | 정수 목록, 예 `[15, 30]` (L ≥ T − 1.0초인 조건) | 위 규칙 | 하네스가 짧은 조건의 실행을 건너뛰는지 확인(QA 12장 "조기 종료") |
| 필수 | `short_capture_warning` | 불리언 | 변환기 `W_SHORT_CAPTURE` | CR-T011-4: 처리는 같고 기록만 |
| 필수 | `geometry.judgeable` | `"absolute"` 또는 `"relative_only"` | 하네스 5.5-4b/4c | `relative_only`는 G_g에 쓰지 않는다(5.5-4c). `scale_observable`이 false·null·`scale_fixed`이면 모두 `relative_only`(T-011 D12 수정과 같음) |
| 필수 | `geometry.reason` | 문자열 또는 null: `alignment_failed`, `sfm_ref_failed`, `points` 등 | 하네스 | G_g가 없는 이유를 장면 탓과 모델 탓으로 가름(7.1). `points` = 정렬은 성공했는데 이 방법의 지면 후보 < 2,000점 |
| 필수 | `geometry.aligned` | 불리언 (세션 정렬 성공 여부, 방법과 무관) | 하네스 | 장면 탓의 "정렬 실패" |
| 필수 | `geometry.horizontal_observable`, `geometry.scale_observable` | 불리언 | 하네스 5.5-4b | 외벽 사용 여부, 스케일 관측 가능 여부 |
| 필수 | `sfm_ref.registered_pct`, `sfm_ref.reproj_px` | 실수 | 참조 SfM | 3.4 기준(90%, 1.5 px) 미달 판정 |
| 필수 | `sfm_ref_fps` | 2 또는 4 | 변환기·SfM | 보강 추출 여부(HD-29), SA17 |
| 권고 | `geometry.facade_expected` | 불리언: 중립 기준 점군에 외벽 후보 ≥ 1,000점이 있는가 | 하네스 | 외벽 점을 못 낸 방법을 D로 셀지(7.1) 결정 |
| 권고 | `geometry.facade_reason` | `"points"` 또는 null | 하네스 | 위와 같음 |
| 권고 | `area` | 문자열 (`lund` 등) | 메모 `area=` (HD-31) | 보고용 |
| 권고 | `dt_m1_min`, `dlum`, `light_note`, `crowd_note`, `dt_n_min`, `dlum_n` | 2.3-3 공변량 | 변환기 | SA15 |
| 권고 | `stabilization` | `off`/`on` | 세션 메타 | SA9 |
| 권고 | `timing_s.total_warm` | 실수(초). 실패 실행은 null | 하네스 | SPD-1. 분석은 실패 실행을 "무한히 느림"으로 센다 |
| 권고 | `candidate_gap_pct` | 후보 프레임 결손 비율 | 하네스 | SA5(D2에만 해당) |

현재 분석 코드의 읽기 경로: `research/analysis/loader.py`의 `flatten`이 위 필드를 읽는다. 없는 필드는 null로 읽고, `block`이 없으면 "P?"가 된다.

## 2. results.csv에 필요한 열

`place_id`, `block`, `gate_block`, `actual_duration_s`, `early_stop`, `judgeable`, `geometry_reason`, `sfm_ref_fps`를 더한다(지금은 없다).

## 3. 세션 단위로 한 번만 계산되어야 하는 값

- `geometry.aligned`, `scale_observable`, `horizontal_observable`, `judgeable`, `facade_expected`는 **세션 단위**(중립 기준 점군에서 한 번)로 정하고 모든 방법의 JSON에 같은 값을 쓴다. 방법마다 다르면 "장면 탓"과 "모델 탓"을 가를 수 없다.
- `geometry.reason = points`만 방법 단위다.

## 4. 처리 규칙 요약 (하네스가 알아야 할 것)

| 상황 | 하네스가 쓸 값 | 분석에서의 처리 |
|---|---|---|
| 실행 실패 (OOM·CRASH·TIMEOUT·EMPTY) | `status` ≠ OK, 지표 null | 평가 항목 아님. G_h·G_a·G_g = D, 속도는 무한대. P_B·게이트 분모에 B 미만으로 남음 |
| 정렬 실패 / 참조 SfM 미달 | `aligned = false` | G_g 없음(장면 탓), 세션은 분모에 남음, "기하 미검증" |
| 스케일 관측 불가 | `judgeable = "relative_only"`, 지표 값은 계산해 기록 | G_g에 쓰지 않음, SA6 보조 표에 "상대" |
| 정렬 성공, 지면 후보 < 2,000점 | `ground_med_m = null`, `reason = "points"` | G_g = D (모델 탓) |
| 영상이 짧음 | `actual_duration_s` 기록, 조건 T는 L ≥ T − 1.0초일 때만 실행 | 미측정(조기 종료)은 실패가 아님 |

## 5. 하네스에 요청하지 않는 것

- 혼합 모형 입력, 평가 항목 목록, 사람 평가 키는 분석 쪽(`research/analysis/staged.py`)이 만든다.
- 조기 종료 판정 자체는 분석 쪽도 같은 규칙으로 다시 계산한다(QA 재측정 대상).
