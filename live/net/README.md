# live/net — 실제 카메라 연결 (L4의 v0, 카드 L-006)

폰이 카메라 프레임을 보내면 서버가 기존 실시간 파이프라인을 돌리고, 늘어난 지도를 폰 화면으로 돌려준다. 구간마다 걸린 시간을 따로 잰다.

**아직 하지 않은 것**: 실제 폰, 실제 GPU 서버, 실제 무선망에서는 한 번도 돌리지 않았다. 시험은 한 컴퓨터 안에서 가짜 폰(파이썬)과 헤드리스 크롬(가짜 카메라), 합성 방법 `SYN-PTS`로 했다. `SYN-PTS`의 지도는 카메라 영상이 아니라 **합성 장면의 정답**에서 나온다. 그래서 이 시험은 전송 경로를 확인할 뿐 복원 품질은 보여 주지 않는다.

## 1. 구조

```
폰 web/app.js ──frame(JPEG+시각)──▶ server.py ─▶ NetworkSource(source.py) ─▶ run_live(고치지 않음, observe.py로 지켜봄)
  │  ▲                               │   └▶ SessionRecorder(recorder.py): 쓰기 전에 넘기지 않는다          │
  │  └────── map(바뀐 점) ◀── DeltaEncoder(protocol.py) ◀──────────── 지도 갱신 ◀─────────────────────────┘
  └─ ping·shown ─▶ ClockSync·LatencyLog(timing.py) ─▶ net/latency.json (live-net/0.1)
```

| 파일 | 하는 일 |
|---|---|
| `protocol.py`, `PROTOCOL.md` | 메시지 형식과 검사, 지도 차이 계산 |
| `ws.py` | 웹소켓(RFC 6455의 필요한 부분). 표준 라이브러리와 numpy만 쓴다. HTTP와 같은 포트 |
| `timing.py` | 시계 차이 추정, 프레임별 지연 구간 |
| `source.py` | `NetworkSource`(라이브), `RecordedSource`(녹화한 세션을 도착 시각까지 그대로) |
| `recorder.py` | 세션 폴더 쓰기 |
| `observe.py` | `run_live`의 갱신 순간을 알려 준다. `run_live`에 아직 콜백이 없어서, 실행하는 동안만 `live.pipeline.snapshot`을 감싼다 |
| `server.py` | 서버(페이지 + 웹소켓 + 파이프라인). 동시 세션 1개, 모델은 시작할 때 한 번 적재 |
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
python3 -m live.net.fake_phone --url "https://<주소>/#k=<열쇠>" --session <계약 세션 폴더> --limit 60
# 녹화 재생, 지연 분해 예시, 시험
python3 -m live.net.replay <폴더>/zz-misc/<세션>
python3 -m live.net.bench --out /tmp/bench.json
python3 -m pytest -q live/tests/test_net_units.py live/tests/test_net_e2e.py live/tests/test_net_browser.py
```

- `SYN-PTS`는 프레임 번호로 정답을 찾는다. 합성 장면의 장수(30초면 120장)를 넘기면 창 계산이 실패한다.
- 기본 설정: 프리셋 `preview`(창 10 / 보폭 5), 첫 지도는 키프레임 3장에서, 늦은 프레임 정책 `wait`.
- 접속 열쇠: 밖에서 닿는 주소로 띄우거나 `--behind-proxy`를 주면 무작위 열쇠가 주소 뒤(`#k=...`)에 붙는다. `#` 뒤는 HTTP 요청에 실리지 않아 중간 기록에 남지 않는다. 열쇠가 있는 사람은 누구나 접속하므로 주소를 공개된 곳에 올리지 않는다.

## 3. HTTPS

폰 브라우저는 **보안 컨텍스트**(https, 또는 그 기기 자신의 localhost)에서만 카메라를 준다. `http://192.168.x.x`로는 카메라가 열리지 않는다.

| 방식 | 방법 |
|---|---|
| 터널 | 서버는 localhost에 띄우고 `cloudflared tunnel --url http://localhost:8000`. 인증서는 터널이 맡는다. `--behind-proxy`를 쓴다 |
| 플랫폼 주소 | Hugging Face처럼 https 주소를 주는 곳. `--host 0.0.0.0` |
| 직접 | 도메인 인증서를 `--cert`, `--key`로. 자체 서명 인증서는 아이폰이 웹소켓을 막을 수 있어 권하지 않는다 |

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

- **두 가지 전체 값**: `total_ms`는 모든 키프레임, `total_newest_frame_ms`는 갱신마다 가장 새로운 프레임. 뒤의 값이 L-002~L-004의 "지연 약 2초"와 견줄 수 있는 값이다. 앞의 값에는 창이 차기를 기다린 시간이 들어간다.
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

- 동시 세션 1개. 두 번째 폰은 "다른 세션이 진행 중"을 받고 5초마다 다시 시도한다.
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
