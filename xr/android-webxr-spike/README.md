# T-005 S23 모션 연동 스파이크 (`xr/android-webxr-spike/`)

- 담당: S4 XR (리드) + S3 CLIENT (렌더링) · 카드: T-005 · 검수: S8 QA
- 목적: Galaxy S23 크롬에서 **앱 설치 없이** 기기를 움직여 스플랫 트윈을 걷고, 동시에 후면 카메라 프레임 + 자세를 **기기에만** 기록했다가 T-001 세션 형식 zip으로 내보낸다.
- 구성: WebXR `immersive-ar` + raw `camera-access` + three.js + Spark(가우시안 스플랫) · 정적 사이트(`dist/`)

> 실기기가 없는 상태에서 만들었다. 데스크톱·헤드리스에서 확인한 것과 S23에서만 확인할 수 있는 것을 이 문서 끝의 "알려진 제약"과 제출 보고에 나눠 적었다.

---

## 1. 빠르게 쓰기

```bash
cd xr/android-webxr-spike
npm ci                     # three, Spark, fflate, vite, jpeg-js (버전 고정: package-lock.json)
npm run build              # -> dist/ (정적 사이트, Netlify 배포용)
npm test                   # 순수 로직 단위 시험 33개 (Node 22)
npm run test:export        # 모의 XR 10분 세션 -> zip -> contracts/validate.py + 마커 재투영 검사
npm run test:smoke         # 헤드리스 크롬: 시작 화면·관람자·모의 XR 전 과정·권한 거부 (dist 필요)
npm run dev                # 개발 서버 (데스크톱에서 ?mock=1 로 확인)
```

- 실행 환경: Node 22, Python 3.11+ (`jsonschema numpy pillow`, 스모크는 `playwright` + 크롬).
- 폰에서 열려면 **HTTPS**가 필요하다 (WebXR은 보안 컨텍스트 전용). 배포 URL 또는 `adb reverse tcp:5173 tcp:5173` 후 폰 크롬에서 `http://localhost:5173` (localhost는 보안 컨텍스트).

## 2. 배포 (HUB가 한다)

- `npm run build` 결과 `dist/`를 그대로 Netlify에 올린다. `dist/_headers`가 캐시 규칙을 넣는다(`index.html`·`build.json`은 캐시 안 함 → 새 빌드는 HUD의 빌드 번호가 바뀐다).
- `dist/build.json`에 빌드 번호가 있다. 형식: `YYYYMMDDTHHMMZ-<git 짧은 해시>[-dirty]` (UTC 빌드 시각). HUD와 내보낸 `meta.json`의 `app.version`·`extensions.t005.build`에 같은 값이 들어간다.
- 저장소 루트 `.gitignore`가 `dist/`를 제외하므로 배포는 작업 공간의 `dist/` 폴더에서 한다. Git 연동 빌드를 쓰게 되면 `netlify.toml`(base = 이 폴더)을 쓴다.

## 3. 화면과 URL 파라미터

| 화면 | 열기 | 내용 |
|---|---|---|
| 시작 | `/` | XR 지원 상태, 참가자 설정(지역·장면·방식·가명 ID·GPS·동의), AR 시작, 관람자 미리보기, 저장 세션 목록(내보내기·삭제), 저장 공간 |
| 참가자 (AR) | [AR 시작] | 모드 B(원격)로 시작. HUD + 버튼(셔터, ×1/×3/×10, 걷기 감지, 거리 0, 중앙, PiP, 내보내기, 종료) |
| 관람자 미리보기 | [관람자 미리보기] 또는 `?viewer=1` | 비-XR. 정해진 경로를 따라 보기 + 끌어서 둘러보기 + 지도 시점. 카메라·기록 없음 |
| 카메라 거부 안내 | AR 시작이 카메라 권한 때문에 실패할 때 | "카메라 권한이 필요합니다", 저장 프레임 0, 다시 시도 / 관람자 미리보기 |
| 모의 XR (개발용) | `?mock=1` 후 [모의 XR] | 데스크톱에서 같은 참가자 파이프라인을 스크립트 자세 + 가짜 카메라로 실행. 결과는 `SIMULATED_…zip`, 기기 토큰 `mock` |

| 파라미터 | 기본 | 뜻 |
|---|---|---|
| `splat` | (없음) | 외부 스플랫 URL (`.spz/.ply/.splat/.ksplat/.sog`). 없으면 절차적 거리 장면. **P0 결과로 바꿀 때 이것만 바꾼다** |
| `splat_pos` / `splat_quat` / `splat_scale` / `splat_flip` | `0,0,0` / `0,0,0,1` / 1 / 0 | 외부 스플랫 배치. `splat_flip=1`은 X축 180° 회전 (y-아래 데이터) |
| `n` | 250000 | 절차적 장면의 스플랫 수 (최대 1,000,000 = 성능 목표 상한) |
| `seed` | 7 | 절차적 장면 난수 시드 |
| `scale` | 3 | 시작 배율 (1·3·10) |
| `cap_hz` / `cap_scale` / `cap_q` | 2 / 0.5 / 0.9 | 저장 간격(프레임/초), 저장 이미지 크기 비율, JPEG 품질 |
| `step_len` | 0.7 | 제자리 걸음 1보 = 실제 0.7 m 상당 (× 배율) |
| `seat_speed` / `gaze_dwell` | 1.4 / 1.5 | 좌석 모드 이동 속도(m/s), 바닥 응시 시간(s) |
| `bg` | `sky` | `sky` = 불투명 트윈(마법의 창), `pass` = 스플랫 없는 곳은 실제 카메라 화면 |
| `pip` / `vignette` | 1 / 0 | 실사 PiP, 속도 비네팅 (S6 합의 전이라 기본 꺼짐) |
| `fb_scale` | 1 | WebXR 프레임버퍼 배율 (fps 시험용, 0.25–1) |
| `depth` / `near_m` | 0 / 0.6 | **선택 기능**: WebXR depth-sensing 근접 경고 (6장) |
| `mock`, `auto`, `dur`, `mock_deny` | | 개발·시험용 (모의 XR, 스크립트 자동 실행, 권한 거부 흉내) |

## 4. 기능별 구현 위치

| T-005 기능 | 구현 | 시험 |
|---|---|---|
| 1. 회전 1:1, 배율 ×1/×3/×10, 전환 시 기준점 재설정 | `src/nav/locomotion.js` (월드 그룹 평행이동 = real − virtual, 전환 시 `rebase`), `src/main.js onScale` | `test/locomotion.test.mjs` (전환 순간 위치 불변, 회전만으로 위치 불변, 1 m → 1/3/10 m) |
| 2. 제자리 걷기 v0 | `src/nav/step-detector.js` (중력 방향 성분 피크 + 수평 에너지 거부 + 보행 리듬 확인), `src/sensors.js`, `Locomotion.addStep` | `test/step-detector.test.mjs` (20보 ±20%, 흔들기·상체 비틀기 10초 오감지 ≤2, 멈춤 1초 내) |
| 3. 셔터 닫기 → 좌석 모드, 열면 복귀 | `src/nav/mode-state.js`, `src/main.js onShutter·updateSeatedInput` (길게 누르기 전진, 바닥 1.5초 응시 이동) | `test/mode-state.test.mjs`, `test/locomotion.test.mjs` (좌석 중 실제 걸음 무시, 복귀 시 튐 없음), 스모크 S3 |
| 4. 프레임 + 자세 저장 → T-001 zip | `src/xr/camera-capture.js` (WebGL2 블릿 + PBO 비동기 읽기, 행 위→아래), `src/record/jpeg-worker.js`, `src/record/store.js` (IndexedDB), `src/record/session-recorder.js`, `src/record/export-session.js`, `src/record/zip-export.js` | `test/export.test.mjs` + `test/validate_export.py`, 스모크 S3 |
| 5. HUD (모드·배율·fps·저장 수·빌드·걸음·추적) | `src/main.js updateHud`, `src/ui/perf.js`, `src/xr/tracking-state.js` | `test/misc.test.mjs`, 스모크 S3 |
| 6. 카메라 거부 안내(프레임 0), 동작 센서 거부 안내 | `src/main.js startXR·showDenied`, `index.html #denied`, `src/sensors.js MotionInput` | 스모크 S4·S5 |
| 7. depth-sensing 조사 + 플래그 | `src/xr/depth-proximity.js` (`?depth=1`, 선택 기능으로 요청) | `test/misc.test.mjs` |
| 관람자 미리보기 | `src/main.js startViewer·viewerFrame` | 스모크 S2 |
| 스플랫 장면 (교체 가능) | `src/scene/procedural-scene.js`, `src/scene/twin-scene.js` (`?splat=`) | `test/misc.test.mjs` |

## 5. 내보내기 형식 (T-001 ADR 0001 5.2 그대로)

zip 이름: `patchwork_{region_id}_{session_id}.zip` (모의: `SIMULATED_` 접두). 안에는 세션 폴더 하나가 지역 폴더째 들어 있어 `PATCHWORK_data/sessions/`에 풀면 바로 계약 위치가 된다.

```
{region_id}/{YYYYMMDD}_{device_id}_{seq}/
  meta.json            schema 1.1.0, pose_source arcore, clock webxr_performance_now + native_pair
  poses.csv            frame_id,t_device,tx,ty,tz,qx,qy,qz,qw  (views[0].transform 그대로, 축 변환 없음)
  intrinsics.json      저장 이미지 크기 기준 fx,fy,cx,cy + 원본 projectionMatrix + 원 카메라 크기
  [intrinsics_frames.csv]  투영행렬이 프레임마다 다를 때만
  rgb/{frame_id:06d}.jpg   카메라 이미지, 행 위→아래, 화면 방향
  [imu.csv]            DeviceMotion 60 Hz 안팎 (셔터 닫힘 구간 제외)
  [gps.csv]            Geolocation (GPS 기록을 켰을 때, 셔터 닫힘 구간 제외)
```

- `session_id`: `start_utc`의 UTC 날짜 + 기기 토큰(기본 `s23`) + 기기의 날짜별 순번(localStorage). 한 번 내보낸 세션은 다시 내보내도 같은 ID.
- 시각: `t_device` = XR 프레임 시각(ms)/1000. 시계 대응 쌍은 시작, 60초마다, 셔터 닫을 때, 종료(내보내기) 때 기록 → 10분 세션도 쌍 10개 이상(드리프트 관측). `uncertainty_s = 0.05` (프레임 시각과 실제 노출 시각 차이 ~1프레임; ADR 표의 0.01보다 보수적 → CR).
- 셔터: `capture.shutter_closed_intervals` = 닫힘~열림 [t_device]. 내보낼 때 닫혀 있으면 종료 시각까지. 같은 정보에 UTC를 붙여 `extensions.t005.shutter_events`에도 기록.
- 셔터 이벤트 외 기록(`extensions.t005`): 빌드, UA, 배율·모드 변경, 추적 상태 통계·이벤트, 걸음 수, 실제·트윈 이동 거리, fps 요약(평균·중앙·1% 하위), 스플랫 수, JS 힙 최대, depth 상태, 저장 건너뜀 사유별 수.
- 장면 `S9`(집 작은 방)는 `consent.home_zone = true`, 모든 세션 `public_release = false`, `contributor.tier = team`.
- 내보내기 전 점검(`preflight`): 지역·장면·가명 형식, zz-misc 위치·구역, GPS가 지역 중심에서 100 km 넘으면 거부(→ zz-misc 안내), 프레임 0개 거부.

## 6. 좌표·이미지 규약 메모

- 자세: WebXR `XRViewerPose.views[0].transform` (local-floor, 없으면 local) = 카메라→월드, +Y 위, 카메라 −Z 시선 = `patchwork-gl-c2w-v1`. 쿼터니언은 정규화 + `qw ≥ 0`.
- 이동 매핑은 **렌더링에만** 적용한다(월드 그룹 평행이동). 기록 자세는 원본 그대로다.
- 카메라 텍스처는 GL 관례(v=0이 이미지 아래 행)로 가정하고, 블릿에서 v를 뒤집어 `readPixels` 결과가 위→아래 행이 되게 했다. 같은 관례로 PiP를 그리므로 **PiP와 HUD 썸네일(저장된 JPEG를 다시 읽은 것)이 똑바로 보이면 저장 이미지도 똑바르다** — 실기기 확인 항목.
- 화면이 회전되어 카메라 이미지 크기가 바뀌면 그 프레임은 저장하지 않는다(세션당 intrinsics 1개). HUD 경고.

## 7. 라이브러리

| 이름 | 버전 | 라이선스 | 용도 |
|---|---|---|---|
| three | 0.187.0 | MIT | 렌더러, WebXRManager (`getCameraTexture`, `getBinding`) |
| @sparkjsdev/spark | 2.4.0 | MIT (World Labs) | 가우시안 스플랫 렌더러 (워커·WASM 내장 번들) |
| fflate | 0.8.3 | MIT | 스트리밍 zip |
| vite | 8.3.8 | MIT | 빌드 (개발 의존성) |
| jpeg-js | 0.4.4 | BSD-3-Clause | Node 내보내기 시험의 JPEG 생성 (개발 의존성, 배포물에 없음) |
| playwright (Python) | 1.63.0 | Apache-2.0 | 헤드리스 스모크 시험 (작업 공간에 설치된 것) |

스플랫 데이터: 외부 파일을 쓰지 않는다. 기본 장면은 `procedural-scene.js`가 시드로 만드는 합성 장면(라이선스 문제 없음): 바닥 1 m 자(10 cm 흑백), 1 m마다 가로선·5 m마다 기둥, 왼쪽 빨간 문(z = −6 m), 거리 끝 줄무늬 탑, 나무, 창문 있는 건물.

## 8. 시험과 증거

| 시험 | 명령 | 확인하는 것 |
|---|---|---|
| 단위 33개 | `npm test` | 이동 매핑, 셔터·모드 상태, 걸음 감지, 추적 상태, fps, 시계 대응, 설정, 계약 상수 동기화, 내보내기 선택 규칙, depth 근접, 절차적 장면 |
| 내보내기 | `npm run test:export` | 실제 recorder·export·zip 코드를 모의 XR 10분(60 Hz, 2 Hz 저장, 셔터 8구간·빠른 5회, 배율 변경, 추적 상실, IMU, GPS, 시계 20 ppm 드리프트)으로 구동 → zip → `contracts/validate.py` 0 오류 0 경고, HUD 저장 수 = 자세 행 = 이미지, 셔터 구간 안 프레임 0, **마커 재투영**(JS가 WebXR 수식으로 그린 점을 Python `conventions.py`가 내보낸 자세·내부 파라미터로 다시 투영: 최대 0.32 px) + 음성 대조(wxyz·상하 반전·OpenCV 축은 100% 검출) |
| 스모크 | `npm run test:smoke` | 헤드리스 크롬 153 + SwiftShader: S1 시작, S2 관람자, S3 모의 XR 전 과정(Spark·WebGL2 캡처·워커 JPEG·IndexedDB·zip) → validate.py 통과 + 이미지 상하 방향 확인, S4 카메라 거부, S5 동작 센서 거부 |

결과물: `test/out/` (zip + 검사용 사이드카), `test/smoke-out/` (스크린샷, 다운로드 zip, `smoke_results.json`). 둘 다 git 제외.

## 9. 실기기 시험 (S23) 요약

QA 시나리오 `qa/spike_test_scenarios.md` ST-01~ST-10을 그대로 쓴다. 화면 용어:

- HUD: **모드**(원격 (B) / 좌석 (C)), **배율**, **fps**(최근 1초, 괄호 안 1% 하위), **저장**(저장 완료 수 +처리 중), **걸음**(수와 켬/끔/불가), **추적**(정상/약함/상실 · 상실 횟수), **거리**(실제 / 트윈, [거리 0]으로 초기화 → ST-06), **빌드**, 아랫줄(스플랫 수, 경과, 힙, 카메라 → 저장 크기, depth, GPS).
- 버튼: **셔터 닫기 (기록 멈춤 → 좌석)** / **셔터 열기**, ×1 ×3 ×10, 걷기 감지, 거리 0, 중앙, PiP, 내보내기, 종료.
- 좌석 모드: 화면을 길게 눌러 전진, 바닥 응시 1.5초면 그곳으로 이동.
- 내보내기: [내보내기] → AR 종료 → zip 생성 → 자동 다운로드(막히면 [zip 저장] 탭, [공유…]로 Quick Share 가능).
- 실기기에서만 확인할 수 있는 항목과 절차는 `작업결과/T-005/제출보고.md` 7장.

## 10. 알려진 제약

- **실기기 미시험.** WebXR 경로(`startXR`, `xrFrame`)는 코드 검토 수준이다. 모의 XR이 같은 파이프라인을 돌리지만 카메라 텍스처·자세의 실제 값은 S23에서만 나온다.
- 카메라 텍스처 방향은 GL 관례로 가정했다(9장 썸네일 확인).
- 월드 그룹을 매 프레임 옮기면 Spark가 스플랫을 다시 생성한다(배율 ≠ 1에서 움직일 때). S23 fps에 주는 영향은 실측 필요. 부족하면 offset reference space 방식으로 바꾼다(1프레임 지연 대신 재생성 없음).
- raw camera-access 사용 시 일부 기기에서 WebGL 컨텍스트 손실 보고가 있다(Pixel 6 Pro 등, S22는 재현 안 됨). 손실되면 HUD 경고, 이미 저장한 프레임은 IndexedDB에 남는다.
- IMU 각속도 축 대응(beta→x, gamma→y, alpha→z)은 W3C 명세 기준 잠정값이다 (ADR 5.2와 같음).
- 화면 회전 중 프레임은 저장하지 않는다. 세로로 들고 시험한다.
- 실외 이동 규칙(06 문서 6.1)은 GPS 속도 > 1.5 m/s 5초 → 경고 + 큰 PiP까지만. 모드 A 자동 전환은 P5 범위.
- 근접 경고는 `?depth=1`일 때만, ARCore 깊이 추정이라 유리·어두운 곳에서 약하다.
