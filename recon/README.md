# recon/ — `_inbox` → 표준 세션 변환기 + 얼굴·번호판 블러 (T-002, S2 RECON)

폰에서 받은 원본(영상·NeRFCapture zip·S23 스파이크 zip·GPX)과 `memo.txt`만 넣으면,
**맥에서** 프레임을 뽑고 **블러한 뒤에만** 저장하고, 세션 계약 1.1.0 형식으로 만들고,
`contracts/validate.py`를 통과한 것만 `sessions/{지역}/{세션ID}/`에 넣는다 (HUB HD-07, HD-12, HD-13, HD-15).

| 입력 (`_inbox/<YYYYMMDD>_<iph13mini|s23>/`) | 결과 |
|---|---|
| 영상 `IMG_*.MOV`, Blackmagic `A001_C001.mov` (D1-V) | 회전 적용(똑바로), 2 fps JPEG, `frames.csv`, 컨테이너 생성 시각으로 시계, `pose_source=sfm` |
| NeRFCapture `YYMMDDhhmmss.zip` (D1-N) | **파일 번호 순** 프레임(PNG), ARKit 자세 → `poses.csv`(`contracts/conventions.py`), zip 항목 시각으로 시계(`file_mtime`) |
| S23 스파이크 `patchwork_*.zip` (D2) | 계약 파일 그대로 + 블러, **seq 재부여**(meta.session_id까지 일관) |
| `*.gpx` (그날 트랙) | `gps.csv`(UTC epoch, 세션 ±5분, 고도 `msl_device_unknown`), 원본은 `raw/` |

---

## 0. 맥 Claude 셸에서 실행하기 (기본 경로, HD-17)

변환(블러 포함)은 **사용자 맥의 Claude 셸**(Linux aarch64, Python 3.10, ffmpeg 있음, RAM 3 GB)에서 공유폴더 데이터에 직접 돌린다.
원본이 맥 밖으로 나가지 않는다(HD-12). 이 셸은 외부 사이트에 못 나가고 PyPI만 열려 있다.
아래 `$D`는 셸에서 보이는 `PATCHWORK_data` 경로(공유폴더 안)다.

**① 설치 (처음 한 번, 약 1 GB)**
```bash
cd patchwork
python3.10 -m venv .venv && source .venv/bin/activate        # 안 되면: uv venv -p 3.10 .venv
pip install --require-hashes -r recon/requirements-vm-egoblur.lock   # EgoBlur(torch 2.5.1 CPU) 포함. 해시·버전 고정(Linux aarch64, Python 3.10)
#   EgoBlur 없이 대안 블러(opencv)만: pip install --require-hashes -r recon/requirements-vm.lock
#   해시 검사에서 막히면 같은 범위·해시 없음: pip install -r recon/requirements-egoblur.txt
ffmpeg -version | head -1 && ffprobe -version | head -1      # 둘 다 있어야 한다
```
- **ffmpeg 최소 버전: 4.4** (Ubuntu 22.04 apt의 4.4.2 확인 대상, Homebrew 6.x/7.x도 지원). 변환기는 시작 시 `ffmpeg -version`을 읽어 4.4 미만이면 `E_TOOL_OLD`로 멈추고, 5.1 미만이면 `-vsync`, 이상이면 `-fps_mode`를 쓴다. 회전은 ffprobe의 Display Matrix `rotation`(없으면 stream tag `rotate`, 시계 방향 각도)을 읽는다. 검증: `recon/tests/test_ffmpeg_compat.py`(4.4/최신 ffprobe JSON 픽스처 `recon/tests/fixtures/`).
- **EgoBlur 가중치는 PyPI에 없다.** 사용자가 맥 브라우저로 받아 `$D/models/blur/`에 `ego_blur_face_gen2.jit`, `ego_blur_lp_gen2.jit`를 넣는다
  (https://www.projectaria.com/tools/egoblur, Gen2 face / license plate, Apache-2.0). 대안(opencv) 모델 2개도 같은 폴더(받는 곳은 1절 (3) 참고, 셸에서 못 받으면 브라우저로).
- 기여자 명부: `cp recon/io/contributors.example.json $D/admin/contributors.json` 후 열어서 `p-...` ID와 동의 값 수정. 사진·이름·이메일은 쓰지 않는다.
- RAM 3 GB: 변환기는 프레임을 하나씩 처리한다(영상 전체를 메모리에 올리지 않는다). 셸이 `Killed`로 끊기면 `--blur-backend opencv`로 시도하고 알려 달라.

**② 블러 자체 점검 (selftest) — 실데이터 변환 전에 반드시**
```bash
python -m recon.privacy.selftest --backend egoblur --models-dir $D/models/blur --assets $D/models/blur/test_assets
#   데모 이미지(얼굴·번호판)가 없으면 브라우저로 받아 test_assets/ 에 둔다 (--fetch-assets는 외부 접속이 필요해 이 셸에서는 안 된다).
#   마지막 줄이 PASS이고 "약 N분 / 120프레임"이 나와야 한다. FAIL이면 변환하지 않는다(검출 0개로 조용히 통과하는 경우를 잡는 점검).
```

**③ 변환**
```bash
python -m recon.io.ingest --inbox $D/sessions/_inbox --out $D/sessions --dry-run   # 계획·점검만
python -m recon.io.ingest --inbox $D/sessions/_inbox --out $D/sessions             # 변환 (기본 블러: EgoBlur gen2)
```
결과 줄은 2절 참고(`CONVERTED` / `ALREADY` / `STOPPED` / `FAILED`). 블러를 못 하면 아무 세션도 만들지 않고 종료 코드 2로 멈춘다.

**④ 확인**
1. 세션마다 `derived/preview_0.1.0/preview.png`를 연다(빨간 상자 = 블러한 곳). 첫 세션은 반드시 눈으로 본다.
2. `python contracts/validate.py --recursive $D/sessions`
3. 블러가 맞으면 확인 기록: `python -m recon.io.purge_raw --sessions $D/sessions --confirm-blur all` — 이때부터 **7일 안에** 원본을 지운다(3절 4번).
4. `python -m recon.io.export --sessions $D/sessions --out $D/export --all` → `export/`만 클라우드로.

> 테스트는 `pip install --require-hashes -r recon/requirements-vm.lock` 환경에서 `python -m pytest -q recon/tests` (EgoBlur 가중치가 없으면 해당 통합 시험 2개는 건너뜀).

**lock 파일 정리**

| 파일 | 용도 |
|---|---|
| `requirements-vm.lock` / `requirements-vm-egoblur.lock` | **맥 Claude 셸(Linux aarch64, Python 3.10)용, 기본.** `uv pip compile --python-platform aarch64-unknown-linux-gnu --python-version 3.10 --generate-hashes`로 만든다 |
| `requirements.lock` / `requirements-egoblur.lock` | 로컬 맥(macOS arm64, Python 3.12)에서 **직접** 돌릴 때만(선택). 이 셸에서는 설치되지 않는다 |
| `requirements*.txt` | 범위 지정(해시 없음), 위 lock이 막힐 때의 대안 |
---

## 1. 설치 (로컬 맥에서 직접 실행할 때만, 선택)

```bash
# (1) 도구: ffmpeg/ffprobe (영상 디코딩), Python 3.12 (EgoBlur가 3.12까지만 지원)
brew install ffmpeg python@3.12

# (2) 저장소 폴더에서 가상환경 + 고정된 패키지 (macOS Apple Silicon, Python 3.12 전용 lock. Claude 셸은 0절의 *-vm.lock)
cd patchwork
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r recon/requirements-egoblur.lock      # EgoBlur까지 (torch 2.5.1 포함, 약 1 GB)
#   EgoBlur 없이 대안 블러만 쓸 때: pip install -r recon/requirements.lock
#   해시 검사에서 막히면: pip install -r recon/requirements-egoblur.txt  (같은 범위, 해시 없음)

# (3) 블러 모델 (맥의 일반 터미널·브라우저에서 — 클라우드 작업 공간에서는 받을 수 없다)
mkdir -p ~/Claude/PATCHWORK_data/models/blur
#   EgoBlur: https://www.projectaria.com/tools/egoblur 에서 Gen2 face / license plate 모델 zip을 받아
#   ego_blur_face_gen2.jit, ego_blur_lp_gen2.jit 를 위 폴더에 푼다 (Apache-2.0, 받을 때 표시되는 약관도 확인).
#   대안(opencv) 모델 2개 (MIT):
curl -L -o ~/Claude/PATCHWORK_data/models/blur/face_detection_yunet_2023mar.onnx \
  https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
curl -L -o ~/Claude/PATCHWORK_data/models/blur/yolo-v9-t-640-license-plates-end2end.onnx \
  https://github.com/ankandrew/open-image-models/releases/download/assets/yolo-v9-t-640-license-plates-end2end.onnx

# (4) 블러 자체 점검: EgoBlur 데모 이미지(얼굴·번호판)로 검출 확인 + 속도 측정
python -m recon.privacy.selftest --fetch-assets ~/Claude/PATCHWORK_data/models/blur/test_assets
python -m recon.privacy.selftest --backend egoblur --models-dir ~/Claude/PATCHWORK_data/models/blur \
       --assets ~/Claude/PATCHWORK_data/models/blur/test_assets          # 마지막 줄 PASS, "약 N분 / 120프레임"
#   느리면 --blur-device mps 를 시험(실험적). EgoBlur가 안 되면 --backend opencv 로 같은 점검.

# (5) 기여자 명부 (가명 ID + 동의 기록만. 이름·이메일 금지)
mkdir -p ~/Claude/PATCHWORK_data/admin
cp recon/io/contributors.example.json ~/Claude/PATCHWORK_data/admin/contributors.json   # 열어서 p-... 와 동의 값 수정
```

- `PATCHWORK_data`가 iCloud Drive 동기화 대상이 아닌지, FileVault가 켜져 있는지 먼저 확인(T-009 4.3-4).
- 시험(선택): `python -m pytest -q recon/tests` → 39 passed (pycolmap 없으면 1개, EgoBlur 가중치 없으면 1개 건너뜀).

## 2. 변환

```bash
D=~/Claude/PATCHWORK_data
python -m recon.io.ingest --inbox $D/sessions/_inbox --out $D/sessions --dry-run   # 계획·점검만 (아무것도 쓰지 않음)
python -m recon.io.ingest --inbox $D/sessions/_inbox --out $D/sessions             # 변환 (기본 블러: EgoBlur gen2)
#   대안 블러:   --blur-backend opencv
#   하루치만:    --inbox $D/sessions/_inbox/20261208_iph13mini     한 파일만: --only IMG_0518.MOV
```

결과 줄: `CONVERTED` (완료) · `ALREADY` (이미 변환, 다시 만들지 않음) · `STOPPED` (위험 경고) · `FAILED` (오류).
줄마다 독립: 실패·중단한 줄은 `_inbox`에 그대로 남고, 반쯤 만든 세션은 남지 않는다.
그날 폴더에 `converted.csv`(계약 inbox.md 3-8)와 `ingest_report.json`(마지막 실행 결과)이 생긴다.

**위험 경고 = 기본 중단** (내용을 확인한 뒤 `--accept-warnings`로 다시 실행하면 진행하고 meta에 기록):

| 코드 | 뜻 | 먼저 볼 것 |
|---|---|---|
| `R_MEMO_START` | 메모 `start=`와 데이터의 현지 시작 시각이 20분 넘게 다름 | 시간대(`tz=`), 폰 시계, 메모 줄과 파일 짝 |
| `R_TZ_LOCATION` | 시간대의 UTC 오프셋 ≠ GPS 위치에서 가장 가까운 tz 구역의 오프셋 | `tz=` 오타 (NeRFCapture는 메모 시각도 같이 틀려 이것으로만 잡힘) |
| `R_TZ_REGION` / `R_TZ_OFFSET` | `tz=` ≠ 파일럿 지역 시간대 / 폰이 쓴 UTC 오프셋 ≠ 시간대 | 메모, 폰 시간대 설정 |
| `R_GPS_NO_FIX` / `R_NO_GPX` | 세션 ±5분에 GPX 점 없음 / GPX 없음 | 트래커 꺼짐, 시계 오류 (QA T-001 F-3) |
| `R_VIDEO_TIME_DISAGREE` | 영상의 두 생성 시각이 2초 넘게 다름 | 첫날 점검(CR-14) 결과에 따라 `--video-time-anchor` |
| `R_INBOX_DATE`, `R_DEVICE_MISMATCH` | 폴더 날짜·기기와 데이터가 다름 | 다른 날·다른 폰 파일이 섞임 |
| `R_CLOCK_FIT`, `R_DROPPED_FRAMES`, `R_FRAMES_FEW` | NeRFCapture zip 시각 잔차 > 1.5 s / 이미지 없는 프레임 / 프레임 < 10 | zip을 다시 압축했는지, 촬영 중단 |
| `R_VALIDATOR_WARNING` | validate.py 경고 (`W_APP_VERSION` 제외) | 경고 내용 |

중단은 아니지만 알려 주는 것(T-011): `W_SHORT_CAPTURE` — 영상이 메모 `len=`보다 뚜렷이 짧음(조기 종료). 변환은 하고 meta에 남긴다. 그 길이의 분석만 빠진다.
줄 오류(T-011): `E_DUPLICATE_SOURCE` — 같은 내용(sha256)의 촬영 파일이 이름만 바꿔 두 번 들어옴. 사본과 그 메모 줄을 지운다.

시각 근거는 데이터 안의 시각과 GPX뿐이다(ADR 3.4). 메모 `start=`·폴더 날짜는 **교차 확인에만** 쓴다.
영상 생성 시각이 녹화 "끝"으로 밝혀지면(첫날 점검) `--video-time-anchor end`.

## 3. 확인

1. **미리보기**: 세션마다 `derived/preview_0.1.0/preview.png` — 왼쪽 카메라 궤적·시야(위에서 본 그림, 자세가 있는 세션),
   가운데 썸네일 모자이크(똑바로 세움, **빨간 상자 = 블러한 곳**), 오른쪽 GPS 궤적. 따로 `trajectory.png`, `mosaic.png`, `gps.png`.
   얼굴·번호판이 블러 안 된 프레임이 보이면 그 세션은 내보내지 말고 S8에 알린다.
2. **검증**: `python contracts/validate.py --recursive ~/Claude/PATCHWORK_data/sessions`
3. **클라우드로 보내기** (블러된 것만, `raw/` 원본 없이):
   ```bash
   python -m recon.io.export --sessions $D/sessions --out $D/export --all     # export/ 폴더만 업로드
   ```
   `raw/`에는 `raw_manifest.json`(sha256·크기·메타데이터)만 들어간다. 블러 기록이 없는 세션은 거부한다.
4. **원본 삭제** (HD-12: 블러를 확인한 뒤 **7일 안에**, T-009 4.3-3):
   ```bash
   python -m recon.io.purge_raw --sessions $D/sessions                       # 상태: 확인됨/지울 수 있음/기한 초과, 지울 목록
   python -m recon.io.purge_raw --sessions $D/sessions --confirm-blur all    # 미리보기를 확인한 뒤 "블러 확인" 기록 (블러 보고서를 다시 검사한 뒤에만 기록)
   python -m recon.io.purge_raw --sessions $D/sessions --yes                 # 실제 삭제 (sha256 재확인, 기록: admin/raw_purge_log.csv)
   ```
   - **블러 확인 기록이 있는 세션**은 바로 지울 수 있다(`--yes` 필요). 기록 위치: `admin/blur_confirmations.json`(세션 밖. 계약상 raw_manifest.json은 `present`·`purged_utc`만 바뀔 수 있고 내보내지지도 않는다).
   - **기록이 없으면 지우지 않는다**(몇 달이 지나도). 하루 더 두고 싶으면 `--min-days-after-confirm N`.
   - 확인 뒤 7일이 지났는데 원본이 남아 있으면 상태 출력에 `WARNING OVERDUE`가 나온다(`--deadline-days`로 조정, `--strict`면 종료 코드 3).
   - 세션 `raw/`의 영상·zip과 `_inbox`의 같은 원본을 지우고, 다 지운 날 폴더는 `inbox_archive/`로 옮긴다. GPX까지: `--include-gpx`.
   - 지운 세션은 계약 1.2의 `W_RAW_PURGED`(경고)로 통과한다. 계약 1.1.0 검증기는 `capture.video.file` 누락을 오류로 본다 -> 계약 1.2 적용 뒤에 첫 삭제.

---

## 참고

### 블러 (HD-12)
- 순서: 디코딩(메모리) → 검출기가 **똑바로 선** 이미지를 보게 회전(NeRFCapture 세로 촬영은 센서 방향이라 옆으로 누움: ARKit 자세의 중력 방향으로 k 계산) → 상자 1.2배 확대 → 픽셀화(1/16) + 가우시안 → 원래 방향으로 → 저장. 블러 전 프레임은 디스크에 쓰지 않는다.
- 검출이 없는 NeRFCapture·스파이크 프레임은 zip 안 바이트 그대로, 블러한 프레임만 다시 인코딩(PNG 무손실 / JPEG 95).
- 기록: `privacy/blur_report.json`(백엔드·모델 파일 sha256·임계값·프레임별 상자, **프레임별 저장 파일 sha256**), `meta.privacy`.
- 블러 뒤 rgb/ 파일이 바뀌었거나(손으로 복사·덮어쓰기) 프레임 sha256이 없는 세션은 블러 확인(`--confirm-blur`)·export·push_guard가 모두 거부한다(T-011).
- 실패 시 멈춤: 가중치·torch·onnxruntime이 없으면 아무 세션도 만들지 않는다(종료 코드 2). 블러 끄는 옵션은 없다.

| 백엔드 | 모델 | 라이선스 | 속도 (1080×1920 1장) |
|---|---|---|---|
| `egoblur` (기본) | EgoBlur gen2 face + lp (`--egoblur-gen 1` 가능), 임계값 camera-rgb 0.674 / 0.745 | Apache-2.0 (EgoBlur README) | **맥에서 측정 필요** (`selftest`). EgoBlur README: 맥은 CPU 실행이라 느림 |
| `opencv` (대안) | YuNet 얼굴(3단 배율) + YOLOv9-t 번호판(전체 + 겹친 정사각 타일) | MIT / MIT | 작업 공간 CPU 0.58 s → 120장 약 1.2분 |

### 파일 이름·경로 기본값
- 명부 `PATCHWORK_data/admin/contributors.json`, 모델 `PATCHWORK_data/models/blur/`, 작업용 임시 `PATCHWORK_data/_recon_staging/`(끝나면 지움).
- 세션 ID: `{시작 UTC 날짜}_{기기}_{seq}`, seq는 같은 날·같은 기기에서 모든 지역을 통틀어 최댓값+1, 한 번 실행 안에서는 시작 시각 순. 스파이크 zip도 다시 부여한다(T-005 CR-2).
- 같은 장소 묶음(HD-15): `meta.extensions.recon_converter.evidence.place_link` = 장소 키, 같은 장소 세션 목록, D1-N이면 D1-V M1과의 시작 시간 차(`dt_from_d1v_m1_start_s`).

### 모듈
`io/ingest.py`(CLI) · `io/to_session.py`(계획 → 생성 → 검증 → 이동) · `io/video_loader.py` · `io/nerfcapture_loader.py` · `io/spike_loader.py` · `io/gpx.py` · `io/raw_manifest.py` · `io/export.py` · `io/purge_raw.py` · `io/registry.py` · `privacy/blur.py` · `privacy/backends.py` · `privacy/selftest.py` · `viz/preview.py` · `viz/compare_poses.py`(COLMAP 대조, `requirements-dev.txt`) · `tests/`.
`python -m recon {ingest|export|purge-raw|preview|blur-selftest}`로도 부를 수 있다.
