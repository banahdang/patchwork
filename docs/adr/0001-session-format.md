# ADR 0001 — 세션 데이터 형식 (세션 계약 v1.1.0)

- 상태: **제안** (S8 QA 검수 → S0 HUB 승인 시 "채택")
- 날짜: 2026-11-21 · 작성: S1 TD · 카드: T-001
- 계약 버전: `1.1.0` (`meta.json`의 `schema_version`). 이력: 1.0.0 (최초 제출) → 1.1.0 (HUB 결정 HD-01·HD-06·HD-07 반영, MINOR)
- 관련 문서: 04(3.1 세션 형식, P0.1~P0.2), 06(5장 동의·셔터·홈 구역), 07(6장 Observation), 09(1장 좌표계·시간), HUB 공지 2026-11-21, `운영/결정기록.md` HD-01·HD-04·HD-06·HD-07
- 구현: `contracts/session.schema.json`, `contracts/intrinsics.schema.json`, `contracts/session.files.json`, `contracts/regions.json`, `contracts/conventions.py`, `contracts/validate.py`, `contracts/inbox.md`, `contracts/inbox.py`, `contracts/examples/`, `contracts/tests/`

---

## 1. 맥락

촬영 앱이 여러 개이고 앞으로도 바뀐다. 계약은 **앱이 무엇이든 같은 세션 폴더**가 나오게 하고, 그 뒤의 모든 단계(복원·정합·평가·출처 기록)는 이 폴더만 읽게 만든다.

| 경로 (HD-01) | 입력 | 자세 | 계약에 주는 조건 |
|---|---|---|---|
| **D1-V** (P0 주 경로) | iPhone 13 mini 기본 카메라 영상(mov) + GPX | **없음** → 서버 SfM(GLOMAP, 교차 확인 COLMAP, HD-03) | 자세 없는 세션을 받아야 한다. 영상 원본 보존, 프레임 추출 규칙, 흔들림 보정 표시 |
| **D1-N** (부분 세트) | NeRFCapture zip (이미지 + ARKit 자세 + 보정값) + GPX | ARKit | 기기 자세 규약, zip 안 파일 시각으로 UTC 대응 |
| **D2** | Galaxy S23 + T-005 WebXR 스파이크 | ARCore (WebXR) | 스파이크 내보내기 형식을 이 계약이 정한다 (5.2절) |
| 나중 | LiDAR 기기, 자체 앱(P3) | — | 깊이·IMU·자체 GPS를 넣어도 깨지지 않아야 한다 |

가장 흔한 버그는 좌표 규약과 시각 혼동이다(09 가이드 1장·8장). 그래서 규약을 문서에만 두지 않고 **모든 meta.json에 선언**하게 하고, 검증기가 선언·헤더·값을 모두 확인한다.

---

## 2. 근거 조사: NeRFCapture의 실제 출력 형식

README에는 형식 설명이 없어("InstantNGP가 기대하는 형식") **소스 코드를 직접 확인**했다. 저장소 `jc211/NeRFCapture`, 커밋 `312cb01` (2023-12-11), MIT 라이선스. S8 QA가 T-007 검수에서 같은 커밋을 독립 대조했다.

| 사실 (소스 위치) | 계약·변환기에 주는 영향 |
|---|---|
| Offline 모드는 **"Save Frame"을 누를 때마다 한 장**을 저장한다 (`Views/ContentView.swift` 107–159행) | `capture.frame_selection = "manual"`. P0 경로 재편(HD-01)의 원인 |
| 출력: `{프로젝트}/images/{N}.png` + `transforms.json`, End를 누르면 zip으로 묶고 원본 폴더 삭제 (`DatasetWriter.swift` 42–105, 144–186행) | zip을 **그대로** `raw/`에 보존하고, 이미지는 `rgb/{N:06d}.png`로 꺼낸다. zip 안 최상위 폴더 이름은 실데이터로 확인(변환기는 `transforms.json`을 경로와 무관하게 찾는다) |
| 프레임 항목: `file_path`, `depth_path`(깊이 있을 때만), `transform_matrix`, `timestamp`, `fl_x`, `fl_y`, `cx`, `cy`, `w`, `h`. 최상위: `w`, `h`, `fl_x`, `fl_y`, `cx`, `cy`, `depth_integer_scale`, `frames` (`Models/Manifest.swift`, Swift `JSONEncoder` + `convertToSnakeCase`, nil은 생략) | 프레임별 내부 파라미터 → `intrinsics_frames.csv`(선택) |
| **`file_path`에 확장자가 없다**: `"images/{N}"`, 실제 파일은 `images/{N}.png` (`DatasetWriter.swift` 114, 145행) | 변환기가 `.png`를 붙여 찾는다 |
| `transform_matrix = arrayFromTransform(frame.camera.transform)`: ARKit 4×4를 **행 우선** 중첩 배열로 씀 (`Utils.swift` 31–38행) | 중첩 배열을 그대로 읽으면 곧 카메라→월드 행렬. 축 변환 불필요 |
| `timestamp = frame.timestamp` (ARFrame 시각, 초) | `t_device` = 이 값. **UTC는 어디에도 없다** → clock_sync 필요 |
| PNG 쓰기가 끝난 뒤 비동기로 매니페스트에 추가 (`DatasetWriter.swift` 169–183행) | `frames` 순서가 뒤바뀔 수 있다 → 변환기는 `timestamp`로 정렬. End 직후 쓰던 프레임은 빠질 수 있다 → 매니페스트에 없는 PNG는 보고 |
| zip 라이브러리(`marmelroy/Zip`)가 **각 파일의 수정 시각을 zip 항목 시각**으로 저장(DOS 형식: 현지 달력, 초는 짝수로 내림) — QA 확인 (`Zip.swift` 339–346행) | **프레임마다 벽시계 시각이 남는다** → NeRFCapture의 기본 시계 대응 `file_mtime` (3.4절) |
| 프로젝트·zip 이름 `DateFormatter "YYMMddHHmmss"` = 기기 현지 시각, `YY`는 **주 기준 연도** | **시각 근거로 쓰지 않는다** (3.4절 규칙). 연말연시에 연도가 1 틀릴 수 있다 |
| ARKit `worldAlignment = .gravity` (`ViewModels/ARViewModel.swift` 65–73행) | 월드 +Y = 중력 반대, 원점 = 추적 시작 위치, 방위는 시작 시 카메라 방향(북쪽 아님) |
| 이미지 = `frame.capturedImage`를 회전 없이 PNG로 (`Utils.swift` 48–54행) | 센서 고유 방향(가로) 이미지. 카메라 축과 이미지 축이 일치 → 회전 금지 |
| 깊이(LiDAR 기기일 때) = `CIImage` → `UIImage` → PNG | 소스 분석상 미터 값이 보존되지 않을 가능성이 높다 → 검증 전에는 `depth/`로 받지 않는다 |
| 앱 버전·추적 상태·GPS를 기록하지 않음 | `app.version = "unrecorded"` 허용(경고), GPS는 별도 로거 |

ARKit 공식 문서 확인 사항:
- `ARCamera.transform`: "월드 좌표계에서 카메라의 위치와 방향"(= 카메라→월드). 카메라 공간은 x축이 기기 긴 축(전면 카메라 → 홈 버튼 방향), y축 위, z축은 화면 쪽(= 카메라는 −z를 본다). 월드는 항상 오른손 좌표계.
- `WorldAlignment.gravity`: y축이 중력과 평행(`(0,-1,0)`이 아래), 원점은 기기의 초기 위치, −z는 초기 카메라 방향의 수평 성분.
- `ARFrame.timestamp`: "프레임을 캡처한 시각"(초). 기준 시계는 문서에 없음 → UTC 대응은 항상 별도로 기록한다.

---

## 3. 결정

### 3.1 폴더 구조

```
sessions/
  _inbox/{YYYYMMDD}_{device}/          # 사용자가 넣는 곳 — 계약 밖, contracts/inbox.md (3.10)
  {region_id}/                         # se-malmo | es-sapobla | kr-seoul | zz-misc
    {YYYYMMDD}_{device_id}_{seq}/      # 예: 20261207_iph13mini_001 — 변환기가 붙인다
      meta.json                        # 필수 — session.schema.json
      rgb/{frame_id:06d}.png|jpg       # 필수 — 컬러 프레임 (영상이면 변환기가 추출)
      poses.csv                        # 기기 자세 세션(pose_source arkit|arcore)이면 필수, 아니면 금지
      frames.csv                       # 자세 없는 세션(pose_source sfm|none)이면 필수 — frame_id,t_device
      intrinsics.json                  # arkit|arcore면 필수, sfm|none이면 선택
      intrinsics_frames.csv            # 선택 — 프레임별 fx,fy,cx,cy (varies_per_frame=true일 때 필수)
      gps.csv                          # gps.source가 로그형이면 필수
      imu.csv                          # capture.has_imu=true면 필수
      depth/  confidence/              # capture.has_depth=true면 필수
      raw/                             # 받은 원본 파일 그대로: NeRFCapture zip, 영상, GPX 트랙, 스파이크 zip
      privacy/                         # 선택 — 블러 마스크·처리 기록
      derived/{model}_{ver}/           # 선택 — 언제든 재생성 가능한 결과물
      derived/sfm_{tool}_{tool_ver}/   # SfM 기준 자세 (3.9)
```

- 폴더 이름 = `meta.session_id` = `{YYYYMMDD}_{device_id}_{seq}`. **사용자는 짓지 않는다 — 변환기가 붙인다** (HD-07).
  - `YYYYMMDD`는 **`start_utc`의 UTC 날짜**.
  - `device_id`: 물리 기기 하나를 가리키는 토큰. 현재 `iph13mini`, `s23` (HD-07).
  - `seq`: 같은 UTC 날짜·같은 기기에서 **모든 지역을 통틀어** 다음 빈 번호(3자리). 그래서 `session_id`만으로도 겹치지 않는다.
- 상위 폴더 = `meta.region_id`. 하위 구역은 폴더가 아니라 `meta.area_id`.
- 전역 키: `session_uuid`(UUID). 사람이 읽는 키: `{region_id}/{session_id}`.
- **`raw/`와 계약 파일은 한 번 쓰면 수정하지 않는다.** 바뀌는 것은 `derived/`뿐. v1.1부터 `raw/`는 메타데이터 일부가 아니라 **받은 원본 파일 그대로**다(영상·zip 바이트 동일). 이미지가 `rgb/`와 중복되는 비용은 출처 보존을 위해 감수한다.
- 영상은 계약 루트 파일이 아니다. 원본은 `raw/`, 프레임은 `rgb/` (CR-7, HD-06 수용).

### 3.2 meta.json

정확한 정의는 `contracts/session.schema.json`. ★ = v1.1에서 추가·변경.

| 필드 | 필수 | 내용 |
|---|---|---|
| `schema_version` | ✓ | semver, 현재 `1.1.0` (8장) |
| `session_id`, `session_uuid` | ✓ | 폴더 이름, 전역 UUID |
| `region_id` ★ | ✓ | `se-malmo` · `es-sapobla` · `kr-seoul` · **`zz-misc`**(파일럿 밖 범용). 도시별 ID는 만들지 않는다 |
| `area_id` ★ | `zz-misc`면 ✓ | `{region_id}-{자유 slug}` (소문자 a–z·0–9·하이픈), 예 `kr-seoul-jongno`, `zz-misc-lund` |
| `device` {`id`, `model`, `platform`, `os_version`?, `has_lidar`?} | ✓ | 기기 |
| `app` {`name`, `version`, `mode`?, `runtime`?, `converter`?} | ✓ | 앱·버전 (모르면 `"unrecorded"`, 경고) |
| `time` {`start_utc`, `end_utc`, `timezone`★?} | ✓ | 시작·종료 UTC(`…Z`만). `timezone`(IANA)은 `zz-misc`이거나 `file_mtime`일 때 필수 |
| `clock_sync` {`device_clock`, `method`, `pairs[]`, `uncertainty_s`} | ✓ | 기기 시계 ↔ UTC 대응 (3.4). ★ `video_pts`, `container_metadata` 추가 |
| `contributor` {`pseudonym_id`, `tier`} | ✓ | 가명 ID `p-[0-9a-z]{6,16}`, 등급 `team`·`participant` |
| `consent` {…, `home_zone`?} | ✓ | 동의 상태. 저장소에는 `granted`만, `home_zone`이면 공개 불가 |
| `environment` | ✓ | `indoor`·`outdoor` — 장면 코드와 일치 (S1–S8 실외, S9–S12 실내) |
| `scene_code`, `method_code` | ✓ | `S1`–`S12`, `M1`–`M3` |
| `capture.pose_source` ★ | ✓ (1.1부터) | **`arkit` · `arcore` · `sfm` · `none`** (3.3) |
| `capture` {`frame_selection`, `rgb`{`format`,`count`}, `target_duration_s`?, `has_depth`?, `depth`?, `has_imu`?, `shutter_closed_intervals`?} | ✓ | 깊이·IMU 유무(선택), 셔터 닫힘 구간 |
| `capture.stabilization` ★ | 영상이면 ✓ | `off` · `on` · `unknown` — EIS는 프레임마다 내부 파라미터를 바꿔 SfM에 해롭다(HD-04) |
| `capture.video` ★ | 영상 세션이면 ✓ | 원본 경로(`raw/…`), 컨테이너, 저장 크기, fps, 길이, 회전 메타데이터, 추출 규칙 (3.8) |
| `gps` {`source`, `app`?, `altitude_reference`, `start_point`?} | `zz-misc`면 위치 ✓ | `none`·`gpx_logger`·`browser_geolocation`·`device_native`·`manual_start_point` |
| `world_frame`, `pose_convention` | arkit·arcore면 ✓, sfm·none이면 **금지** | 3.3 |
| `privacy`, `notes`, `extensions` | | 블러 여부, 메모, 실험 필드 |

정의되지 않은 필드는 거부한다(`E_SCHEMA_ADDITIONAL`) — 오타로 필드가 "빠지는" 사고를 막는다. 실험 필드는 `extensions` 아래에 둔다.

### 3.3 자세 출처와 자세 규약

**`capture.pose_source`** (HD-06):

| 값 | 뜻 | 루트 `poses.csv` | 프레임 색인 | `world_frame`·`pose_convention` | 시계 |
|---|---|---|---|---|---|
| `arkit` | 촬영 중 ARKit 추적 (NeRFCapture, 자체 iOS 앱) | 필수 | `poses.csv` | 필수 (`arkit_gravity`) | `arkit_frame_timestamp` |
| `arcore` | 촬영 중 ARCore 추적 (WebXR 스파이크) | 필수 | `poses.csv` | 필수 (`webxr_*`) | `webxr_performance_now` |
| `sfm` | 기기 자세 없음, 기준 자세는 SfM으로 **`derived/`에** 만든다 (D1-V) | 금지 | `frames.csv` | 금지 | `video_pts` |
| `none` | 자세 없음, 만들 계획도 없음 | 금지 | `frames.csv` | 금지 | `video_pts` |

v1.1에서 자세 없는 세션은 영상 세션뿐이다(`capture.video` 필수). 자세 없는 사진 묶음이 필요해지면 MINOR로 추가한다.

**PATCHWORK 자세 규약 `patchwork-gl-c2w-v1`** (기기 자세 세션의 meta.json `pose_convention`에 그대로 선언; `derived/sfm_*`의 카메라 규약도 같다):

| 항목 | 결정 |
|---|---|
| 손잡이 | **오른손** 좌표계 (월드·카메라 모두) |
| 월드 | 세션 로컬 추적 좌표계. **+Y = 위**(중력 반대), 원점·수평 방위는 추적기가 시작 시 정함. **북쪽 정렬 아님** — 지구 좌표 정렬은 버블 계약(P1)에서. (SfM 월드는 3.9) |
| 카메라 축 | **+X = 저장된 이미지의 오른쪽, +Y = 이미지의 위, 카메라는 −Z를 본다** (OpenGL·ARKit·WebXR 방식) |
| 변환 방향 | **카메라→월드** (T_wc). 위치 = 월드에서의 카메라 중심 |
| 회전 표현 | 단위 **해밀턴** 쿼터니언, 파일 순서 **`qx,qy,qz,qw` (스칼라 마지막)**, `qw ≥ 0` 정규화 권장 |
| 단위 | 위치 **미터**, 시각 **초** |
| 시각 | `t_device` = 기기 시계(3.4) 초 단위 |

헤더는 정확히 다음과 같아야 한다(순서 포함):

```
frame_id,t_device,tx,ty,tz,qx,qy,qz,qw
0,18234.512,-4.349655,0,-0.995529,0.224912697,-0.089072031,-0.67038369,0.701474276
```

- `frame_id`: 0 이상 정수, 엄격히 증가(빈 번호 허용). 이미지 = `rgb/{frame_id:06d}.{png|jpg}`. `t_device`: 엄격히 증가.
- **이미지 방향 규칙**: 카메라 축은 *저장된* 이미지 기준이다. 행은 위→아래로 저장한다. 기기 자세 세션의 이미지는 **원래 방향 그대로**(아이폰은 가로 센서 방향, WebXR은 화면 방향). 영상에서 뽑은 프레임은 **똑바로 선 방향**(회전 메타데이터 적용, 3.8).
- 자세 없는 세션의 프레임 색인은 `frames.csv`(`frame_id,t_device`).

### 3.4 시각 규약과 `clock_sync`

- JSON의 UTC는 `YYYY-MM-DDTHH:MM:SS[.ffffff]Z`만 허용. CSV의 UTC(`gps.csv`의 `t_utc`)는 Unix epoch 초.
- `t_device`는 항상 **초**. `clock_sync.device_clock`:
  - `arkit_frame_timestamp`: `ARFrame.timestamp`
  - `webxr_performance_now`: XR 프레임 콜백의 `time`(ms) ÷ 1000
  - `video_pts` ★: 영상 첫 프레임의 표시 시각을 0으로 한 초 단위 시각
- 대응식: 쌍이 1개면 `utc(t) = utc₀ + (t − t₀)`, 2개 이상이면 최소제곱 직선. 기울기가 1에서 1e-3 이상 벗어나면 거부(ms·초 혼동).
- **시각 근거 규칙 (HD-06 3)**: UTC 대응과 `start_utc`·`end_utc`는 **데이터 안의 시각**(프레임 시각, zip 항목 시각, 컨테이너 생성 시각, 앱이 기록한 쌍)과 GPX로만 정한다. **파일 이름(NeRFCapture `YYMMddHHmmss.zip`, 주 기준 연도 `YY` 포함), `_inbox` 폴더 날짜, 메모의 `start=`는 시각 근거로 쓰지 않는다.** `start_utc`는 첫 프레임의 UTC, `end_utc`는 마지막 프레임(영상은 영상 끝)의 UTC.
- `method`와 입력원별 기본값:

| 입력원 | 기본 `method` | 방법 | 불확도 (잠정) |
|---|---|---|---|
| NeRFCapture (D1-N) | **`file_mtime`** | zip 안 `images/N.png` 항목 시각(현지, DOS 2초 내림)을 `time.timezone`으로 UTC로 바꾸고 `t_device`에 최소제곱으로 맞춤. 기울기는 1로 고정, 내림 편향 +1 s 보정(`conventions.fit_file_mtime_offset`). 쌍은 첫·마지막 프레임으로 기록 | 1.0 s (QA 추정 ≤0.5 s, 첫 현장 세션 FC-3으로 조정) |
| NeRFCapture + 시계 사진 | `clock_photo` (선택) | 한 프레임으로 GPX 로거 시계를 찍고 읽은 값 | ±0.5 s |
| 영상 (D1-V) | **`container_metadata`** | 컨테이너 생성 시각(UTC) ↔ `t_device = 0`. GPX와 겹치는지 확인 | 1.0 s (생성 시각이 녹화 시작인지 실데이터로 확인) |
| WebXR 스파이크 (D2) | `native_pair` | 시작·내보내기 시점의 (`performance.now()/1000`, `Date`) 쌍 2개 이상 | 0.01 s |

- `file_mtime`이면 `time.timezone`(IANA) 필수(1.1부터). 시간대 규칙(서머타임 포함)은 IANA 데이터로 적용한다.
- 보행 1.4 m/s에서 1 s ≈ 1.4 m → P1 정합 게이트(2 m)에 직접 영향. P1 정밀 요건은 포크의 `native_pair` 또는 D2로 해결(HD-02 보류 중).
- 검증기는 모든 프레임(영상은 영상 처음과 끝도)을 UTC로 옮겨 `[start_utc, end_utc] ± max(2 s, 3×uncertainty_s)` 안에 드는지 본다(`E_CLOCK_RANGE`). 생성 시각을 현지 시각으로 잘못 읽는 사고(1시간 어긋남)가 여기서 걸린다.

### 3.5 내부 파라미터 — `intrinsics.json`

- `rgb/`에 **저장된 이미지의 픽셀 단위**. `width`·`height`는 실제 이미지 크기와 같아야 한다(헤더를 읽어 확인).
- 픽셀 원점: 왼쪽 위 픽셀의 **왼쪽 위 모서리**(COLMAP 방식). OpenCV로는 `cx−0.5`, `cy−0.5`. ARKit·WebXR 값은 ±0.5 px 불확도로 본다.
- `model`: `pinhole` 또는 `opencv`(+`distortion`).
- `varies_per_frame=true`면 `intrinsics_frames.csv`. `source.type`: `arkit_camera_intrinsics` · `webxr_projection_matrix`(원본 행렬 저장, 검증기가 재계산 대조) · `calibration` · `estimated`.
- 주점이 이미지 중심의 30–70% 밖이면 회전된 내부 파라미터로 보고 거부.
- 자세 없는 영상 세션(sfm·none)은 기기가 내부 파라미터를 주지 않으므로 선택. SfM 추정값은 `derived/sfm_*/intrinsics.json`에.

### 3.6 선택 항목 — 깊이·IMU·GPS

| 파일 | 조건 | 형식 |
|---|---|---|
| `depth/`, `confidence/` | `capture.has_depth=true` | 16-bit PNG, 미터 = 값 × `unit_m`, 0 = 무효. 신뢰도 8-bit 0/1/2 |
| `imu.csv` | `capture.has_imu=true` | `t_device,ax,ay,az,gx,gy,gz` — 기기 몸체 좌표(+x 오른쪽, +y 위쪽 가장자리, +z 화면 밖), 가속도 m/s²(눕히면 `(0,0,+9.81)`), 각속도 rad/s. v1에서는 잠정 |
| `gps.csv` | `gps.source`가 로그형 | `t_utc,lat,lon,alt,h_acc,v_acc,speed,heading`. `alt` 기준면은 `gps.altitude_reference`. 원본 GPX는 `raw/`에 그대로, `gps.csv`에는 세션 ±5분의 점만(보간 없음) |

- 선언 없이 데이터만 있으면 경고, 선언했는데 없으면 거부.
- GPS가 지역 중심에서 `error_km`(100 km)보다 멀면 거부(위경도 뒤바뀜·부호 오류). `zz-misc`는 중심이 없어 거리 검사를 하지 않는 대신 **위치(`gps.csv` 또는 `start_point`)가 필수**.

### 3.7 지역 — `contracts/regions.json`

| id | 중심·반경 | 시간대 | 정답 LiDAR (`gt_lidar`) |
|---|---|---|---|
| `se-malmo` | 있음 | Europe/Stockholm | `lantmateriet` |
| `es-sapobla` | 있음 | Europe/Madrid | `pnoa` |
| `kr-seoul` | 있음 | Asia/Seoul | `none` (T-004 범위 밖) |
| `zz-misc` ★ | 없음 | 없음 → `time.timezone` 필수 | `none` |

- `zz-misc`: 파일럿 밖 P0 촬영용(HD-06). `area_id`·`time.timezone`·위치 필수. 특정 도시 ID(예: 룬드)는 만들지 않고 `area_id = zz-misc-lund`처럼 쓴다. `zz-`는 ISO 3166의 사용자 지정 코드 영역이라 실제 국가 코드와 겹치지 않고, 기존 `area_id` 정규식(`^[a-z]{2}-…`)에도 맞는다.
- 지역 ID의 원본은 이 파일이다(CR-9). 지역 추가 = MINOR.

### 3.8 영상 세션 (D1-V) ★

- 원본 영상(mov/mp4)은 `raw/`에 바이트 그대로. `capture.video.file = "raw/IMG_0412.MOV"`.
- `capture.video`: `container`(`mov`·`mp4`), `width`·`height`(저장된 크기, 회전 전), `fps`(공칭), `duration_s`, `rotation_deg`(컨테이너의 표시 회전, 예: 아이폰 세로 영상 `-90`), `codec`?, `extraction`{`fps`, `rotation_applied`, `scale`?, `tool`}.
- **프레임 추출 규칙** (변환기):
  1. 기본 **2 fps**(30초 → 60장). S7 평가 프로토콜이 다른 값을 정하면 그 값. 값은 `extraction.fps`에 기록.
  2. **회전 메타데이터를 적용해 똑바로 선 방향으로 저장**(`rotation_applied: true`, v1에서는 필수). ffmpeg는 기본으로 자동 회전한다 — 끄는 옵션(`-noautorotate`)을 쓰지 않는다. 검증기는 프레임의 가로세로 비가 똑바로 선 비율과 맞는지 확인한다(`E_VIDEO`).
  3. 해상도는 원본(`scale` 1). 줄이면 `scale`에 기록.
  4. 형식 JPEG(품질 95 권장), 이름 `rgb/{frame_id:06d}.jpg`, `frame_id`는 0부터.
  5. `frames.csv`의 `t_device` = 추출한 프레임의 표시 시각(초, 첫 프레임 0). ffmpeg `fps` 필터의 출력 시각은 격자 시각이라 원본과 최대 ½프레임(30 fps에서 17 ms) 다를 수 있다 — 허용.
  6. 도구·버전을 `extraction.tool`에(예: `ffmpeg 6.1.1`).
- `capture.stabilization`: 기본 카메라 앱처럼 끌 수 없으면 `on`, 모르면 `unknown`, 보정을 끈 앱(HD-04 확인 대상)이면 `off`. 메모의 `stab=`에서 온다. 분석의 공변량으로 쓴다.
- `frame_selection`은 추출 방식이므로 보통 `interval`.

### 3.9 SfM 자세의 위치 ★

SfM 자세는 원본 세션을 바꾸지 않고 `derived/`에 둔다 (HD-06 1). 도구·버전이 바뀌면 새 폴더를 만든다.

```
derived/sfm_{tool}_{tool_version}/       # 예: derived/sfm_glomap_1.0.0/, derived/sfm_colmap_3.11/
  sfm_meta.json   # 필수: tool, tool_version, created_utc, frames_input, frames_registered,
                  #       world_frame {gravity_aligned: bool, scale: "metric" | "arbitrary"}
  poses.csv       # 필수: 3.3과 같은 헤더·카메라 규약(c2w, xyzw). frame_id는 이 세션 rgb/의 프레임
  intrinsics.json # 선택: SfM 추정값 (source.type = "estimated")
  sparse/         # 선택: 도구 고유 결과(COLMAP 모델 등)
```

- SfM 월드는 방위·축척이 임의다. 중력 정렬·미터 축척을 했으면 `sfm_meta.world_frame`에 적는다.
- 등록되지 않은 프레임은 `poses.csv`에 넣지 않는다.
- D1-N처럼 기기 자세가 있는 세션에도 교차 확인용 SfM을 같은 규칙으로 둘 수 있다.
- 검증기는 `derived/sfm_*`가 있으면 이름·`sfm_meta.json`·`poses.csv` 형식을 확인한다(`E_DERIVED_SFM`). 다른 `derived/` 하위 폴더는 확인하지 않는다.

### 3.10 `_inbox`와 메모 한 줄 ★

사용자는 세션 폴더를 만들지 않는다(HD-07). 그날 원본을 `_inbox/{YYYYMMDD}_{device}/`에 넣고 `memo.txt`에 촬영 1건 = 1줄을 쓴다. 상세는 **`contracts/inbox.md`**, 검사기는 `contracts/inbox.py`.

```
file=IMG_0412.MOV scene=S1 method=M3 len=15 env=outdoor region=zz-misc area=lund tz=Europe/Stockholm stab=unknown who=p-3k9x2m7q start=14:03 note=D1-V 골목 시험
```

### 3.11 검증기 — `contracts/validate.py`

```
python contracts/validate.py SESSION_DIR [...]           # 0 = 통과(경고 허용), 1 = 오류, 2 = 사용법 오류
python contracts/validate.py --recursive PATCHWORK_data/sessions --json
python contracts/validate.py --list-codes
python contracts/inbox.py --all PATCHWORK_data/sessions/_inbox
```

- 의존성: `jsonschema`만. 오류·경고 코드(`E_*`, `W_*`)는 안정적인 식별자다.
- 거부 예제 36종: `contracts/examples/invalid/cases.json`, `materialize_invalid.py OUT --check`.

---

## 4. 좌표 규약 변환표

기호: T_wc = 카메라→월드 4×4, F = diag(1, −1, −1, 1)(카메라 y·z 축 뒤집기, F⁻¹ = F). 함수는 `contracts/conventions.py`, 테스트는 `contracts/tests/test_conventions.py`.

| 체계 | 카메라 축 (오른쪽 / 위 / 시선) | 자세 방향 | 회전 표기·순서 | 저장 방식 | → PATCHWORK (T_wc) | 함수 |
|---|---|---|---|---|---|---|
| **PATCHWORK v1** | +x / +y / **−z** | 카메라→월드 | 쿼터니언 **x,y,z,w** (해밀턴) | `poses.csv` | — | `pose_to_matrix`, `matrix_to_pose` |
| **ARKit** `ARCamera.transform` | +x / +y / −z (가로 센서 방향 기준) | 카메라→월드 | `simd_float4x4` **열 우선** | 메모리 | `M = [c0 c1 c2 c3]` 그대로 | `arkit_columns_to_c2w` |
| **NeRFCapture** `transform_matrix` | ARKit과 동일 | 카메라→월드 | 4×4 **행 우선 중첩 배열** | `transforms.json` | 중첩 배열 = T_wc | `nerfcapture_matrix_to_c2w` |
| **WebXR** `XRView.transform` | +x / +y / −z (화면 방향 기준) | 카메라→월드 | `orientation` = **x,y,z,w**, `matrix` = **열 우선** | JS 객체 | position·orientation 그대로 | `webxr_matrix_to_c2w` |
| **OpenCV** (c2w로 쓸 때) | +x / **−y** / **+z** | 카메라→월드 | 회전행렬 | — | T_wc = T_cv · F | `cv_c2w_to_gl_c2w`, `gl_c2w_to_cv_c2w` |
| OpenCV `solvePnP` 결과 | 위와 같음 | **월드→카메라** | rvec, tvec | — | T_wc = (T_cw)⁻¹ · F | (위 함수 + 역행렬) |
| **COLMAP / GLOMAP** `images.txt` | +x / −y / +z | **월드→카메라** | **QW,QX,QY,QZ** + TX,TY,TZ | 텍스트 | T_wc = (T_cw)⁻¹ · F, 카메라 중심 = −Rᵀt | `colmap_to_gl_c2w`, `gl_c2w_to_colmap` |
| instant-ngp / nerfstudio `transforms.json` | +x / +y / −z | 카메라→월드 | 4×4 행 우선 | JSON | 규약은 같음(로더별 축척·원점 이동 주의) | (NeRFCapture와 동일) |

- GLOMAP은 COLMAP과 같은 모델 형식을 쓰므로 `derived/sfm_*`로 옮길 때 `colmap_to_gl_c2w`를 쓴다.
- 월드 축 변환(참고, P1): y-위 → z-위는 `YUP_TO_ZUP` (x, y, z) → (x, −z, y).

**내부 파라미터** (WebXR 투영행렬 p, 열 우선, 이미지 W×H, 행은 위→아래):

```
fx = p[0]·W/2     cx = (1 − p[8])·W/2
fy = p[5]·H/2     cy = (1 + p[9])·H/2
```

**쿼터니언 순서 주의**: 스칼라 마지막(x,y,z,w) — PATCHWORK, WebXR, SciPy `as_quat()`, ROS 메시지, Eigen `coeffs()`. 스칼라 먼저(w,x,y,z) — COLMAP/GLOMAP, Eigen 생성자 인수, PyTorch3D. 그래서 헤더를 고정했다(`E_POSE_HEADER`, `derived/sfm_*`는 `E_DERIVED_SFM`).

---

## 5. 입력원별 변환 규칙

변환기 공통: `_inbox` 메모 한 줄 → 세션 하나 (`contracts/inbox.md` 3장).

### 5.1 D1-N: NeRFCapture zip → 세션 (T-002)

1. zip을 `raw/{원래 이름}.zip`으로 **그대로** 복사. 그날 GPX도 `raw/`에 그대로.
2. zip 안 `transforms.json`(경로 무관)을 읽고 `frames`를 `timestamp`로 정렬. `frame_id` = `file_path`의 숫자 N. `images/N.png` → `rgb/{N:06d}.png`(바이트 그대로, 회전 금지).
3. 자세: `T_wc = transform_matrix` → `matrix_to_pose` → `poses.csv`. `pose_source = arkit`, `world_frame = arkit_gravity`.
4. 내부 파라미터: 첫 프레임 → `intrinsics.json`, 프레임별 → `intrinsics_frames.csv`.
5. 시각: zip 항목 시각으로 `file_mtime`(3.4). 시간대는 지역 레지스트리 또는 메모 `tz=` → `time.timezone`. zip 이름은 쓰지 않는다.
6. GPX → `gps.csv`(세션 ±5분, `altitude_reference = msl_device_unknown`).
7. `has_lidar=false`, `has_depth=false`, `frame_selection="manual"`, 앱 버전 모르면 `"unrecorded"`.

예제: `contracts/examples/valid/sessions/es-sapobla/20261205_iph13mini_001/` (zip에서 `poses.csv`·시계 쌍을 다시 계산하는 테스트 포함).

### 5.2 D2: S23 WebXR 스파이크 내보내기 (T-005)

스파이크는 **세션 폴더를 그대로** zip으로 내보낸다. HD-10에 따라 v1.0 명세로 시작해도 된다 — v1.0.0으로 쓴 세션은 v1.1 검증기를 그대로 통과한다. 가능하면 `schema_version: "1.1.0"`과 `capture.pose_source: "arcore"`를 쓴다.

```js
// session start
const refSpace = await session.requestReferenceSpace('local-floor')   // fallback: 'local' -> world_frame.type
const binding = new XRWebGLBinding(session, gl)
clockPairs.push({ t_device: performance.now() / 1000, utc: new Date().toISOString() })

function onXRFrame(time, frame) {                 // time: DOMHighResTimeStamp, ms
  const pose = frame.getViewerPose(refSpace)
  if (!pose || shutterClosed) return              // shutter: record [t_open, t_close] in seconds
  const view = pose.views[0]                      // camera pose == view pose (raw camera access spec)
  if (!dueForCapture(time)) return
  const p = view.transform.position, q = view.transform.orientation
  poses.push([frameId, time / 1000, p.x, p.y, p.z, q.x, q.y, q.z, q.w])   // NO axis change
  const tex = binding.getCameraImage(view.camera) // view.camera.width/height = image size
  // draw tex into an FBO, gl.readPixels -> rows are bottom-up: flip vertically before JPEG encode
  // intrinsics: fx = P[0]*W/2, fy = P[5]*H/2, cx = (1-P[8])*W/2, cy = (1+P[9])*H/2 ; also store P as-is
  frameId++
}
// on export: push a second clock pair, write meta.json / poses.csv / intrinsics.json / rgb/*.jpg / gps.csv / imu.csv
```

- `clock_sync`: `webxr_performance_now`, `native_pair`, 시작·내보내기 2쌍 이상.
- GPS(선택): `navigator.geolocation` → `t_utc = timestamp/1000`, `alt`(WGS84 타원체), `h_acc = accuracy`, `v_acc = altitudeAccuracy`, `speed`, `heading`(정지 시 null → 빈 칸).
- IMU(선택): `DeviceMotionEvent` → `t_device = timeStamp/1000`, `accelerationIncludingGravity`(m/s²), 각속도 deg/s → rad/s. **alpha/beta/gamma ↔ x/y/z 대응은 명세와 과거 문서 사이에 혼선이 있어 실측 확인 후 고정.**
- 이미지 상하 반전은 검증기가 잡을 수 없다 → T-005 시험에서 육안 확인.

예제: `contracts/examples/valid/sessions/se-malmo/20261206_s23_001/`.

### 5.3 D1-V: 영상 + GPX → 세션 (T-002) ★

1. 영상을 `raw/{원래 이름}`으로 **그대로** 복사. 그날 GPX도 `raw/`에.
2. ffprobe로 `width`·`height`·`fps`·`duration_s`·`rotation_deg`·`codec`·생성 시각을 읽어 `capture.video`에.
3. 3.8 규칙대로 `rgb/`에 추출하고 `frames.csv`를 쓴다.
4. 시각: 생성 시각(UTC) ↔ `t_device = 0` → `container_metadata`. 아이폰의 `com.apple.quicktime.creationdate`는 시간대 오프셋이 붙은 현지 시각이므로 UTC로 바꾼다. GPX와 겹치는지 확인한다.
5. `pose_source = "sfm"`(D1-V), `stabilization` = 메모 `stab=`(없으면 `unknown`), `world_frame`·`pose_convention`·`poses.csv` 없음.
6. SfM(GLOMAP/COLMAP)은 별도 작업으로 `derived/sfm_{tool}_{ver}/`에 쓴다(3.9).

예제: `contracts/examples/valid/sessions/zz-misc/20261207_iph13mini_001/` (작은 실제 QuickTime 영상, 세로 회전 메타데이터, `derived/sfm_glomap_0.0.0-example/` 포함).

### 5.4 GPX 합치기

`gps.csv`는 원본 GPS 기록을 UTC로만 정리한다(보간하지 않음). 프레임별 위치는 `derived/`에서 `utc(t_device)`로 보간한다. 시계 대응을 나중에 고쳐도 원본을 다시 만들 필요가 없다.

---

## 6. Observation(07 문서 6장)과의 대응

| Observation 항목 | 세션 계약의 출처 |
|---|---|
| session | `session_uuid` (+ `region_id/session_id`) |
| time | `time.start_utc`·`end_utc`, 프레임별은 `clock_sync`로 계산 (+ `uncertainty_s`) |
| device | `device.model`, `device.platform`, `app.name/version`, `capture.pose_source` |
| contributor | `contributor.pseudonym_id` (실명 매핑은 계약 밖) |
| quality | 원본에는 없음 → `derived/qc_*`(L0 품질)에서 생성. 공변량: `frame_selection`, `stabilization` |
| 접근 범위 | `consent.public_release`, `consent.home_zone`, `consent.research_use` → 버블 `access`의 입력 |

---

## 7. 대안과 기각 이유

| 대안 | 기각 이유 |
|---|---|
| 정규 규약을 OpenCV(y-아래, +z 시선) c2w로 | 기기 입력원(ARKit, WebXR)이 모두 OpenGL식이라 촬영 쪽(JS·Swift)에 변환 코드가 필요해진다. 변환은 테스트된 한 곳(`conventions.py`)에서 |
| NeRFCapture `transforms.json`을 그대로 계약으로 | UTC·GPS·동의·장면 코드를 담을 곳이 없고 앱 종속 |
| 자세를 4×4 행렬로 저장 | 행·열 우선 혼동의 원인 |
| 프레임별 JSON / Parquet | 사람이 열어 보기 어렵거나 도구 의존. 대용량은 v2에서 재검토 |
| 폴더 날짜를 현지 날짜로 | 시간대 정보가 없어 모호. 현지 날짜는 `_inbox` 폴더에서만 정리용으로 |
| **SfM 자세를 루트 `poses.csv`에** ★ | SfM은 도구·버전마다 결과가 달라 "원본은 덮어쓰지 않는다" 원칙과 충돌. 월드 축척·방위도 기기 자세와 의미가 다르다 → `derived/sfm_*` |
| **영상을 루트 계약 파일(`video.mp4`)로** ★ | 원본 파일 이름(IMG_0412.MOV)이 출처 추적에 유용하고, 모든 모델이 같은 프레임을 보게 하려면 추출 결과(`rgb/`)가 계약에 있어야 한다 → 영상은 `raw/`, 프레임은 `rgb/` |
| **파일 이름·폴더 날짜를 시각 근거로** ★ | NeRFCapture 이름은 현지 시각 + 주 기준 연도 `YY`, 사용자 폴더 날짜는 손으로 쓴 값 → 데이터 안의 시각만 |
| **도시별 지역 ID**(`se-lund`, `other-lund`) ★ | 파일럿이 정해진 독립 프로젝트. 통계·기반맵·정답 LiDAR가 지역 단위라 섞이면 안 된다 → `zz-misc` + `area_id` (HD-06) |
| `region_id` 자유 문자열 | 오타 방지가 더 중요. 지역 추가 = MINOR |
| `meta.json`에 미지 필드 허용 | 오타가 조용히 무시되어 필수 정보가 빠진다 |
| 사용자가 세션 ID를 짓기 ★ | UTC 날짜·순번을 현장에서 정확히 매기기 어렵고(T-007 QA F-4), 충돌 시 고치기 어렵다 → 변환기가 부여 (HD-07) |

---

## 8. 하위 호환 규칙 (semver)

`schema_version = MAJOR.MINOR.PATCH`. 계약 파일(`session.schema.json`, `intrinsics.schema.json`, `session.files.json`, `regions.json`)과 검증기는 함께 버전을 올린다.

| 증가 | 언제 | 예 | 기존 세션 |
|---|---|---|---|
| **PATCH** | 허용 집합이 바뀌지 않는 수정 | 설명 문구, 검증기 버그 수정 | 그대로 유효 |
| **MINOR** | 하위 호환 추가 | 선택 필드·파일 추가, enum 값 추가, 요구 완화, **새 버전에만 적용되는 새 필수 조건** | 그대로 유효 (재작성 불필요) |
| **MAJOR** | 기존 세션을 무효로 만드는 변경 | 필드 삭제·이름 변경, 모든 버전에 대한 선택→필수, enum 축소, 단위·좌표 규약·CSV 헤더 변경 | `contracts/migrations/v{N}_to_v{N+1}.py`로 이전, 원본 보존 |

- 검증기는 같은 MAJOR이고 MINOR가 자기 이하인 세션만 받는다. 더 새로운 MINOR는 `E_VERSION`으로 거부(모르는 필드를 오타로 오판하지 않도록).
- 새 MINOR가 필드를 필수로 만들 때는 **그 MINOR 이상을 선언한 세션에만** 적용한다(버전별 규칙은 검증기 `_check_version_rules`).
- 모든 스키마 변경 = ADR 개정 + 버전 증가 + 예제 갱신(`build_examples.py`) + 검증기 테스트.

**적용 사례: 1.0.0 → 1.1.0 (MINOR)**

| 변경 | 종류 | 1.0.0 세션 |
|---|---|---|
| `capture.pose_source` | 1.1 이상에만 필수. 1.0.x는 `world_frame`에서 추론(`arkit_gravity`→arkit, `webxr_*`→arcore) | 유효 |
| `poses.csv`·`intrinsics.json`·`world_frame`·`pose_convention`이 조건부 | 완화 (1.0.x에는 기존 필수 규칙 유지) | 유효 |
| `frames.csv`, `capture.video`, `capture.stabilization`, `time.timezone` | 선택 추가 / 새 경우에만 필수 | 유효 |
| `file_mtime`이면 `time.timezone` 필수 | 1.1 이상에만 적용 | 유효 |
| `region_id`에 `zz-misc`, `device_clock`에 `video_pts`, `method`에 `container_metadata` | enum 추가 | 유효 |
| `derived/sfm_*` 형식 검사 | 새 규칙(이전에는 없던 폴더) | 유효 |

테스트 `test_1_0_sessions_stay_valid_under_1_1`이 이를 확인한다. 규약 식별자 `patchwork-gl-c2w-v1`은 바뀌지 않았다.

---

## 9. 결과와 영향

- 좋아지는 점: 앱이 바뀌어도(영상 → NeRFCapture → 포크 → 자체 앱, WebXR) 변환기만 바꾸면 된다. 좌표·시각·단위·회전 오류 대부분이 저장 전에 걸린다. 사용자는 이름 규칙을 외울 필요 없이 원본과 메모 한 줄만 남긴다.
- 비용: 변환기(T-002)가 시각 대응·프레임 추출·순번 부여를 맡는다. `raw/`에 원본을 통째로 두어 저장 공간이 늘어난다(영상·zip + 추출 프레임).
- 알려진 한계:
  - 값 자체가 다른 규약으로 계산됐지만 선언은 맞는 경우, 이미지 상하 반전, 1 m 미만으로만 움직인 mm 단위 오류, 0.5 px 주점 차이는 검출하지 않는다.
  - 영상 컨테이너 생성 시각이 녹화 시작인지(끝이 아닌지)는 실기기로 확인해야 한다. 끝이라면 `t_device = duration_s` 쪽 쌍으로 바꾼다.
  - `file_mtime` 불확도(1.0 s)는 잠정 — 첫 현장 세션(QA FC-3)으로 조정.
  - NeRFCapture zip 안 최상위 폴더 구조는 실데이터로 확인 필요(변환기는 경로 무관하게 찾음).
  - IMU 축·외부 파라미터는 잠정. 깊이 형식은 LiDAR 기기 확보 시 재확인.
  - 기본 카메라 앱의 흔들림 보정은 끌 수 없을 수 있다(HD-04) → `stabilization` 공변량으로만 처리.

---

## 10. 근거 링크

- NeRFCapture 저장소 (MIT), 확인 커밋 `312cb01`: https://github.com/jc211/NeRFCapture — `NeRFCapture/DatasetWriter.swift`, `Models/Manifest.swift`, `Utils.swift`, `ViewModels/ARViewModel.swift`, `Views/ContentView.swift`
- Zip 라이브러리 (zip 항목 시각 = 파일 수정 시각, QA 확인 커밋 `67fa558`): https://github.com/marmelroy/Zip
- instant-ngp 데이터셋 안내(NeRFCapture 절): https://github.com/NVlabs/instant-ngp/blob/master/docs/nerf_dataset_tips.md
- ARKit `ARCamera.transform`: https://developer.apple.com/documentation/arkit/arcamera/transform
- ARKit `WorldAlignment.gravity`: https://developer.apple.com/documentation/arkit/arconfiguration/worldalignment-swift.enum/gravity
- ARKit `ARFrame.timestamp`: https://developer.apple.com/documentation/arkit/arframe/timestamp
- WebXR Device API: https://immersive-web.github.io/webxr/ (https://www.w3.org/TR/webxr/)
- WebXR Raw Camera Access: https://immersive-web.github.io/raw-camera-access/
- High Resolution Time: https://www.w3.org/TR/hr-time-3/
- COLMAP 출력 형식: https://colmap.github.io/format.html
- Device Orientation and Motion: https://www.w3.org/TR/orientation-event/
- Geolocation: https://www.w3.org/TR/geolocation/
- GPX 1.1 스키마: https://www.topografix.com/GPX/1/1/
- IANA 시간대 데이터베이스: https://www.iana.org/time-zones
