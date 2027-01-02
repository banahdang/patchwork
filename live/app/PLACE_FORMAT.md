# 장소 형식: place.json 과 갤러리 백업 (F-005)

갤러리(`live/app/gallery.js`)가 내보내는 형식이다. 디지털 트윈 본체로 가져갈 때 이 문서를 기준으로 한다. 이름: `patchwork-place/1`. 항목을 더하는 것은 같은 번호로, 뜻을 바꾸거나 빼면 번호를 올린다.

- **좌표계**: WGS84 위도·경도(도), EPSG:4326. GeoJSON과 달리 `lat`, `lon`을 이름으로 적는다.
- **시각**: UTC, ISO 8601(`2026-12-30T13:03:11.000Z`). 모르면 `null`. 화면에는 기기의 시간대로 보인다.
- **3D의 크기와 방향은 모른다.** 점의 단위는 미터가 아니고, 메시 파일은 가장 긴 변을 정한 mm에 맞춘 것이다. 북쪽을 모르고 위쪽은 추정이다. `location`은 3D의 원점이 아니라 "이 근처에서 찍었다"는 한 점이다. 지도 위에 놓으려면 크기, 방향, 이동을 따로 맞춰야 한다.

## place.json

```json
{
 "schema": "patchwork-place/1",
 "id": "p3f0c…", "name": "마당",
 "crs": "EPSG:4326 (WGS84, degrees)", "time_zone": "UTC",
 "location": {"lat": 55.605, "lon": 13.0038, "alt_m": 12.3, "alt_reference": "ellipsoid", "h_acc_m": 7, "v_acc_m": 5,
              "source": "capture", "taken_utc": "2026-12-30T13:03:20.000Z", "chosen_from": 41, "spread_m": 18},
 "address": "", "tags": ["광장"], "note": "",
 "created_utc": "…", "changed_utc": "…",
 "scans": [{
   "id": "s91…", "name": "촬영 0:41", "note": "",
   "captured_utc": "2026-12-30T13:03:11.000Z", "captured_source": "camera",
   "processed_utc": "…", "added_utc": "…",
   "input": "camera", "model": "real", "made_up": false,
   "location": {"…": "이 스캔의 위치. 장소의 위치와 다를 수 있다"},
   "points": 48210,
   "geometry": {"scale": "unknown", "unit": "arbitrary", "note": "…"},
   "files": ["scans/s91…/points_shown.ply", "scans/s91…/files/map.ply"]
 }]
}
```

| 항목 | 값 |
|---|---|
| `location` | 모르면 `null` |
| `location.source` | `capture` 촬영 중 브라우저 위치 · `file` 영상·사진에 든 위치 · `here` "지금 내 위치" 버튼 · `manual` 직접 입력 |
| `alt_m`, `alt_reference` | `ellipsoid` WGS84 타원체 위(브라우저) · `sea_level` 해수면 위(사진 EXIF) · `unknown` 영상 파일, 직접 입력. **서로 수십 m 다를 수 있어 그대로 섞지 않는다** |
| `h_acc_m`, `v_acc_m` | 기기가 말한 오차(m). 모르면 `null`. 잰 정확도가 아니다 |
| `chosen_from`, `spread_m` | 위치가 여러 개였을 때만. 오차가 가장 작은 것 하나를 골랐고(같으면 먼저 온 것), 나머지 가운데 가장 먼 것까지의 거리 |
| `captured_source` | `camera` 이 화면에서 찍음 · `file` 시간대까지 적힌 시각 · `file_local` 시간대가 없어 기기의 시간대로 봄 · `file_header` MP4 머리글(`mvhd`). 편집·변환한 영상이면 그때의 시각일 수 있다 |
| `processed_utc` | 서버로 시험한 시각. 촬영 시각이 아니다 |
| `input` | `camera`, `video`, `photos`, `sample` |
| `model`, `made_up` | `real` 진짜 모델 · `stand` 시험 모델 서버 · `draft` 시안. 뒤의 둘은 `made_up: true`이고 3D가 그 장소의 것이 아니다 |
| `files` | 백업에만 있다. 이 `place.json`이 있는 폴더에서 본 경로 |
| `example` | 시안의 예시 장소일 때만 `true` |

파일 하나와 함께 받을 때("장소 정보 함께 받기")는 그 스캔 하나만 `scans`에 있다.

## 백업 ZIP (`patchwork-gallery/1`)

```
gallery.json                                 {"schema": "patchwork-gallery/1", "exported_utc", "places": [id, ...]}
places/<장소>/place.json
places/<장소>/scans/<스캔>/points_shown.ply   화면과 같은 점(x y z float32, r g b uint8). 다른 프로그램용이고 들여올 때는 읽지 않는다
places/<장소>/scans/<스캔>/files/…            서버가 만든 파일 그대로(map.ply, refined.ply, mesh.json, model_*.…, numbers.json. PROTOCOL.md)
places/<장소>/scans/<스캔>/record.json        화면을 되살리는 자료: 수치와, stream.bin 안의 자리(at, len)
places/<장소>/scans/<스캔>/stream.bin         서버가 보낸 3D 메시지를 이어 붙인 것(PROTOCOL.md의 map, preview, refined)
```

- 사진과 영상은 들어 있지 않다. **위치와 메모는 들어 있다.**
- 무압축, 한 파일에 최대 약 3.9 GB(ZIP64 아님). 다른 프로그램이 다시 묶은 것(deflate, 한 겹 더 든 폴더)도 읽는다.
- 들여올 때: 목차에 아는 이름만 읽고(다른 경로는 무시), 크기와 CRC를 맞춰 보고, 수와 글을 걸러 한 번 그려 본 뒤 저장한다. 같은 `id`의 스캔은 건너뛰되 기기에 3D나 결과 파일이 빠져 있으면 백업의 것으로 채우고, `files`에 적힌 결과 파일이 ZIP에 없으면 그 스캔을 깨진 것으로 본다. 같은 `id`의 장소는 기기에 있는 정보를 그대로 둔다.
