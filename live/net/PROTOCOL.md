# 전송 프로토콜 `patchwork-live-net` 0.4

0.4(L-012)는 0.3에 더하기만 했다: 세션 설정 `final`·`material`·`mesh_options`, 결과 파일 `map_final.ply`·`material.pwm`·`model.glb`, `status.after_step`·`after_done`, `final.final`·`final.material`, `POST /api/remake`. 이 셋을 청하지 않으면 `mesh`의 뜻과 결과 파일은 0.3과 같다.

0.3(L-011)은 0.2에 더하기만 했다: 세션 설정 `mesh`·`mesh_mm`, 결과 묶음의 메시 파일과 `map_shown.ply`, `final.mesh`, `accuracy.reference_stable`, 상태 조회의 `uploads`. 서버는 0.1·0.2·0.3을 모두 받는다.

0.2(L-010)는 0.1에 더하기만 했다: 세션별 설정, 영상·사진에서 뽑은 프레임, `cancel`, 결과 파일, 서버 상태 조회. 0.1로 말하는 폰 페이지(`web/`)는 고치지 않아도 된다.

폰과 서버는 웹소켓 하나(`/ws`)로 주고받는다. 구현은 `protocol.py`(서버·시험용 폰)와 `web/app.js`(폰 페이지)다.

- **글 메시지**: JSON 객체 하나. `type`이 종류다. 모르는 `type`은 무시한다.
- **이진 메시지**(`frame`, `map`, `preview`, `refined`): `머리 길이(u32, 리틀 엔디언)` + `머리(JSON)` + `본문`.
- **시각**: 모두 밀리초. 폰이 적는 값은 폰 시계(`performance.now()`), 서버가 적는 값은 서버 시계(유닉스 시각, 뒤로 가지 않음)다. 환산은 서버의 `timing.py`가 한다.
- **자세**: 계약의 정준 규약 `patchwork-gl-c2w-v1`(WebXR이 주는 그대로). 폰은 투영 행렬을 그대로 보내고, 초점 거리 환산은 서버가 `contracts.conventions`로 한다.
- **버전**: 서버가 받는 버전 목록(`0.1`, `0.2`, `0.3`, `0.4`)에 `v`의 앞 두 자리가 있어야 접속된다.

## 폰 → 서버

| type | 언제 | 내용 |
|---|---|---|
| `hello` | 첫 메시지 | `protocol`, `v`, `token`(접속 열쇠), `device{id, model, platform, ua}`, `clock{t_ms, utc_ms}`, `pose_convention`, `capture{mode: gum·webxr·synthetic·upload, fps, long_side, quality, reference_space, source, pace}`, 선택: `options`(아래, 0.2). `device.platform`은 `ios`·`android`·`desktop`. 서버는 이 항목만, 정해진 형과 길이로 받아 적고 나머지는 버린다. 다시 이을 때는 `resume`(열쇠)만 더 보낸다 |
| `ping` | 연결 직후 8번, 이후 2초마다 | `t0` |
| `clock` | `pong`을 받은 직후 | `samples: [[t0, t1, t2, t3], ...]` |
| `frame`(이진) | 초당 2~5장 | 머리: `seq`(0부터, 보낸 것만 셈), `t_capture`, `t_capture_src`, `t_send`, `w`, `h`, `dropped`(폰이 건너뛴 수), 영상·사진이면 `t_media`(0.2), 선택: `pose{p[3], q[xyzw]}`, `projection[16]` 또는 `intrinsics{fx,fy,cx,cy}`, `gps{t_utc_ms, lat, lon, alt, h_acc, v_acc, speed, heading}`. 본문: JPEG |
| `shown` | 지도를 화면에 그린 뒤 | `map_id`, `t_recv`(메시지를 다 받은 때), `t_shown` |
| `preview_shown` | 잠정 점을 그린 뒤(L-008) | `preview_id`, `t_recv`, `t_shown` |
| `start` | 첫 `welcome` 직후 한 번(L-009) | `t_tap`(시작을 누름), `t_camera`(카메라 열림), `t_welcome`: 첫 점까지의 분해에 쓴다 |
| `stop` | 정지 | `last_seq` |
| `cancel` | 결과 없이 그만두기(0.2). `stop` 뒤에 보내도 된다 | 없음. 기다리던 사진을 버리고 정제·비교·결과 파일을 하지 않는다. 이미 돌고 있는 모델 호출 하나는 끝날 때까지 기다린다. `final.stopped_by`는 `cancel` |

`t_capture_src`: `captureTime`(브라우저가 준 카메라 촬영 시각), `page`(페이지가 프레임을 받은 때: 카메라 내부 지연이 빠진다), `xr_frame`(WebXR 프레임 시각), `synthetic`, `media`·`replay`(파일에서 뽑은 사진을 보내기로 한 때). 적힌 그대로 기록만 하고 계산에는 쓰지 않는다.

## 서버 → 폰

| type | 언제 | 내용 |
|---|---|---|
| `welcome` | 접속 수락 | `session_id`, `resume`(다시 이을 열쇠), `resumed`, `next_seq`, `t_server`, `method`, `preset`, `window`, `stride`, `resume_timeout_s`, `max_session_s`, 0.2: `options`(적용된 값), `settings{preset, window, stride, t2, preview, accuracy}`, `source`, `pace`, `max_ahead`, `ends_in_s`(서버가 꺼질 때까지, 모르면 null) |
| `pong` | `ping`마다 | `t0`, `t1`(받은 때), `t2`(답한 때) |
| `ack` | 프레임마다 | `seq`, `t_recv`, `result`: `ok`·`duplicate`·`late`·`size_changed`·`no_pose`·`too_small`·`bad_image`·`bad_time`·`closed`. 0.2: `backlog`(계산을 기다리는 사진 수) |
| `map`(이진) | 지도 갱신마다 | 아래 |
| `preview`(이진) | 서버를 `--preview`로 켰을 때, 미리보기 호출마다 | 아래(L-008). 모르는 페이지는 무시해도 된다 |
| `status` | 1초마다 | `received`, `released`, `lost`, `late`, `rejected`, `backlog`, `busy_ms`, `last_call_ms`, `failed_calls`, `tracking`: `waiting`·`ok`·`degraded`·`failed`, `load`(최근 창 5개의 부하율), `skipped_windows`, `behind_s`(기다리는 프레임, 초), `late_policy`, L-009: `late_cause`(`link` = 전송이 막혔거나 늦게 온 것을 따라잡는 중, `server` = 계산이 밀림, 없으면 빈 값), `refined`·`segments`(정제된 / 닫힌 구간 수), `after`(정지 뒤 하는 일: `map`·`accuracy`·`final`(0.4)·`material`(0.4)·`mesh`(0.3)·`save`), 0.4: `after_step`·`after_done`(그 일의 어느 단계이고 얼마나 됐는지 0~1. 모르면 null), 0.2: `taken`(계산에 들어간 사진 수. 진행률 = `taken` ÷ 전체), `pace` |
| `final` | 저장이 끝난 뒤. 끝난 세션의 `resume` 열쇠로 다시 접속해도 온다(`welcome` 없이) | `n_frames`, `n_keyframes`, `digest`, `total_ms`, `total_newest_frame_ms`(갱신마다 가장 새 프레임), `legs_ms`, `stopped_by`: `phone`·`limit_time`·`limit_frames`·`limit_bytes`·`limit_disk`·`no_frames`·`resume_timeout`·`server`·`cancel`, `error`, `lane`(`load`, `lane_load`, `skipped_windows`, `dropped_keyframes`, `dropped_late_frames`, `late_policy`), `accel`, L-009: `first_points`(첫 점까지의 분해), `t2`(정제 요약), `t2_t1_delay_ms`, `accuracy`(라이브와 배치의 **불일치**. 기준값과 비교한 정확도가 아니다), 0.2: `server_ms`(가장 새 프레임의 서버 구간), `options`, `input`(영상·사진일 때), `keyframes{seen, chosen, reasons, interval_median_s, updates}`, `result`(청했을 때), 0.3: `mesh`(청했을 때, 아래), 0.4: `final`·`material`(청했을 때, 아래) |
| `error` | 거절·잘못된 메시지 | `code`: `loading`·`busy`·`preparing`(앞 세션은 끝났고 worker를 다시 띄우는 중)·`too_many`(`retry_s`가 있으면 그 뒤 다시), `closing`·`token`·`resume`·`bad_hello`·`bad_options`(0.2, `field`와 `allowed`가 함께 온다)·`model`·`protocol`(끝), `message`(그 메시지만 버림) |
| `refined`(이진) | 서버를 T2로 켰을 때, 구간 정제가 끝날 때마다(L-009) | 아래. 다시 접속하면 처음부터 다시 보낸다 |

### `map` 메시지

머리: `map_id`, `update`(파이프라인 갱신 번호), `covers`(이 메시지까지 받으면 다 보이는 갱신), `reset`(참이면 폰의 지도를 비우고 시작), `more`(같은 갱신의 점이 더 온다), `voxel`, `n`, `n_removed`, `n_total`, `origin[3]`, `step[3]`, `cams`(새 카메라: `[frame_id, x, y, z, qx, qy, qz, qw]`), `tracking`, `t_ready`, `t_send`.

본문(이 순서): 지울 번호 `u32 × n_removed`, 번호 `u32 × n`, 위치 `u16 × 3n`(값 = `origin + 정수 × step`), 색 `u8 × 3n`, 신뢰도 `u8 × n`(255 = 1). **점 하나에 14바이트**다.

- 처음 보이는 점과, 위치가 복셀의 1/4 넘게 움직였거나 신뢰도가 0.1 이상, 색이 16 이상 바뀐 점만 보낸다.
- 한 메시지는 최대 4만 점(560 KB). 넘으면 나눠 보낸다.
- 폰이 앞의 것을 그렸다고 알린 뒤(또는 3초 뒤)에 다음 것을 보낸다. 그 사이 갱신이 여러 번이면 마지막 상태와의 차이만 간다.
- 지도 복셀이 커지거나(메모리 상한) 다시 접속하면 `reset`으로 전부 다시 보낸다.
- 위치 좌표의 축척과 방향은 첫 창의 모델 세계다. 미터가 아니다.

**작은 형식**(`fmt: "compact"`, L-008, `--send-format compact`): 점 하나에 9바이트. 머리에 `n_new`, `first_id`가 더 있다. 앞의 `n_new`개는 새 점이고 번호는 `first_id`부터 차례다. 본문: 지울 번호 `u32 × n_removed`, 바뀐 점의 번호 `u32 × (n − n_new)`, 위치 `u16 × 3n`, 색 `u16 × n`(5-6-5비트), 신뢰도 `u8 × n`.

### `preview` 메시지 (L-008)

아직 창이 확정하지 않은 키프레임의 **잠정** 점 전부. 올 때마다 폰의 잠정 점을 통째로 바꾼다.

머리: `preview_id`, `state: "provisional"`, `frames`(`[[frame_id, 점 수], ...]`), `n`, `origin[3]`, `step[3]`, `cams`, `t_send`. 본문: 위치 `u16 × 3n`, 색 `u8 × 3n`, 신뢰도 `u8 × n`(점당 10바이트, `frames` 순서, 최대 약 1만 2천 점).

- `more`가 거짓인 `map`을 받으면 번호가 `tracking.newest_frame` 이하인 프레임의 잠정 점을 지운다(확정됐거나 건너뛴 것).
- 창이 실패하면 서버가 빈 `preview`를 보내 잠정 점을 지운다.
- `map`과 따로 간다. 폰이 앞의 잠정 점을 그렸다고 알린 뒤(또는 3초 뒤)에 다음 것을 보낸다.

첫 창보다 먼저 온 `preview`(`--preview-first`, L-009)는 지도 좌표가 아니라 그 작은 호출 자신의 좌표다. 첫 `map`이 오면 지워진다. 지도가 아직 없으면 페이지는 `cams`로 시점을 잡는다.

### `refined` 메시지 (L-009)

구간 하나의 정제본을 **점으로** 보낸다. 페이지는 스플랫을 그리지 않는다. 점은 불투명도 0.5를 넘는 스플랫의 중심과 기본 색이고, 고르게 솎아 최대 8천 개다.

머리: `segment`, `frame_range[2]`, `n_frames`, `n_splats`(솎기 전), `steps`, `t2_latency_s`(구간이 닫힌 뒤 준비될 때까지), `format: "points"`, `n`, `origin[3]`, `step[3]`. 본문: 위치 `u16 × 3n`, 색 `u8 × 3n`(점당 9바이트). 좌표는 `map`과 같다. 페이지는 지도 점 위에 초록빛으로 겹쳐 그린다. 지도 점은 지우지 않는다.

## 세션별 설정 (0.2)

`hello.options`에 원하는 것만 적는다. 빠진 것은 서버를 켤 때의 값이다.

| 항목 | 값 | 서버가 거절하는 때 |
|---|---|---|
| `preset` | `preview`(10/2)·`balanced`(15/7)·`precise`(20/9) | 서버의 `--session-presets`에 없는 이름 |
| `refine` | `true`·`false` | 정제 없이 켠 서버에 `true` |
| `compare` | `true`·`false` | 비교 없이 켠 서버에 `true` |
| `result` | `true`·`false`(기본. `mesh`를 켜면 `true`) | 없음 |
| `mesh` (0.3) | `off`(기본)·`surface`(표면 그대로)·`print`(표면 + 프린트용) | `--no-mesh`로 켠 서버, `result: false`와 함께 켰을 때 |
| `final` (0.4) | `true`·`false`(기본): 끝난 뒤 정밀 재계산 | `--no-final`로 켠 서버, `result: false`와 함께 켰을 때 |
| `material` (0.4) | `true`·`false`(기본): 메시 재료 파일도 받기 | 〃 |
| `mesh_options` (0.4) | 객체. 아래 표. `{}`도 된다(모두 기본값). `mesh`를 켰을 때만 | 〃, 모르는 항목, 범위 밖의 값(`field`가 `mesh_options.<항목>`) |
| `mesh_mm` (0.3) | 가장 긴 변의 길이, mm. 20~500, 기본 100 | 범위 밖 |

모르는 항목이나 값은 무시하지 않고 거절한다: `{"type": "error", "code": "bad_options", "field": "preset", "allowed": ["preview", "balanced"], "message": …, "retry_s": null}`. 세션은 생기지 않는다. 고를 수 있는 값은 `GET /api/server`의 `choices`에 있다.

## 영상과 사진 묶음 (0.2)

`capture.source`: `camera`(기본)·`video`·`images`. `capture.mode`가 `upload`이고 `source`가 없으면 `video`로 본다. `capture.pace`: `real`(찍은 속도 그대로)·`max`(되는 대로 빨리). 사진 묶음은 `max`뿐이고 카메라는 `real`뿐이다.

- `t_media` = 영상 안의 시각(ms, 늘어나기만 한다). 키프레임 고르기와 부하율은 이 시각으로 한다. `max`에서는 꼭 있어야 하고, `real`에서 없으면 `t_capture`의 흐름을 영상의 시각으로 본다.
- `t_capture`는 여전히 페이지 시계다. `real`: 그 사진이 화면에 나왔을 때(= 재생을 시작한 때 + `t_media`). `max`: 보내기로 한 때. 브라우저가 사진을 제때 뽑지 못해 영상 시계를 멈췄다면 `real`의 `t_capture`에 그때까지 멈춘 시간도 더한다. 그때 `speed_x`는 1보다 작다.
- 늦은 프레임 정책은 서버 설정과 상관없이 `wait`다. 모든 사진을 계산한다.

| | `real` | `max` |
|---|---|---|
| 보내는 때 | `t_media`에 맞춰 | 바로. `backlog` + 답을 못 받은 사진이 `max_ahead`(30)를 넘으면 잠시 멈춘다(권고. 넘겨 보내도 잃는 사진은 없다) |
| `total_ms`, `legs_ms`, `first_points` 등 | 카메라와 같은 뜻. 카메라 안의 지연만 빠진다(`t_capture_src: page`와 같음) | **`null`**. 미리 보낸 사진이 기다린 시간이 섞여 지연이 아니다. 서버 기록에는 `queued_ms`로 남는다 |
| `lane.load` | 부하율 | "실제 속도로 찍었다면"의 부하율 |
| `late_cause` | 같음 | 언제나 `null` |
| 정지 뒤 정제 | 최대 30초 | 처음부터 끝까지가 영상 길이를 넘지 않는 만큼까지 |

`final.input` = `{source, pace, media_s, wall_s, speed_x}`. `speed_x`는 영상 길이 ÷ 걸린 시간(첫 사진 도착 → 마지막 지도. 정제와 비교는 들어 있지 않다).

사진 묶음: 크기가 첫 장과 다르면 버리므로(`size_changed`) 페이지가 같은 크기로 맞춘다. `t_media`를 2,500 ms 간격으로 주면 모든 사진이 쓰인다(`preview`는 2.0초, `balanced`·`precise`는 2.4초가 지나면 무조건 키프레임으로 뽑는다).

## 결과 파일 (0.2)

`options.result: true`로 시작한 세션의 `final.result`:

```json
{"id": "…", "path": "/api/results/…/", "part_bytes": 1048576, "expires_s": 600.0, "bytes": 2300000,
 "files": [{"name": "numbers.json", "bytes": 41000, "parts": 1, "sha256": "…"}, {"name": "map.ply", "bytes": 2100000, "parts": 3, "sha256": "…"}]}
```

- `GET <path><name>?part=0`부터 `parts - 1`까지 받아 이어 붙인다. `part`를 빼면 통째로 온다. `GET <path>`는 이 목록을 다시 준다. 끊긴 조각만 다시 받으면 된다.
- `map.ply`(모든 점. 위치, 색, `confidence`, `views`), `map_shown.ply`(0.3. 화면에 보이는 점만: `numbers.json`의 `settings.conf_min`·`min_views`로 거른 것. 열은 같다), `refined.ply`(정제된 스플랫의 중심과 색, `segment`. 정제된 구간이 있을 때만), `numbers.json`(`final`의 수치, 설정, 카메라 자세). **사진은 없다.** 단위는 첫 창의 모델 세계이며 **미터가 아니다**.
- 시험 모델(`stand_in`)이 만든 PLY는 머리글 `comment`에 `STAND-IN: MADE-UP SCENE`이라고 적힌다(0.3).
- 위 파일은 모두 합쳐 최대 32 MiB(메시는 따로 40 MiB). 넘을 것 같으면 점을 고르게 솎고 `every_kth_point`에 적는다.
- 서버의 메모리에만 최근 세션 2개까지, 끝난 뒤 10분 동안 있다. 업로드하지 않는다. 메시만 계산하는 동안 작업 폴더에 있다가 `final` 전에 지워진다. 지난 뒤에는 404. 만들지 못하면 `{"id": null, "why": …}`.

### 메시 (0.3)

`options.mesh`를 켠 세션에서만, 정지 뒤 정제와 비교가 끝나면 키프레임별 깊이로 표면을 만든다(`status.after: "mesh"`). 최대 60초(`limits.mesh_s`)이고, 넘으면 포기하고 이유를 적는다. 다른 결과는 그대로 온다. 라이브 지도와 `digest`는 메시를 켜도 같다.

| 파일 | 있는 때 | 내용 |
|---|---|---|
| `mesh.json` | 메시가 만들어졌을 때 | 두 판의 상태, `watertight`, `triangles`, `boundary_edges`, `nonmanifold_edges`, `pieces`, `volume_mm3`, `box_mm`, `mm_per_model_unit`, `map_to_file`(지도 좌표 → 파일 좌표 4×4), `up`, `files`, `left_out` |
| `model.obj`, `model.mtl`, `model_texture.png` | 〃 | 표면 그대로: 열린 표면, 보기용. 그대로는 프린트할 수 없다 |
| `model_obj.zip`, `model.stl` | 〃 | 위 셋을 묶은 것, 색 없는 STL |
| `model_print_obj.zip`, `model_print.stl` | `print`이고 닫힌 덩어리가 됐을 때 | 프린트용: 벽 두께 2 mm, 작은 구멍 메움, 바닥판. OBJ + MTL + 텍스처는 zip 안에만 있다 |

- 단위는 **mm**이고 z가 위다. 가장 긴 변을 `mesh_mm`에 맞췄다. **실제 크기는 모른다.** 위쪽은 카메라 자세와 넓은 수평면에서 **추정**한 것이다.
- 텍스처는 꼭짓점 색에서 구운 것이고 원본 사진이 아니다. 다만 **장면의 겉모습이 담긴다**. OBJ의 `v` 줄에도 색(0~1)이 있다.
- 프린트용이 안 되면 `mesh.json`의 `print.status: "FAILED"`와 `why`가 있고 파일은 없다. 검사는 다양체와 닫힘까지다. 자기 교차, 처마(overhang), 프린터의 최소 두께는 보지 않는다.
- 40 MiB(`limits.mesh_bytes`)를 넘으면 zip과 겹치는 낱개 파일부터 빼고 `left_out`에 적는다.
- `welcome.options`와 `final.options`에 `mesh`·`mesh_mm`은 켰을 때만 있다.
- `final.mesh`: `{"mode": "print", "status": "OK", "surface": {"status", "watertight", "triangles", "mm_per_model_unit"}, "print": {…, "wall_mm"}, "size_mm", "bytes", "left_out", "seconds"}` 또는 `{"mode", "status": "FAILED", "why", "seconds"}`.

### 정밀 재계산과 사진을 입힌 메시 (0.4)

`final`, `material`, `mesh_options` 가운데 하나라도 청한 세션은 정지 뒤에 이렇게 간다: (청했으면 비교) → `final`: 같은 모델로 전체를 다시 계산하고 깊이 지도끼리 맞춤 → `material`: 재료 묶음 → `mesh`: 점 지도와 메시(다른 프로세스, CPU). `mesh`만 청하면 0.3의 길(꼭짓점 색, 8만 면)로 간다.

| 파일 | 있는 때 | 내용 |
|---|---|---|
| `map_final.ply` | `final` | 정밀 재계산의 점 지도를 `mesh_options.clean`(기본 `medium`)으로 정리한 것. 열은 `map.ply`와 같고 좌표도 라이브 지도와 같은 세계다 |
| `material.pwm` | `material` | 메시 재료(형식: `live/material.py`). **사진이 들어 있다** |
| `model.glb` | `mesh` | 사진을 입힌 표면, glTF 2.0 하나의 파일. y가 위, 단위는 미터(**추정**) 또는 모르면 모델 단위(`asset.extras.unit`) |
| `model_obj.zip` | `mesh` | 같은 표면의 OBJ + MTL + JPEG(mm, z가 위, 가장 긴 변 = `mesh_mm`) |
| `model_print.stl`, `model_print_obj.zip` | `mesh: "print"`이고 닫힌 덩어리가 됐을 때 | 0.3과 같은 방식의 프린트용 |
| `mesh.json` | `mesh` | `schema: "live-mesh/0.2"`. 0.3의 항목에 `options`, `real_size{metres_per_unit, from, box_m, file_scale}`, `glb{unit, map_to_glb}`, `texture`, `clean`, `flat_planes`, `print.wall_cm`이 더 있다 |

낱개 `model.obj`·`model.mtl`·`model_texture.png`·`model.stl`은 이 길에서는 나오지 않는다.

`mesh_options`(모두 선택. `POST /api/remake`의 `options`도 같고, 거기서는 `print`(기본 false)와 `size_mm`(기본 100)도 적는다):

| 항목 | 값 | 기본 |
|---|---|---|
| `quality` | `draft`(6만 면)·`standard`(30만)·`fine`(80만) | `standard` |
| `clean` | `off`·`light`·`medium`·`strong` | `medium` |
| `texture` | `0`(꼭짓점 색)·`1024`·`2048`·`4096`·`8192` | `4096` |
| `flat` | 큰 벽과 바닥을 평면으로 | `true` |
| `wall_cm` | 프린트용 벽의 **실제** 두께, 1~100. 실제 크기를 모르면 2 mm로 한다 | `10` |
| `metres_per_unit` | 잰 값이 있을 때: 지도 단위 1이 몇 미터인가 | `null`(모델의 추정) |
| `poses` | `final`·`live` | `final` |
| `ceiling`, `cut_height_m`, `regions` | 자리만 있다(3·4단계). 기본이 아닌 값은 거절한다 | `"keep"`, `null`, `[]` |

- `final.final`: `status`, `used`(`final`·`live`: 결과에 쓴 자세), `why`, `steady`(모델이 같은 사진에 같은 답을 내는가. 못 재면 null), `harmony{live, calls, settled}`(깊이 지도끼리 맞는 비율 0~1. **정확도가 아니다**), `calls`, `settle`, `frames_left_out`, `metres_per_unit`(추정), `seconds`, `total_s`. 모델이 흔들리면 라이브 자세를 쓰고 `used: "live"`로 알린다. 실패하면 `{"status": "FAILED", "why"}`이고 메시는 라이브 깊이로 만든다.
- `final.material`: `{"status", "file", "bytes", "n_frames", "photo", "parts"}` 또는 `{"status": "FAILED", "why"}`.
- `status.after_step`: `final`일 때 `calls`·`settle`, `mesh`일 때 `read`·`clean`·`fuse`·`simplify`·`photos`·`texture`·`print`·`write`. `after_done`은 `final`에서는 그 단계 안의 비율, `mesh`에서는 전체의 비율이다.
- 상한: `limits.final_s`(180초), `remake_s`(420초), `material_bytes`(48 MiB), `remake_bytes`(120 MiB). 넘으면 그 부분만 `FAILED`이고 나머지는 온다.
- 텍스처와 재료는 사진 조각과 사진이다. 사진처럼 다룬다. 서버는 메모리에만 두고 업로드하지 않는다.

### 비교의 기준을 믿을 수 있는가 (0.3)

`final.accuracy.reference_stable`: 배치를 절반의 사진으로 한 번 더 계산해 자기와 견준 값이 경로의 0.5 %, 장면의 5 %, 회전 2° 이하일 때만 `true`. `false`면 넘은 항목이 `reference_check.over`에 있다. 재지 못했으면 `null`. 한계값은 정한 것이고 잰 것이 아니다. `repeat.rotation_deg`(`median`, `p90`, `max`, `n_over_30`)와 `repeat.rows`는 몇 장만 튄 것인지 전체가 어긋난 것인지 보여 준다.

## HTTP 주소 (0.2)

`/healthz`는 전과 같다(열쇠 없이). `/api/…`는 `Authorization: Bearer <열쇠>`가 필요하다. 열쇠를 주소에 넣지 않는다. 없거나 틀리면 401, 1분에 10번 틀리면 429이고 이 횟수는 웹소켓과 함께 센다. 다른 주소의 페이지에는 열지 않는다(CORS 없음). 예외는 서버를 켤 때 `LIVE_ORIGINS`(F-005, `live.net.serve`)나 `LIVE_ENTRANCE`(S-001)로 적은 주소뿐이고, 그 페이지도 열쇠가 필요하다. 웹소켓은 전부터 어느 주소의 페이지든 열쇠만으로 받는다.

`GET /api/server`:

| 항목 | 뜻 |
|---|---|
| `state` | `preparing`·`ready`·`busy`·`closing`·`error` |
| `started_at`, `ends_at`, `now` | 유닉스 초. `ends_at`은 모르면 `null` |
| `up_s`, `left_s` | 켜진 뒤 지난 시간, 남은 시간 |
| `idle_s` | 마지막 세션이 끝난 뒤 지난 시간. 세션 중에는 0. **상태 조회와 페이지 열기는 세지 않는다** |
| `price_per_h`, `spent_usd` | 달러. **추정**(단가 × 켜진 시간)이며 청구액이 아니다. 모르면 `null` |
| `settings` | `preset`, `window`, `stride`, `t2`, `preview`, `accuracy`, 0.3: `conf_min`, `min_views`(화면에 보이는 점의 기준. `welcome.settings`에도 있다) |
| `choices`, `limits` | 세션이 고를 수 있는 값, 상한 |
| `session` | 없으면 `null`. `running_s`, `received`, `taken`, `stopped`, `after`, `preset`, `source` |
| `uploads` (0.3) | 세션이 끝난 뒤 이 서버 밖(비공개 Hugging Face 저장소)에 남는 것: `none`·`metrics`(수치만)·`maps`(수치와 점 지도). 사진과 메시는 언제나 남지 않는다. 지금 서버는 `none` 아니면 `maps`다 |
| `v`, `accepts`, `commit`, `instance`, `method`, `stand_in` | 버전과 커밋. `stand_in`이 참이면 3D가 가짜(합성 건물) |

`POST /api/remake` (0.4, L-012): 재료와 설정으로 메시만 다시 만든다. 모델도 GPU도 쓰지 않으므로 CPU 서버에서도 된다.

- 본문은 이진 메시지 하나(`u32` 머리 길이 + 머리 JSON + 본문): 머리 `{"type": "remake", "options": {…}}`, 본문은 `material.pwm` 그대로. `Content-Length` 필수.
- 답 `202 {"id", "state": "running", "step", "done"}`. 거절: 400(`bad_options`는 `field`·`allowed`와 함께, `body`), 409 `busy`(세션이나 다른 작업이 진행 중), 413 `too_large`, 503 `closing`·`disk`.
- `GET /api/remake/<id>` → `{"id", "state": running·done·failed, "step", "done"(0~1), "why", "seconds", "mesh", "result"}`. `result`는 `final.result`와 같은 모양이고 파일도 같은 주소(`/api/results/…`)에서 받는다. `DELETE /api/remake/<id>`: 그만두기(돌고 있으면 몇 초 안에 끝난다).
- 작업은 한 번에 하나, 마지막 것만 물을 수 있다. 재료는 만드는 동안만 디스크에 있다. 같은 재료와 같은 설정이면 같은 파일이 나온다.
- `GET /api/server`: `choices.final`·`material`·`mesh_options`, `limits.remake_s`·`material_bytes` 등, `remake`(진행 중이면 `{step, done}`).

`/app/`은 `live/app/`의 화면을 내보낸다(이 폴더가 있을 때만). `/app`은 `/app/`으로 넘긴다.

## 순서와 손실

웹소켓은 한 연결 안에서 순서를 지키므로, 빠지거나 뒤바뀌는 일은 연결이 끊길 때 생긴다.

- 서버는 `seq` 순서대로만 파이프라인에 넘긴다. 빈 번호가 있으면 0.4초 기다리고, 그래도 없으면 잃은 것으로 친다. 그 뒤에 온 프레임은 `late`로 버린다.
- 폰은 `ack`를 받지 못한 프레임을 갖고 있다가, 다시 이으면 그것부터 보낸다. 서버는 중복을 버린다.
- 연결이 끊겨도 세션은 30초 남는다. 그 안에 다시 잇지 못하면 받은 데까지로 끝내고 저장한다. 폰이 15초 동안 조용하면 끊긴 것으로 본다.
- 회선이 느리면 폰이 덜 보낸다. 답을 받지 못한 프레임이 1.5초치를 넘으면 새 프레임을 건너뛴다(`dropped`).

## 대역폭 (추정)

JPEG 크기는 화소당 1.2비트로 **가정**했다(품질 75, 세로 4:3). 실제 사진은 장면에 따라 이 값의 절반에서 두 배까지 갈 수 있다. 폰에서 잰 값이 아니다.

| 긴 변 | 한 장 | 2 fps(기본) | 3 fps | 5 fps |
|---|---|---|---|---|
| 518 px | 약 30 KB | 0.5 Mbit/s | 0.7 | 1.2 |
| 640 px(기본) | 약 46 KB | 0.7 | 1.1 | 1.8 |
| 960 px | 약 104 KB | 1.7 | 2.5 | 4.1 |

모델 입력이 긴 변 518 px이므로 640 px보다 크게 보내도 지금은 정확도 이득을 기대하기 어렵다(추정). 내려오는 지도는 갱신 한 번에 5천~1만 점이면 70~150 KB, 2.5초마다면 0.2~0.5 Mbit/s다(합성 장면에서 잰 크기). 상한 4만 점이면 약 1.8 Mbit/s다.

## Space 방식에서 더해지는 것 (S-001)

규약의 버전은 0.3 그대로다. `live.net.space`로 켠 서버에만 있고 다른 서버의 답은 전과 같다.

- `/healthz`에 `space`: `entrance`(입구) 또는 `engine`(GPU). `/api/server`에 `gpu_switch`(이 서버에서 GPU를 켜고 끌 수 있는가. 모든 서버가 답한다).
- `GET /api/gpu`(입구만, 접속 열쇠 필요): `state` = `off`·`sleeping`·`asked`·`building`·`starting`·`on`·`error`·`unknown`, `stage`(Hub의 원래 말), `billed`(지금 과금 중인가. 모르면 null), `billed_s`·`spent_usd`(입구가 본 시간으로 어림), `price_per_h`, `idle_min`, `max_min`, `url`, `can_switch`, `message`. **조회는 아무것도 켜지 않는다.**
- `POST /api/gpu`(JSON): `{"action": "on", "confirm": true}` 또는 `{"action": "off"}`. `confirm`이 `true`가 아니면 400. 실패: 409(장비가 정한 것과 다름), 502(Hub가 거절·무응답), 503(토큰 없음).
- GPU 서버는 `LIVE_ENTRANCE`로 정한 주소의 화면에만 답을 읽게 한다(CORS). 화면은 GPU 주소에 닿기 전에 매번 입구에 상태를 물어, 켜져 있을 때만 닿는다(잠든 Space를 깨우지 않으려고).
