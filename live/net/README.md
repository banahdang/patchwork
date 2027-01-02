# live/net — 실제 카메라 연결 (L4의 v0, 카드 L-006, L-007)

폰이 카메라 프레임을 보내면 서버가 기존 실시간 파이프라인을 돌리고, 늘어난 지도를 폰 화면으로 돌려준다. 구간마다 걸린 시간을 따로 잰다.

**아직 하지 않은 것**: 실제 폰, 실제 GPU 서버, 실제 무선망, 실제 cloudflared 터널에서는 한 번도 돌리지 않았다. 시험은 한 컴퓨터 안에서 가짜 폰(파이썬)과 헤드리스 크롬(가짜 카메라), 합성 방법 `SYN-PTS`로 했다. `SYN-PTS`의 지도는 카메라 영상이 아니라 **합성 장면의 정답**에서 나온다. 그래서 이 시험은 전송 경로를 확인할 뿐 복원 품질은 보여 주지 않는다.

## 1. 구조

```
폰 web/app.js ──frame(JPEG+시각)──▶ server.py ─▶ NetworkSource(source.py) ─▶ run_live(on_update로 지켜봄)
  │  ▲                               │   └▶ SessionRecorder(recorder.py): 쓰기 전에 넘기지 않는다          │
  │  └────── map(바뀐 점) ◀── DeltaEncoder(protocol.py) ◀──────────── 지도 갱신 ◀─────────────────────────┘
  └─ ping·shown ─▶ ClockSync·LatencyLog(timing.py) ─▶ net/latency.json (live-net/0.1)
```

| 파일 | 하는 일 |
|---|---|
| `../mesh.py`, `../mesh_files.py` | 결과로 받는 메시와 OBJ·MTL·STL 파일(L-011) |
| `../final.py`, `../material.py`, `../remake.py` | 끝난 뒤 정밀 재계산, 메시 재료 묶음, 재료에서 메시 다시 만들기(L-012. 설명은 `live/README.md`) |
| `protocol.py`, `PROTOCOL.md` | 메시지 형식과 검사, 지도 차이 계산 |
| `ws.py` | 웹소켓(RFC 6455의 필요한 부분). 표준 라이브러리와 numpy만 쓴다. HTTP와 같은 포트 |
| `timing.py` | 시계 차이 추정, 프레임별 지연 구간 |
| `source.py` | `NetworkSource`(라이브), `RecordedSource`(녹화한 세션을 도착 시각까지 그대로) |
| `recorder.py` | 세션 폴더 쓰기 |
| `result.py` | 세션 끝의 결과 파일(PLY, 수치). 메모리에만 둔다(L-010) |
| `observe.py` | 창 호출의 시작과 끝, 지도 갱신(`run_live(on_update=...)`)을 서버에 알려 준다 |
| `server.py` | 서버(페이지 + 웹소켓 + 파이프라인). 동시 세션 1개, 모델은 시작할 때 한 번 적재 |
| `serve.py` | 빌린 컴퓨터에서 서버를 띄우는 전체 순서: 모델, 터널, 자기 점검, 세션별 수치, 종료 (아래 3절) |
| `replay.py` | 녹화한 세션을 다시 돌려 라이브와 결과를 비교 |
| `web/` | 폰 페이지. `app.js`(getUserMedia·지도·상태), `xr.js`(WebXR) |
| `sim.py`, `fake_phone.py`, `bench.py` | 나쁜 회선 모형, 가짜 폰, 지연 분해 예시 |

## 2. 실행

```bash
# 이 컴퓨터에서 (합성, GPU 없음). 데스크톱 크롬으로 열면 웹캠으로 전 과정이 돈다
python3 -c "from recon.eval import synth_scene; print(synth_scene.build('/tmp/pw_syn', duration_s=30)['truth'])"
python3 -m live.net.server --out /tmp/pw_net --truth /tmp/pw_syn/truth/20261207_iph13mini_001.npz      # http://127.0.0.1:8000/

# GPU 서버 (ff 환경 설치 뒤, 앞에 HTTPS 터널. 아직 돌려 보지 않음)
python3 -m live.net.server --out <폴더> --method FF-MA --runner resident --device cuda --port 8000 --behind-proxy

# 배포한 서버를 폰보다 먼저 확인
python3 -m live.net.fake_phone --url "https://<주소>/#t=<열쇠>" --session <계약 세션 폴더> --limit 60
# 녹화 재생, 지연 분해 예시, 시험
python3 -m live.net.replay <폴더>/zz-misc/<세션>
python3 -m live.net.bench --out /tmp/bench.json
python3 -m pytest -q live/tests/test_net_units.py live/tests/test_net_e2e.py live/tests/test_net_browser.py
```

- `SYN-PTS`는 프레임 번호로 정답을 찾는다. `live.net.server`를 직접 띄우면 합성 장면의 장수(30초면 120장)를 넘길 때 창 계산이 실패한다. `serve.py`는 정답을 앞뒤로 되풀이해 2,000장까지 늘려 둔다.
- 기본 설정: 프리셋 `preview`(창 10 / 보폭 2, 가속 `fast`), 첫 지도는 키프레임 3장에서. 늦은 프레임 정책은 어디서나 `wait`가 기본이다(L-009. L-008 2회차의 `serve`는 `drop`이었다). `drop`은 창이 밀리면 가장 새 키프레임으로 건너뛰되, 전송이 막혔다 몰려온 것은 버리지 않는다.
- 접속 열쇠: 밖에서 닿는 주소로 띄우거나 `--behind-proxy`를 주면 무작위 열쇠가 주소 뒤(`#t=...`)에 붙는다(예전 `#k=`도 읽는다). `#` 뒤는 HTTP 요청에 실리지 않아 중간 기록에 남지 않는다. 열쇠가 있는 사람은 누구나 접속하므로 주소를 공개된 곳에 올리지 않는다.

## 3. HTTPS

폰 브라우저는 **보안 컨텍스트**(https, 또는 그 기기 자신의 localhost)에서만 카메라를 준다. `http://192.168.x.x`로는 카메라가 열리지 않는다.

| 방식 | 방법 |
|---|---|
| 터널 | 서버는 localhost에 띄우고 `cloudflared tunnel --url http://localhost:8000`. 인증서는 터널이 맡는다. `--behind-proxy`를 쓴다 |
| 플랫폼 주소 | Hugging Face처럼 https 주소를 주는 곳. `--host 0.0.0.0` |
| 직접 | 도메인 인증서를 `--cert`, `--key`로. 자체 서명 인증서는 아이폰이 웹소켓을 막을 수 있어 권하지 않는다 |

### Hugging Face 작업으로 띄우기 (`STAGE=serve`)

`tools/open_data/hf_job_entry.sh`가 환경을 준비하고 `serve.py`를 돌린다. 작업 로그에서 정해진 낱말로 시작하는 줄을 읽는다.

| 줄 | 뜻 |
|---|---|
| `TUNNEL_URL=` | 터널 주소(열쇠 없음). 아직 점검 전 |
| `PHONE_URL=` | 폰에서 열 주소(열쇠 포함). `SELFCHECK=ok` 뒤에만 나온다. 터널이 죽으면 새 주소가 다시 나온다 |
| `SELFCHECK=ok` / `fail(단계: 이유)` | 작업 안에서 가짜 폰이 공개 주소(wss)로 짧은 세션을 끝까지 돌린 결과 |
| `ACCEL=` `SETTINGS=` | 켜진 가속(`on(...)`) 또는 되돌아간 이유(`fell_back(...)`), 창·보폭·미리보기·늦은 프레임 정책 |
| `SESSION n:` | 끝난 세션의 요약. `load`(부하율), `skipped_windows`(건너뛴 창), `dropped_keyframes`, `late_policy` 포함 |
| `SESSION n server parts:` | 그 서버 구간의 분해(L-008), 갱신 메시지 크기, 미리보기를 켰으면 첫 표시까지와 잠정 점 수, `lane_load`(미리보기까지 넣은 처리기 사용률), `accel` |
| `SESSION n disk:` | 세션 뒤 디스크에 남은 사진(`photos_left`)과 사진에서 만든 파일(`derived_left`: 색 점, 스플랫, 준비 폴더) 수. 둘 다 0이어야 한다. 끝의 `SERVE=ended`에도 `photos_left_on_disk`, `derived_left_on_disk`로 나온다 |
| `MODEL=` `TUNNEL=` `CLOUDFLARED=` `UPLOAD=` `SERVER_END=` `SERVE=` | 단계별 상태와 실패 이유 |

- 받은 사진은 작업의 디스크(`<run>/live`)에만 있고, 세션 수치를 적은 직후, 올리기 전에 지운다. 올라가는 폴더(`<run>/public`)에는 수치와 점 지도만 있다. `tools/open_data/serve_upload.py`가 이름, 크기, 내용(그림 서명, base64, 배열의 형과 길이)을 검사하고, 하나라도 어긋나면 전부 올리지 않는다. 사진을 숫자나 점 구름으로 바꿔 적은 것까지는 가려내지 못한다. `OUT_REPO`는 미리 만든 비공개 데이터셋이어야 하고, 없으면 만들지 않고 멈춘다. 그래서 이 방식으로 찍은 세션은 **다시 돌릴 수 없다**(재생에는 사진이 필요하다).
- 작업 명령은 `exec bash .../hf_job_entry.sh`로 끝낸다. 그래야 종료 신호가 이 스크립트에 닿아 사진을 지우고 끝난다.
- `SPENT_USD + JOB_TIMEOUT_MIN/60 × PRICE_PER_H`가 `BUDGET_CAP_USD`를 넘으면 시작하지 않는다(종료 코드 3).
- 점 지도에는 색이 있다. 찍은 장소의 모양은 점 지도에서도 알아볼 수 있다.
- `SERVE_PREVIEW=4`는 잠정 점을 켠다(기본 꺼짐). 폰의 끝 화면에 "첫 점까지", 잠정 점 수, 서버 부하율, 건너뛴 계산 수가 나온다.
- `SERVE_T2=1`은 T1이 쉬는 틈에 구간 정제를 하고, 남은 것은 촬영이 끝난 뒤 최대 30초 처리한다(L-009, `live/README.md`). 폰에는 정제본을 **점으로** 보낸다(스플랫은 그리지 않는다). 정제 worker가 뜨지 않아도 라이브 지도는 돈다(`SETTINGS=... t2 off(이유)`). 촬영 중 한 조각이 `SERVE_T2_WAIT_S`(기본 1초) 안에 답하지 않으면 worker를 끊고 그 세션의 정제를 끈다(`switched_off(...)`). GPU에서는 이 연결을 아직 돌리지 않았다.
- `SERVE_ACCURACY=1`은 세션 끝에 지도에 든 키프레임(60장 초과면 균등 표본)을 같은 모델에 한 번에 넣어 라이브와 비교한다. 결과는 `accuracy.json`과 `SESSION n accuracy:` 줄. **자기 일치도이며 정확도가 아니다.** 60초가 넘으면 포기하고 모델을 다시 띄운다. 성공, 실패, 포기 모두 그 뒤에 사진과 사진에서 만든 파일을 지운다. 작업 폴더에는 worker의 로그만 남는다.
- `SESSION n first point:` 줄은 시작을 누른 때부터 첫 점까지를 나눈 것이다(`latency.first_points`). `later_by_preview`와 `later_by_window`는 그 뒤의 갱신을 온 길별로 나눈 중앙값이다. 10 / 2에서는 키프레임 둘 중 하나가 창과 함께 처음 보이므로, 둘을 섞은 `first_seen_newest`는 두 값 사이에 놓인다.
- 이 컴퓨터에서 터널 없이 전체를 돌려 보기: `python3 -m live.net.serve --mode cpu --run /tmp/pw_serve --tag serve-test --public local --minutes 10`

### 접속 제한

| 항목 | 기본값 |
|---|---|
| 접속 열쇠 | 첫 메시지에서 확인. 틀리면 바로 끊는다. 같은 주소에서 1분에 10번 틀리면 1분 동안 읽지 않고 거절 |
| 동시 연결 / 인사 전 대기 | 64 / 16개(한 주소에서 4개), 인사는 10초 안에 |
| 메시지 크기 | 인사 전 16 KB, 그 뒤 2 MB. 조각 1,024개 |
| 세션 | 5분, 1,500장, 400 MB, 디스크 여유 1 GB. 사진이 1분 동안 안 오면 끝냄. 넘으면 받은 데까지로 정상 종료 |
| 잘못된 입력 | 깨진 JPEG(`bad_image`), 터무니없는 시각(`bad_time`), 잘못된 메시지는 그것만 버리고 기록 |
| 끝난 세션의 결과 | 최근 8개를 기억해, 끊겼다 돌아온 폰에 다시 보낸다 |

## 4. 무엇을 재나

키프레임(점이 지도에 들어간 프레임)마다 일곱 구간으로 나눈다. **더하면 전체와 정확히 같다.**

| 구간 | 어디 | 뜻 |
|---|---|---|
| `capture_to_send` | 폰 | 촬영 → 소켓에 넘김(JPEG 만들기) |
| `uplink` | 회선 | → 서버가 한 장을 다 받음 |
| `server_wait` | 서버 | → 그 프레임이 든 창의 계산 시작(창이 차기를 기다림 + 줄) |
| `server_process` | 서버 | → 지도에 점이 들어감(모델 + 정렬 + 지도) |
| `server_send_wait` | 서버 | → 지도 메시지를 소켓에 넘김 |
| `downlink` | 회선 | → 폰이 다 받음 |
| `display` | 폰 | → 그린 다음 화면 갱신 |

- **서버 구간의 분해(L-008)**: 서버 쪽 세 구간의 합을 `live/breakdown.py`의 항목으로도 나눈다. 프레임마다 `server_parts_ms`(합이 세 구간의 합과 같다), 요약은 `latency.server_breakdown`(초). 재생 결과의 `server_breakdown`과 같은 항목이다. 재생에서는 `queue_wait`에 순서 맞추기와 키프레임 선택이 없고 `send_wait`가 0이다.
- **미리보기(`--preview K`, L-008)**: 잠정 점이 먼저 간다(페이지에서 노란색을 섞어 그림). `first_seen_ms`는 잠정이든 확정이든 처음 그려질 때까지고, `total_ms`는 전처럼 확정된 점까지다.
- **두 가지 전체 값**: `total_ms`는 모든 키프레임, `total_newest_frame_ms`는 갱신마다 가장 새로운 프레임. 뒤의 값이 L-002~L-004의 "지연 약 2초"와 견줄 수 있는 값이다. 폰 화면의 "촬영→화면*"과 로그의 `e2e_newest_median`이 이 값이다. 앞의 값에는 창이 차기를 기다린 시간이 들어간다.
- **시계 차이**: 핑을 여러 번 보내 왕복이 가장 짧은 것을 쓴다(그 시각 앞뒤 60초 안에서). 올라가는 길과 내려오는 길의 지연이 다르면 **차이의 절반만큼 틀리고, 핑으로는 알 수 없다**. 틀려도 `uplink`와 `downlink` 사이의 몫만 바뀐다. 둘의 합(`transport_ms`)과 전체는 시계 차이를 쓰지 않으므로 그대로다. 오차 한계는 왕복의 절반(`uncertainty_ms`)이다.
- **빠지는 시간**: `t_capture_src`가 `page`면 카메라 센서에서 페이지까지의 지연이 빠진다. `display`는 그린 뒤 다음 애니메이션 프레임까지라, 화면이 실제로 빛나는 시점보다 이르다.
- 서버의 받은 시각은 파이썬 이벤트 루프가 찍는다. `inproc` 실행에서는 계산이 루프를 막아 몇~수십 ms 늦을 수 있다. 측정에는 `resident`를 쓴다.

결과는 `<세션>/net/latency.json`(스키마 `live-net/0.1`)에 있다: `latency`(구간 통계, `frames[]` 프레임별 값, `clock`, `bytes`), `source`(잃은·늦은·버린 수), `windows`, `events`, `settings`, `digest`.

## 5. 녹화와 재생

프레임은 디스크에 쓴 뒤에 파이프라인으로 간다. 폴더는 계약 세션 배치를 따르고 라이브에만 있는 것은 `net/`에 둔다(`frames.csv` 도착 시각, `run.json` 설정과 digest, `clock.json` 핑 원본, `map_final.npz`).

| 네트워크 시각에 달린 것 | 그렇지 않은 것 |
|---|---|
| 어떤 프레임이 넘어갔나(손실·늦음), 도착 시각, 모든 지연 | 넘어간 프레임이 정해진 뒤의 키프레임·창·자세·지도(`digest`) |

- 정책 `wait`에서는 재생이 라이브와 비트까지 같다(시험으로 확인, CPU의 `SYN-PTS`). `drop`은 계산 시간으로 결정하므로 재현되지 않는다. GPU 모델이 비트까지 같은지는 재지 않았다.
- **이 폴더는 계약 검증을 일부러 통과하지 못한다.** 블러를 하지 않았고(`E_PRIVACY_BLUR`) 동의 기록이 없다(`E_CONSENT`). 그래서 공용 저장소로 섞여 들어가지 않는다. 자세 없는 방식은 계약 1.2에 자리가 없어 `E_POSE_SOURCE`도 나고, GPS를 끄면 `E_GPS_MISSING`도 난다. `meta.json`의 장면·방식 코드는 기본값일 뿐이다(`extensions.live_net.defaults_not_facts`).

## 6. 한계

- 동시 세션 1개. 두 번째 폰은 "다른 세션이 진행 중"을 받고 5초마다 다시 시도한다. 앞 세션의 결과가 나간 뒤 worker를 다시 띄우는 동안에는 "서버가 다음 촬영을 준비 중"을 받고 3초마다 다시 시도한다.
- 촬영 중 폰을 돌리면 이미지 크기가 바뀌어 그 프레임을 버린다.
- getUserMedia 방식에는 자세와 내부 파라미터가 없다. WebXR 방식은 자세를 보내고 저장하며, 파이프라인은 그 자세를 키프레임 선택에만 쓴다(모델 입력이나 축척에는 쓰지 않는다).
- 파이프라인이 갱신마다 지도 전체를 훑고 스냅숏을 쌓는다. 몇 분 넘는 촬영은 시험하지 않았다.
- 회선 모형(`sim.py`)의 값은 지어낸 것이다. 실제 와이파이나 LTE를 잰 것이 아니다.

## 7. 실기기에서 확인 필요

1. S23 크롬과 iPhone 13 mini 사파리에서 카메라가 열리고 사진이 바로 선 방향으로 저장되는가.
2. `t_capture_src`가 무엇으로 나오는가(특히 사파리). `page`면 촬영 지연이 얼마나 빠지는가.
3. S23의 WebXR 방식: 카메라 텍스처가 뒤집히지 않는가, 자세와 사진의 시각이 맞는가, AR 화면 위에 지도와 버튼이 보이는가. 지금까지는 흉내 낸 `navigator.xr`로만 확인했다.
4. 실제 와이파이·LTE의 `uplink`, `downlink`와 실제 JPEG 크기.
5. FF-MA와 함께 돌릴 때의 `server_process`(지난 실측 약 2초)와 GPU 메모리.
6. 터널이나 플랫폼 프록시를 지나는 웹소켓이 몇 분 동안 끊기지 않는가. 끊기면 다시 이어지는가.
7. 5분 촬영에서 폰의 발열·배터리·화면 꺼짐, 지도 점이 많을 때의 화면 속도.
8. 라이브로 녹화한 세션을 GPU에서 재생했을 때 digest가 같은가.

## 화면을 고정 주소에 둘 때 (F-005)

서버는 지금처럼 켤 때마다 주소가 바뀌고, 화면만 정적 호스팅에 둔다.

```bash
python3 live/app/build_static.py /tmp/live_site        # 올릴 폴더. 올리지는 않는다
LIVE_ORIGINS=https://<화면의 주소> python3 -m live.net.serve ...   # Jobs에서는 작업의 환경변수
```

- `LIVE_ORIGINS`: 이 서버의 답(`/healthz`, `/api/server`, 결과 파일)을 읽어도 되는 페이지의 주소. 쉼표로 여러 개, 정확한 주소만(`*` 없음). 비우면 전과 같이 막힌다. 모양이 틀리면 켜기 전에 끝난다. 접속 열쇠는 그대로 필요하다.
- 없으면 그 화면에서는 실시간 연결(실제 속도로 올리기, 촬영)만 되고 결과 파일은 받지 못한다.
- 온라인 갤러리(F-006): 이 폴더의 화면에서만 연결된다. 저장 공간은 `--bucket <소유자>/<이름>`(기본 `banahdang/patchwork-gallery`, 빈 값이면 끔). `hf-hub.js`는 `live/app/vendor`의 것이고 만드는 법과 해시가 거기 있다.
- 화면의 `_headers`는 `https://*.trycloudflare.com`에만 연결을 허락한다. 다른 터널이나 Space면 `--engine`(예: `--engine 'https://*.hf.space'`). `LIVE_ORIGINS`는 `live.net.space`도 읽는다.
- 사람은 로그의 `APP_URL=` 또는 `PHONE_URL=` 줄을 통째로 화면의 "연결 코드"에 붙여 넣는다.

## 8. Hugging Face Space로 켜기 (S-001)

`python3 -m live.net.space`. 설정은 환경변수뿐이고 목록은 파일 머리에 있다. 터널이 없고 `0.0.0.0:$PORT`(기본 7860)에서 듣는다. `/`는 `/app/`으로 간다. Jobs + 터널 방식(`live.net.serve`)은 그대로다.

- **입구**(`LIVE_ROLE=entrance`, 무료 CPU 장비): 화면, 시험 모델, GPU 켜기/끄기. **GPU**(`engine`): 모델을 불러오고 자기 점검을 한 뒤 세션을 받는다.
- **열쇠가 없으면 시작하지 않는다.** 서버가 만든 열쇠는 로그에 찍어야만 알 수 있고, 열쇠 없는 입구는 아무나 GPU를 켜게 한다. 열쇠와 토큰은 로그와 worker 프로세스에 가지 않는다.
- **끄는 장치**: ① 끄기 버튼 ② GPU 서버가 스스로 일시정지(마지막 세션 뒤 `LIVE_IDLE_MIN`분, 시작부터 길어도 `LIVE_MAX_MIN`분, 모델이나 자기 점검 실패) ③ 입구의 감시(잠들었거나 너무 오래 켜져 있으면 일시정지. 켜는 일은 없다) ④ Space의 sleep time.
- **토큰(`LIVE_HUB_TOKEN`)이 없으면** ①~③이 없고 ④만 남는다. 잠든 Space는 아무 방문이나 깨우므로 토큰 없이 쓰지 않는다. 일시정지 요청이 세 번 거절되면 프로그램을 오류로 끝낸다.
- 상태를 묻거나 화면을 여는 것은 쓰는 것으로 치지 않는다.
- 세션이 끝나면 사진뿐 아니라 수치와 점 지도도 디스크에서 지운다. 어디에도 올리지 않는다. 기록은 입구 주소의 브라우저 저장소에 남는다.
- 이미지를 만들 때는 `PW_IMAGE_BUILD=1 TORCH_CUDA_ARCH_LIST=8.9`로 `bootstrap.sh`를 GPU 없이 돌린다.
