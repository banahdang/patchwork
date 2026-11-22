# `_inbox` 규칙과 메모 한 줄 형식 (세션 계약 v1.2)

- 근거: HUB 결정 HD-07(사용자는 세션 폴더 이름을 짓지 않는다), HD-01(D1-V 영상 + GPX), HD-06, HD-12(블러·원본 삭제)
- v1.2 변경: `area=`에 지역 이름을 붙이면 오류(T-007 CR-T007-8), 원본 삭제 규칙 3-8(T-002 CR-4)
- 검사기: `python contracts/inbox.py _inbox/20261207_iph13mini` (예제: `contracts/examples/inbox/`)
- 세션 폴더 형식 자체는 `docs/adr/0001-session-format.md`

## 1. 폴더

```
PATCHWORK_data/sessions/_inbox/
  20261207_iph13mini/            # {YYYYMMDD}_{기기 토큰} — 날짜는 그날의 현지 날짜(정리용일 뿐, 시각 근거 아님)
    IMG_0412.MOV                 # 폰에서 받은 원본 그대로 (이름·내용 바꾸지 않음, zip 풀지 않음)
    261207140512.zip             # NeRFCapture zip도 그대로
    20261207_iph13mini_track.gpx # 그날 GPX 트랙(하나 이상, 이름 자유, 확장자 .gpx)
    memo.txt                     # 촬영 1건 = 1줄
```

- 기기 토큰: `iph13mini`, `s23` (다른 값은 경고). 같은 모델이 2대면 HUB가 `iph13mini-b`처럼 정한다.
- 하루·기기마다 폴더 하나. 같은 날 두 기기를 썼으면 폴더도 둘.
- **세션 ID·순번은 쓰지 않는다.** 변환기(T-002)가 붙인다(3장).
- 촬영 파일 확장자: `.zip`(NeRFCapture, 스파이크 내보내기), `.mov` `.mp4` `.m4v`(영상). 이 파일마다 메모 줄이 하나 있어야 한다.

## 2. 메모 한 줄 형식

```
file=IMG_0412.MOV scene=S1 method=M3 len=15 env=outdoor region=zz-misc area=lund tz=Europe/Stockholm stab=unknown who=p-3k9x2m7q start=14:03 note=D1-V 골목 시험
```

- UTF-8, 한 줄 = 촬영 1건. 빈 줄과 `#`로 시작하는 줄은 무시.
- `키=값`을 공백으로 구분. 값에는 공백을 넣지 않는다. **`note=`만 예외: 줄 끝까지가 값이고 맨 뒤에 둔다.**
- 키 순서는 자유(`note=` 제외). 같은 키를 두 번 쓰지 않는다.

| 키 | 필수 | 값 | meta.json으로 |
|---|---|---|---|
| `file` | ✓ | 같은 폴더의 촬영 파일 이름 | 원본을 `raw/{file}`로 복사, 종류 판별 |
| `scene` | ✓ | `S1`–`S12` | `scene_code` |
| `method` | ✓ | `M1`–`M3` | `method_code` |
| `env` | ✓ | `outdoor` · `indoor` | `environment` (장면 코드와 맞아야 함) |
| `region` | ✓ | `se-malmo` · `es-sapobla` · `kr-seoul` · `zz-misc` | `region_id` |
| `who` | ✓ | 가명 ID `p-` + 소문자·숫자 6–16자 | `contributor.pseudonym_id` |
| `len` | | `15` · `30` · `60` | `capture.target_duration_s` |
| `area` | `zz-misc`면 ✓ | **장소 이름만.** 영문·숫자·하이픈 자유 기재(예: `lund`, `jongno`, `old-town`). 대소문자 무관. 지역 이름을 앞에 붙이면 오류(아래) | `area_id = {region}-{area 소문자}` |
| `tz` | `zz-misc`면 ✓ | IANA 시간대(예: `Europe/Stockholm`) | `time.timezone` |
| `stab` | | `off` · `on` · `unknown` (영상의 흔들림 보정) | `capture.stabilization` (없으면 영상은 `unknown`) |
| `app` | | 촬영 앱 짧은 이름(예: `camera`, `blackmagic`, `nerfcapture`) | `app.name` 판별 보조 |
| `start` | | 현지 `HH:MM` | **시각 근거로 쓰지 않음.** 사람이 줄을 찾는 용도 |
| `note` | | 자유 문장(한글 가능), 맨 뒤 | `notes` |

- `seq=`, `date=`, `session=`, `device=`는 쓰지 않는다. 써도 무시하고 경고한다(변환기가 정함).
- 지명이 한글·특수 문자면 `area=`에는 로마자로, 원래 이름은 `note=`에.
- **`area=`가 지역 ID로 시작하면 오류다**(모든 지역, v1.2). 변환기가 지역을 붙이므로 `area=zz-misc-lund`는 `zz-misc-zz-misc-lund`가 된다. 검사기는 `E_INBOX_MEMO … 장소 이름만 쓰세요`와 고칠 값(`area=lund`)을 알려 준다. 변환기는 앞부분을 몰래 떼지 않는다(입력을 조용히 바꾸지 않음).

| 메모 | 결과 |
|---|---|
| `region=zz-misc area=lund` | OK → `area_id = zz-misc-lund` |
| `region=zz-misc area=zz-misc-lund` | 오류: `area=lund` |
| `region=es-sapobla area=es-sapobla-centre` | 오류: `area=centre` |
| `region=kr-seoul area=kr-seoul-jongno` | 오류: `area=jongno` |
| `region=zz-misc area=se-malmo-hamn` | 오류(다른 지역 ID도): `area=hamn` |

## 3. 변환기(T-002)가 하는 일

1. 메모 줄마다 세션 폴더 하나를 만든다.
2. **시각은 데이터 안에서만 정한다. 파일 이름(`YYMMddHHmmss.zip`의 주 기준 연도 `YY` 포함), 폴더 날짜, `start=`는 시각 근거로 쓰지 않는다.**
   - NeRFCapture zip: zip 안 프레임별 파일 시각(`images/N.png` 항목, 현지 시각, 2초 단위)을 ARKit `timestamp`에 맞춘다 → `clock_sync.method = file_mtime`, 시간대는 지역 레지스트리 또는 `tz=` → `time.timezone`에 기록. 시계 사진이 있으면 `clock_photo`로 바꾸거나 쌍을 추가한다.
   - 영상: 컨테이너 생성 시각(UTC) → `container_metadata`, `device_clock = video_pts`. GPX와 겹치는지 확인한다.
   - S23 스파이크 zip: 안의 `meta.json`의 `native_pair`를 그대로 쓴다.
3. `start_utc` = 첫 프레임의 UTC, `end_utc` = 마지막 프레임(영상은 영상 끝)의 UTC.
4. 세션 ID = `{start_utc의 UTC 날짜}_{폴더의 기기 토큰}_{seq}`. `seq`는 **같은 UTC 날짜·같은 기기에서 모든 지역을 통틀어** 다음 빈 번호(3자리). 상위 폴더는 `region`.
5. GPX: 그날 트랙을 `raw/`에 그대로 복사하고, 세션 시간 ±5분의 점을 `gps.csv`로 옮긴다.
6. 영상: `rgb/`에 프레임을 추출한다(ADR 0001 3.8: 기본 2 fps, 회전 메타데이터 적용, 원본 해상도). **모든 입력원의 프레임은 메모리에서 얼굴·번호판을 블러한 뒤에만 디스크에 쓴다**(HD-12, `privacy/blur_report.json`, ADR 3.12). 원본(`raw/`)과 함께 `raw/raw_manifest.json`을 쓴다.
7. `contracts/validate.py`를 통과해야 `sessions/{region}/`에 넣는다. 실패한 줄은 `_inbox`에 남기고 보고한다.
8. 처리한 줄은 그날 폴더의 `converted.csv`(`file,session_id,converter_version,converted_utc`)에 적는다.
9. **원본 삭제 (HD-12, v1.2)**: 블러 전 원본은 맥 밖으로 나가지 않는다. 변환·블러를 확인한 뒤 **7일 안에** `purge-raw --yes`로 세션 `raw/`의 촬영 미디어와 `_inbox`의 원본을 지운다. 블러 확인 뒤 7일 안에 삭제하고, 넘기면 경고가 뜬다. 지우기 전에 `raw/raw_manifest.json`의 SHA-256을 다시 확인하고, 매니페스트 항목은 `present: false`·`purged_utc`로 바꾼다(ADR 0001 3.12). 삭제 기록은 `admin/raw_purge_log.csv`. 원본이 모두 지워진 날 폴더는 `inbox_archive/`로 옮긴다(남겨 두면 `inbox.py --all`이 `E_INBOX_FILE`을 낸다).

## 4. 예

```
# 20261205_iph13mini/memo.txt
file=261205111503.zip scene=S3 method=M1 len=30 env=outdoor region=es-sapobla who=p-3k9x2m7q start=11:15 note=D1-N 파사드, 사람 적음
# 20261207_iph13mini/memo.txt
file=IMG_0412.MOV scene=S1 method=M3 len=15 env=outdoor region=zz-misc area=lund tz=Europe/Stockholm stab=unknown who=p-3k9x2m7q start=14:03 note=D1-V 골목 시험
```

→ `sessions/es-sapobla/20261205_iph13mini_001/`, `sessions/zz-misc/20261207_iph13mini_001/` (`contracts/examples/valid/sessions/`).
