# 전송 프로토콜 `patchwork-live-net` 0.1

폰과 서버는 웹소켓 하나(`/ws`)로 주고받는다. 구현은 `protocol.py`(서버·시험용 폰)와 `web/app.js`(폰 페이지)다.

- **글 메시지**: JSON 객체 하나. `type`이 종류다. 모르는 `type`은 무시한다.
- **이진 메시지**(`frame`, `map`, `preview`, `refined`): `머리 길이(u32, 리틀 엔디언)` + `머리(JSON)` + `본문`.
- **시각**: 모두 밀리초. 폰이 적는 값은 폰 시계(`performance.now()`), 서버가 적는 값은 서버 시계(유닉스 시각, 뒤로 가지 않음)다. 환산은 서버의 `timing.py`가 한다.
- **자세**: 계약의 정준 규약 `patchwork-gl-c2w-v1`(WebXR이 주는 그대로). 폰은 투영 행렬을 그대로 보내고, 초점 거리 환산은 서버가 `contracts.conventions`로 한다.
- **버전**: `v`의 앞 두 자리가 같아야 접속된다(0.x에서는 둘째 자리가 바뀌면 호환되지 않는다).

## 폰 → 서버

| type | 언제 | 내용 |
|---|---|---|
| `hello` | 첫 메시지 | `protocol`, `v`, `token`(접속 열쇠), `device{id, model, platform, ua}`, `clock{t_ms, utc_ms}`, `pose_convention`, `capture{mode: gum·webxr·synthetic, fps, long_side, quality, reference_space}`. 서버는 이 항목만, 정해진 형과 길이로 받아 적고 나머지는 버린다. 다시 이을 때는 `resume`(열쇠)만 더 보낸다 |
| `ping` | 연결 직후 8번, 이후 2초마다 | `t0` |
| `clock` | `pong`을 받은 직후 | `samples: [[t0, t1, t2, t3], ...]` |
| `frame`(이진) | 초당 2~5장 | 머리: `seq`(0부터, 보낸 것만 셈), `t_capture`, `t_capture_src`, `t_send`, `w`, `h`, `dropped`(폰이 건너뛴 수), 선택: `pose{p[3], q[xyzw]}`, `projection[16]` 또는 `intrinsics{fx,fy,cx,cy}`, `gps{t_utc_ms, lat, lon, alt, h_acc, v_acc, speed, heading}`. 본문: JPEG |
| `shown` | 지도를 화면에 그린 뒤 | `map_id`, `t_recv`(메시지를 다 받은 때), `t_shown` |
| `preview_shown` | 잠정 점을 그린 뒤(L-008) | `preview_id`, `t_recv`, `t_shown` |
| `start` | 첫 `welcome` 직후 한 번(L-009) | `t_tap`(시작을 누름), `t_camera`(카메라 열림), `t_welcome`: 첫 점까지의 분해에 쓴다 |
| `stop` | 정지 | `last_seq` |

`t_capture_src`: `captureTime`(브라우저가 준 카메라 촬영 시각), `page`(페이지가 프레임을 받은 때: 카메라 내부 지연이 빠진다), `xr_frame`(WebXR 프레임 시각), `synthetic`.

## 서버 → 폰

| type | 언제 | 내용 |
|---|---|---|
| `welcome` | 접속 수락 | `session_id`, `resume`(다시 이을 열쇠), `resumed`, `next_seq`, `t_server`, `method`, `preset`, `window`, `stride`, `resume_timeout_s`, `max_session_s` |
| `pong` | `ping`마다 | `t0`, `t1`(받은 때), `t2`(답한 때) |
| `ack` | 프레임마다 | `seq`, `t_recv`, `result`: `ok`·`duplicate`·`late`·`size_changed`·`no_pose`·`too_small`·`bad_image`·`bad_time`·`closed` |
| `map`(이진) | 지도 갱신마다 | 아래 |
| `preview`(이진) | 서버를 `--preview`로 켰을 때, 미리보기 호출마다 | 아래(L-008). 모르는 페이지는 무시해도 된다 |
| `status` | 1초마다 | `received`, `released`, `lost`, `late`, `rejected`, `backlog`, `busy_ms`, `last_call_ms`, `failed_calls`, `tracking`: `waiting`·`ok`·`degraded`·`failed`, `load`(최근 창 5개의 부하율), `skipped_windows`, `behind_s`(기다리는 프레임, 초), `late_policy`, L-009: `late_cause`(`link` = 전송이 막혔거나 늦게 온 것을 따라잡는 중, `server` = 계산이 밀림, 없으면 빈 값), `refined`·`segments`(정제된 / 닫힌 구간 수), `after`(정지 뒤 하는 일: `map`·`accuracy`·`save`) |
| `final` | 저장이 끝난 뒤. 끝난 세션의 `resume` 열쇠로 다시 접속해도 온다(`welcome` 없이) | `n_frames`, `n_keyframes`, `digest`, `total_ms`, `total_newest_frame_ms`(갱신마다 가장 새 프레임), `legs_ms`, `stopped_by`: `phone`·`limit_time`·`limit_frames`·`limit_bytes`·`limit_disk`·`no_frames`·`resume_timeout`·`server`, `error`, `lane`(`load`, `lane_load`, `skipped_windows`, `dropped_keyframes`, `dropped_late_frames`, `late_policy`), `accel`, L-009: `first_points`(첫 점까지의 분해), `t2`(정제 요약), `t2_t1_delay_ms`, `accuracy`(라이브와 배치의 **불일치**. 기준값과 비교한 정확도가 아니다) |
| `error` | 거절·잘못된 메시지 | `code`: `loading`·`busy`·`preparing`(앞 세션은 끝났고 worker를 다시 띄우는 중)·`too_many`(`retry_s`가 있으면 그 뒤 다시), `closing`·`token`·`resume`·`bad_hello`·`model`·`protocol`(끝), `message`(그 메시지만 버림) |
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
