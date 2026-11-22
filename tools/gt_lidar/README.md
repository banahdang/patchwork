# tools/gt_lidar — 국가 항공 LiDAR 정답 다운로더 (T-004)

위경도 범위(중심+반경 또는 경위도 상자)를 주면 **스페인 PNOA-LiDAR**(사포블라)와 **스웨덴 Lantmäteriet Laserdata Nedladdning, skog**(말뫼)의 해당 타일을 찾고, 내려받고(가능한 경우), 범위로 잘라 **ETRS89 ECEF(= WGS84 ECEF, 1 m 수준)** 와 **로컬 ENU** 좌표로 변환한다. P0 복원 평가의 실외 기하 정답(C2C 지표)에 쓴다.

- 조사 기준일: 2026-11-21. 아래 표의 모든 값은 근거 URL에서 직접 확인했다. 확인하지 못한 항목은 **확인 필요**로 표시했다.
- 작업 공간과 맥 셸은 외부 다운로드가 막혀 있으므로, 이 도구는 **맥의 일반 터미널이나 GPU 서버**에서 실행한다.

---

## 1. 출처 조사 결과 (수용 기준 1)

### 1.1 스페인 — PNOA-LiDAR (사포블라, 마요르카)

| 항목 | 내용 | 근거 |
|---|---|---|
| 제공처 | 생산: Instituto Geográfico Nacional(IGN). 배포: Centro Nacional de Información Geográfica(CNIG) **Centro de Descargas** | [A1], [A2] |
| 제품명 | **LiDAR - 3ª Cobertura (2022-2025)** (CNIG 시리즈 코드 `LIDA3`). 이전판: LiDAR - 2ª Cobertura (2015-2021) (`LIDA2`) | [A1], [A3] |
| 사포블라 해당 촬영 | Illes Balears 3차: **2024-03 ~ 2024-05 비행, 점군 NPC03(고급 분류) 공개됨**. 2차: 2019-11 ~ 2020-02 비행(로트 BAL) | [A4], [A5] |
| 타일 체계 | 3차: **1 × 1 km**, 왼쪽 위 모서리가 km 정수가 되도록 자름. 2차: 2 × 2 km(일부 1 × 1 km) | [A1], [A6], [A3] |
| 파일 이름 | 3차 예: `PNOA_2021_CAT_259-4514_H31_NPC02.LAZ` (연도_로트_EEE-NNNN_H<UTM 구역>_분류수준). 2차 예: `PNOA_2019_CYL_C_352-4636_ORT-CLA-RGB.laz`. **EEE-NNNN이 북서(왼쪽 위) 모서리의 UTM km라는 것은 확인 필요** — 도구는 이 가정으로 타일 이름을 만들지만, 실제 선택·검증은 LAS 헤더 범위로 한다 | [A2], [A7], [A6] |
| 수평 좌표계 | 반도·발레아레스: **ETRS89, UTM 해당 구역** (발레아레스 = 31구역). EPSG 번호는 제공처가 적지 않으므로 도구가 **EPSG:25831** (ETRS89 / UTM zone 31N)로 대응시키고, 파일 헤더 CRS와 다르면 멈춘다 | [A1], [A2], [A8] |
| 높이 기준 | **정표고(orthometric)**. 지오이드 EGM08-REDNAP(EGM2008을 스페인에 맞춘 모델). 도구의 해석: 마요르카 = **EPSG:9392 "Mallorca height"**, 변환은 EPSG:9411 "ETRS89 to Mallorca height (1)" (격자 `es_ign_egm08-rednap.tif`, 정확도 0.05 m) | [A2], [A6], [A8], PROJ proj.db |
| 점 밀도 | 3차: **5 점/m² 이상**(전국 동일 목표), RMSE Z 10 cm. 2차 발레아레스(BAL): 1 점/m², RMSE z 0.15 m | [A1], [A9], [A5] |
| 파일 형식 | LAZ. 3차 = LAS 1.4 포인트 형식 8 (RGB+근적외선). 2차 = LAS 1.2 형식 3 | [A8], [A6], [A10] |
| 라이선스 | **CC BY 4.0과 호환되는 IGN 이용 허가** (Orden FOM/2807/2015). 의무는 출처·소유 표기 | [A11], [A12], [A2] |
| 출처 표기 문구 | 일반식 `«제품 식별자» «날짜» CC-BY 4.0 «생산자 표기»`, 파생물은 앞에 `Obra derivada de`. CNIG 화면의 라이선스 선택값은 `LiDAR-PNOA-cob3 - 2022-2025`. 도구가 기록하는 문구: **`LiDAR-PNOA-cob3 2022-2025 CC-BY 4.0 scne.es`**, 파생물 **`Obra derivada de LiDAR-PNOA-cob3 2022-2025 CC-BY 4.0 scne.es`**. 생산자 표기 `scne.es`는 IGN 허가서의 PNOA 예시에서 가져온 것이라 **확인 필요** (CNIG 다운로드 화면의 '인용 문구' 선택 결과로 최종 확인) | [A11], [A2], [A13] |
| 자동 다운로드 | **공식 API 없음.** CNIG 안내서는 웹 장바구니 + Java 일괄 다운로더(사용자 식별 필요)만 설명한다 → **수동 절차**(3.3장) | [A14] |

### 1.2 스웨덴 — Lantmäteriet Laserdata Nedladdning, skog (말뫼)

| 항목 | 내용 | 근거 |
|---|---|---|
| 제공처 | Lantmäteriet. 검색: **STAC API** `https://api.lantmateriet.se/stac-hojd/v1` (익명 검색 가능). 내려받기: Geotorget 계정 인증 | [B1], [B2], [B3] |
| 제품명 | **Laserdata Nedladdning, skog** (구 Laserdata Skog). STAC 컬렉션 `dsm-skoglig-copc`, 제목 "Laserdata Skog" | [B2], [B4], [B5] |
| 말뫼 해당 촬영 | 타일 `61625_3725_25`에 두 번: **2025-03-07 (스캔 25A003, 1.8 점/m²)**, 2018-11-27 (18A003, 1.2 점/m²). 기본값은 최신 | [B6] |
| 타일 체계 | **2.5 × 2.5 km**. 이름 `y<스캔>-<N/100>_<E/100>_25.copc.laz`, 예 `y25a003-61625_3725_25.copc.laz` = 남서 모서리 E 372500 / N 6162500 (STAC `proj:bbox` [372500, 6162500, 375000, 6165000]로 확인) | [B4], [B6] |
| 수평 좌표계 | **SWEREF 99 TM (EPSG:3006)** | [B4], [B5] |
| 높이 기준 | **RH 2000** (EPSG:5613). STAC의 `proj:code` = **EPSG:5845** (SWEREF99 TM + RH2000 height). 타원체고 변환 격자: SWEN17_RH2000 (`se_lantmateriet_SWEN17_RH2000.tif`) | [B4], [B6], PROJ proj.db |
| 점 밀도 | **1–2 점/m²** (제품 설명서). 말뫼 타일: 1.8(2025), 1.2(2018) — STAC `punkttathet` | [B4], [B6] |
| 파일 형식 | **COPC LAZ** (`application/vnd.laszip+copc`). 3차 스캔(2024~)은 LAS 1.4 | [B2], [B4] |
| 라이선스 | **CC BY 4.0** — STAC 컬렉션이 링크하는 이용 조건 v1.0 (2026-05-20, LM2026/077164). ⚠ 영문 제품 페이지는 아직 "CC0"라고 적고 있다 → 더 엄격한 **CC BY 4.0을 따른다** (01 문서 9.1의 "CC0" 표기는 변경 요청) | [B7], [B5] |
| 출처 표기 문구 | 이용 조건 3.1이 요구하는 네 가지: 데이터 출처 "Laserdata Nedladdning, skog", "©Lantmäteriet", 가공했다면 그 사실, "CC BY 4.0이 적용됨". 도구 기록: **`Laserdata Nedladdning, skog ©Lantmäteriet, CC BY 4.0`**, 파생물: **`Innehåller Laserdata Nedladdning, skog ©Lantmäteriet. Informationen har bearbetats (beskuren och koordinattransformerad). CC BY 4.0 gäller för Laserdata Nedladdning, skog.`** | [B7] |
| 자동 다운로드 | **가능.** STAC 검색 → 자산 URL(`https://dl1.lantmateriet.se/hojd/data/pointcloud/sls/...copc.laz`) → 사용자 이름·비밀번호 인증. 선행 조건: Geotorget에서 제품 주문(무료)으로 권한 획득. 인증 방식이 HTTP Basic인지는 **확인 필요** (안내서는 "사용자 이름과 비밀번호"라고만 적음) | [B3], [B6] |

### 1.3 근거 URL

- [A1] CNIG 제품 페이지 LiDAR 3ª Cobertura: https://centrodedescargas.cnig.es/CentroDescargas/catalogo.do?Serie=LIDA3
- [A2] CNIG 파일 상세(예): https://centrodedescargas.cnig.es/CentroDescargas/detalleArchivo?sec=13010017
- [A3] CNIG 제품 페이지 LiDAR 2ª Cobertura: https://centrodedescargas.cnig.es/CentroDescargas/catalogo.do?Serie=LIDA2
- [A4] PNOA-LiDAR 3차 지역별 현황: https://pnoa.ign.es/web/portal/pnoa-lidar/tercera-cobertura
- [A5] PNOA-LiDAR 2차 로트별 현황: https://pnoa.ign.es/web/portal/pnoa-lidar/segunda-cobertura
- [A6] LID3 분류 기술 사양: https://pnoa.ign.es/resources/archivos/EspTec/Especificaciones_tecnicas_clasificacion-LID3.pdf
- [A7] 2차 파일 이름 예(Zenodo README): https://zenodo.org/records/10039244/files/README.txt
- [A8] PNOA-LiDAR 기술 사양 표: https://pnoa.ign.es/web/portal/pnoa-lidar/especificaciones-tecnicas
- [A9] PNOA-LiDAR 개요(밀도·정확도): https://pnoa.ign.es/pnoa-lidar
- [A10] PNOA 점군 처리·배포 문서: https://pnoa.ign.es/resources/archivos/pdf/Procesado_distribucion_nubes_puntos_proyecto_PNOA-LiDAR.pdf
- [A11] IGN 이용 허가 조건: https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf
- [A12] Orden FOM/2807/2015: https://www.boe.es/boe/dias/2015/12/26/pdfs/BOE-A-2015-14129.pdf
- [A13] SCNE 표기 규칙: http://www.scne.es/productos_info.html
- [A14] CNIG 자동 다운로드 안내서: https://desarrolloweb.ign.es/CentroDescargasV3IHM/txtInfoDesc/ManualDescargaAutomatica_ES.pdf
- [B1] Lantmäteriet STAC 루트: https://api.lantmateriet.se/stac-hojd/v1/
- [B2] STAC 컬렉션: https://api.lantmateriet.se/stac-hojd/v1/collections/dsm-skoglig-copc
- [B3] STAC Browser 다운로드 안내서: https://www.lantmateriet.se/contentassets/6b85c93c6954407e855c896da5a415f2/guide_radiant_earth_laserdata_nedladdning_skog.pdf
- [B4] 제품 설명서: https://www.lantmateriet.se/globalassets/geodata/geodataprodukter/hojddata/pb_laserdata_nedladdning_skog.pdf
- [B5] 영문 제품 페이지: https://lantmateriet.se/en/geodata/geodata-products/product-list/laser-data-download-forest
- [B6] 말뫼 STAC 검색 결과: https://api.lantmateriet.se/stac-hojd/v1/collections/dsm-skoglig-copc/items?bbox=12.99,55.60,13.01,55.61&limit=20
- [B7] 이용 조건: https://www.lantmateriet.se/globalassets/geodata/geodataprodukter/anvandningsvillkor-for-laserdata-nedladdning-skog.pdf
- 지오이드 격자(PROJ CDN, 공개 라이선스): https://cdn.proj.org/es_ign_egm08-rednap.tif , https://cdn.proj.org/se_lantmateriet_SWEN17_RH2000.tif

---

## 2. 대상 영역과 필요한 타일 (수용 기준 2)

`python fetch.py plan --region <id>`가 계산한다 (테스트 `tests/test_tiles.py`로 고정).

| 지역 id | 중심 | 반경 | 데이터 | 원래 좌표계에서 중심 | 필요한 타일 |
|---|---|---|---|---|---|
| `es-sapobla` | 39.770 N, 3.023 E | 500 m | pnoa-cob3 | EPSG:25831 (501969.8, 4402230.2) | **4개** `501-4402`, `501-4403`, `502-4402`, `502-4403` (원이 x=502 km, y=4402 km 선을 모두 넘음) |
| `se-malmo` | 55.605 N, 13.000 E | 500 m | lm-skog | EPSG:3006 (374004.4, 6163933.4) | **1개** `61625_3725_25` (스캔 25a003 기본, 18a003 선택 가능) |

다른 영역: `--center LAT,LON --radius M --dataset pnoa-cob3|pnoa-cob2|lm-skog --name <id>` 또는 `--bbox MIN_LON,MIN_LAT,MAX_LON,MAX_LAT`.

---

## 3. 설치와 실행 (수용 기준 5)

### 3.1 설치 (맥 터미널 또는 GPU 서버, 한 번만)

```bash
cd patchwork/tools/gt_lidar
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock   # 검증한 정확한 버전 (Python 3.12/3.13). 3.11이면 requirements.txt
python fetch.py grids          # 지오이드 격자 2개를 PROJ 사용자 폴더로 (cdn.proj.org, 안 되면 GitHub PROJ-data)
python fetch.py grids --check  # 두 격자 모두 available 이어야 함 (FR-1)
python -m pytest               # 실제 격자가 있으면 공식 지오이드 검사점·QA 기대 범위 검사도 함께 돈다
```

- `requirements.lock`: 테스트가 통과한 정확한 버전(pyproj 3.8.0 = PROJ 9.8.1). PROJ 버전이 바뀌면 PROJ가 고르는 변환 연산이 달라질 수 있으므로 정답 생성에는 lock을 권장한다. `requirements.txt`는 하한·상한 범위.
- 격자 sha256(2026-11-21 S5·QA 확인): `es_ign_egm08-rednap.tif` d1758a58…85df58, `se_lantmateriet_SWEN17_RH2000.tif` c5160019…a5a3. 다르면 `grids`가 알려 준다.

출력 기본 경로: `$PATCHWORK_DATA/gt_lidar/<region>/`, `PATCHWORK_DATA`가 없으면 `~/Claude/PATCHWORK_data/gt_lidar/<region>/`. 다른 곳이면 `--out-root /path/to/Claude/PATCHWORK_data/gt_lidar`.

### 3.2 말뫼 — 자동 (Lantmäteriet)

1. (한 번만) https://geotorget.lantmateriet.se 에서 계정을 만들고 **"Laserdata Nedladdning, skog"** 를 주문(무료)해 권한을 받는다 [B3].
2. 실행:

```bash
export LM_USERNAME='geotorget-사용자명'
export LM_PASSWORD='비밀번호'          # 또는 --lm-user 로 실행 시 입력
python fetch.py plan --region se-malmo --online   # STAC 검색만 (인증 불필요)
python fetch.py run  --region se-malmo            # 검색 → 최신 스캔 다운로드 → 자르기·변환
# 2018 스캔을 원하면: python fetch.py run --region se-malmo --scan 18a003
```

인증이 실패하면(HTTP 401/403) 도구가 Geotorget 주문 여부를 확인하라고 알려 준다. 그래도 안 되면 [B3]의 STAC Browser 절차로 받아 `python fetch.py import --region se-malmo --from ~/Downloads` 후 `clip`.

### 3.3 사포블라 — 수동 다운로드 (PNOA, 자동 API 없음)

`python fetch.py plan --region es-sapobla` 를 실행하면 `<out>/es-sapobla/MANUAL_DOWNLOAD.md`에 타일 목록과 아래 절차가 좌표와 함께 만들어진다.

1. https://centrodedescargas.cnig.es/CentroDescargas/catalogo.do?Serie=LIDA3 (제품 "LiDAR - 3ª Cobertura (2022-2025)")를 연다.
2. 'Regístrate'로 무료 가입·로그인한다 (CNIG 안내서: 사용자 식별 없이는 내려받기 불가 [A14]).
3. 검색 조건 **Ámbito → Coordenadas** 에서 'Geográficas ETRS89'(경도 E, 위도 N) 또는 'UTM ETRS89 huso 31'(x, y)을 고르고 타일 중심 좌표를 넣는다. 사포블라 4개 타일 중심(UTM 31): (501500, 4401500), (501500, 4402500), (502500, 4401500), (502500, 4402500). 또는 **Municipio → Sa Pobla**.
4. **Temática** 에서 "Clasificación avanzada (NPC03)"을 고른다(연도가 여러 개면 발레아레스 비행 연도 2024부터; 연도 표기의 의미는 확인 필요). 없으면 NPC02.
5. 목록에서 이름에 `501-4402`, `501-4403`, `502-4402`, `502-4403`과 지역 약어가 들어간 LAZ를 찾는다(‘Localizar en mapa’로 위치 확인). 이름 규칙이 남서 모서리 기준이면 북쪽 값이 1 작은 이름(`…-4401`, `…-4402`)일 수 있다 — 좌표 검색 결과에 나온 파일을 받으면 된다.
6. 파일마다 장바구니(Añadir a la cesta) → 'Iniciar descarga' → 이용 설문 → 라이선스(LiDAR-PNOA-cob3) 확인 → 내려받기.
7. 가져오기와 자르기:

```bash
python fetch.py import --region es-sapobla --from ~/Downloads   # LAS 헤더 범위로 겹치는 파일만 복사
python fetch.py fetch  --region es-sapobla                      # 빠진 타일이 있으면 종료 코드 2
python fetch.py clip   --region es-sapobla
```

### 3.4 자주 쓰는 옵션

| 옵션 | 뜻 |
|---|---|
| `--frames native,ecef,enu` | 만들 출력 (기본 셋 다) |
| `--drop-classes 7,18` / `--keep-classes 2,6` | 분류 필터 (기본: 잡음 등급만 제거 — PNOA 7, Lantmäteriet 7·18). withheld 플래그 점은 항상 제거 |
| `--enu-origin LAT,LON,H` | ENU 원점 (기본: 영역 중심, 타원체고 0) |
| `--itrf2020-epoch 2026.9` | ECEF를 ITRF2020(관측 시점)으로도 옮김 — 폰 GNSS 절대 위치 평가용 (아래 4.3) |
| `--geoid-grid PATH` | 지오이드 격자 파일을 직접 지정 |
| `--proj-network` | 격자를 미리 받지 않고 PROJ가 필요할 때 CDN에서 가져오게 함 |
| `--allow-partial` | 영역이 100% 덮이지 않아도 진행 (경고 기록) |
| `--no-geoid` | 디버그 전용. 높이가 지오이드 기복(35–50 m)만큼 틀림 — 정답으로 쓰지 말 것 |
| `--no-qc` | `qc/*_points_lonlat.geojson`(FR-8 겹침 확인용 표본)을 만들지 않음 |

종료 코드: 0 성공, 2 타일 없음/덮임 부족, 3 지오이드 격자 없음·읽기 실패(네트워크로 받기 실패, 영역을 덮지 않는 격자), 4 Lantmäteriet 인증 실패, 5 `check-coverage`에서 정답 영역 밖 촬영 있음.

`fetch`(PNOA)는 빠진 타일마다 원래 좌표 범위·중심 경위도와 "남서 모서리 규칙이면 이름은 …"을 함께 보여 준다. `raw/`에 계획한 이름의 파일이 있는데 다른 범위를 담고 있으면 "없음"이 아니라 **NAMING RULE MISMATCH SUSPECTED(이름 규칙 불일치 의심)** 로 표시한다.

### 3.5 정답 영역이 촬영 위치를 덮는지 확인 — `check-coverage` (FR-0)

```bash
python fetch.py check-coverage                       # $PATCHWORK_DATA/sessions/{region}/*/ 와 sessions/_inbox/*/ 를 모두 검사
python fetch.py check-coverage --region es-sapobla   # 한 지역만
python fetch.py check-coverage --gps track.gpx --region se-malmo   # 파일 하나 (gps.csv 또는 GPX)
python fetch.py check-coverage --gps sites.csv --region es-sapobla --each-point   # 촬영 전: 계획 장소 목록(lat,lon 한 줄씩)
```

- 지역 ID와 정답 출처는 **`contracts/regions.json`(T-001 v1.1)이 원본**이다(`gt_lidar`: `pnoa` / `lantmateriet` / `none`). `zz-misc`·`kr-seoul`은 `none`이라 "no_gt"로 표시한다. 저장소 밖에서 돌리면 같은 내용의 내장 사본을 쓴다(`--regions`로 지정 가능).
- 세션: `meta.json`의 `time.start_utc`에 가장 가까운 `gps.csv` 점(또는 `gps.start_point`)을 시작점으로, 촬영 시간(`start_utc`–`end_utc`) 안의 점을 궤적으로 쓴다. 실내 세션은 건너뛴다.
- `_inbox`: 메모 줄의 `start=`(현지 시각)와 지역 시간대로 GPX에서 ±5분 점을 골라 **대략** 검사한다(정확한 시각은 T-002 변환기가 정함). `start=`가 없으면 그날 GPX 전체로 본다.
- 판정: **ok** = 시작점 둘레 150 m 원(P0 평가가 세션마다 자르는 범위, p0_eval 5.5; `--margin`)과 촬영 중 GPS 점이 모두 정답 영역 안 / **partial** = 일부만 안 / **outside** = 시작점이 밖 / **no_gps** = GPS 없음 / no_gt / indoor. partial·outside·no_gps가 있으면 종료 코드 5.
- 정답 영역 = `<out-root>/<region>/` 와 `<out-root>/<region>-*/` 폴더의 `meta.json`(만든 것) 또는 `tile_plan.json`(계획한 것). 본 영역 폴더가 아직 없으면 프리셋 원(반경 500 m)도 넣는다.
- 밖이면 덮는 원을 만드는 명령을 제안한다(예: `python fetch.py plan --center 39.770000,3.046000 --radius 200 --dataset pnoa-cob3 --name es-sapobla-20261205-iph13mini-003`). 그 폴더에서 `fetch`/`import` → `clip`을 하면 다음 검사부터 자동으로 포함된다.
- 결과는 `<out-root>/coverage_check.json`에도 쓴다.

---

## 4. 처리 내용

### 4.1 흐름

`plan`(타일 계산) → `fetch`/`import`(원본을 `raw/`에 둠) → `clip`:

1. 파일 선택: 타일마다 최신 촬영 1개(`--scan`/`--year`로 지정 가능). 파일 이름의 타일 범위와 LAS 헤더 범위가 맞는지 검사(`naming_check`) — PNOA 이름 규칙 가정을 실제 파일로 확인하는 장치.
2. 헤더 CRS 검사: 데이터셋 정의(EPSG:25831 / EPSG:3006)와 다르면 멈춤.
3. 덮임 검사: 영역을 5 m 간격으로 표본화해 입력 타일이 100% 덮는지 확인. 아니면 멈추고 빠진 범위를 알림.
4. 점 단위 변환(청크 단위): 원래 좌표 (x, y, H) → ETRS89 (경도, 위도, 타원체고 h = H + N) → ECEF → ENU. 그 전에 영역 중심 한 점을 먼저 변환해, 지오이드 격자를 읽지 못하면(네트워크로 받기 실패, 영역을 덮지 않는 격자) 원인을 적은 메시지와 종료 코드 3으로 바로 멈춘다.
5. 자르기: 원 = 영역 중심 ENU 평면의 수평 거리 ≤ 반경, 상자 = 경위도 범위.
6. 출력 + `meta.json` + `attribution.json`.

### 4.2 출력 폴더

```
<out-root>/<region>/
  tile_plan.json            타일 계획 (PNOA는 MANUAL_DOWNLOAD.md 도 생성)
  raw/                      원본 타일 (그대로), Lantmäteriet는 stac_items.json 포함
  clip/<region>_<dataset>_r500_native.laz   원래 좌표계(EPSG:25831+9392 / EPSG:5845), 원래 정수 좌표 그대로
  clip/<region>_<dataset>_r500_ecef.laz     ETRS89 지구중심 직교(EPSG:4936), 0.1 mm 양자화
  clip/<region>_<dataset>_r500_enu.laz      영역 중심 ENU (CRS 없음; 원점·회전행렬은 VLR "PATCHWORK"와 meta.json)
  qc/<region>_<dataset>_r500_points_lonlat.geojson   지면(2)·건물(6)·미분류(1) 표본 경위도 (분류마다 최대 1만 점) — FR-8 OSM 건물 윤곽 겹침용
  meta.json                 입력(sha256·헤더·이름 검사), 덮임, 점 수·남은 분류별 수, 분류 필터, 변환 PROJ 정의, 지오이드 기복 통계,
                            정표고 통계(height_sanity), ENU 정의(up_axis 설명 포함), first_run_checks(FR-2~FR-8 자동 판정), 버전
  attribution.json          라이선스·출처 표기·가공 내역·입력 파일 해시 (자동 기록, 수용 기준 4)
```

`clip`은 끝에 `first_run_checks`를 화면에 찍는다: `ok` / `check`(정답으로 쓰기 전에 사람이 볼 것) / `manual`(지형도·OSM 겹침처럼 사람이 확인).

모든 출력은 LAS 1.4 (입력이 LAS 1.2면 형식 6/7로 올림), 추가 차원(extra bytes)·RGB·GPS 시간 등 속성 보존.

### 4.3 좌표계 메모 (QA가 볼 것)

- **높이**: 두 출처 모두 정표고/정규고다. ECEF로 가려면 지오이드가 꼭 필요하다. PROJ는 격자가 없으면 **조용히 지오이드를 빼고(ballpark)** 변환한다(마요르카에서 약 49 m 오차). 이 도구는 이를 감지해 `GeoidGridMissing`으로 멈춘다(테스트로 확인).
- **ETRS89 vs WGS84**: EPSG는 ETRS89→WGS84를 1 m 정확도의 항등 변환(EPSG:1149)으로 정의한다. 그래서 ECEF 출력은 ETRS89로 표기하고 "WGS84 ECEF와 1 m 이내"로 문서화했다. 실제로는 2026년 기준 판 운동으로 ITRF와 약 0.8–1.0 m 차이 → 폰 GNSS(WGS84 ≈ ITRF, 현재 시점)로 위치를 잡은 복원의 **절대 위치 오차**를 볼 때는 `--itrf2020-epoch`를 쓴다(국가 ETRS89 실현 ≈ ETRF2000 가정, cm 수준). ICP로 맞춘 뒤 재는 C2C에는 영향 없음.
- **반경의 정의**: 영역 중심(타원체고 0)의 ENU 평면 수평 거리. 투영 평면 거리와 축척계수(0.9996–0.9998)만큼 다르므로 투영 좌표로 자르지 않는다.
- **ENU의 높이(u)는 타원체고 기준이다(정표고 아님).** 원점 기본값이 (영역 중심, 타원체고 0 m)라서 u ≈ 타원체고 h = H + N 이다(500 m 안에서 지구 곡률 차이 약 2 cm). 즉 사포블라 지면은 u ≈ H + 48.95 m, 말뫼는 u ≈ H + 35.70 m. 정표고가 필요하면 native LAZ(z = H)를 쓰고, 지면 근처를 0으로 두고 싶으면 `--enu-origin LAT,LON,H_ELL`(예: 사포블라 지면 H가 약 10 m라면 10 + 48.95 ≈ 59 → `--enu-origin 39.770,3.023,59`)을 준다. 같은 설명이 `meta.json`의 `enu_frame.up_axis`와 ENU LAZ의 VLR에도 들어 있다.
- 지오이드 기복 기대값(**QA가 실제 PROJ 격자로 잰 값**, 반경 500 m 평균): **사포블라 48.94–48.96 m**(평균 48.951), **말뫼 35.69–35.71 m**(평균 35.701). 공식 점 대조: IGN 측지점 Son Fe N = 316.012 − 267.116 = 48.896 m(격자 48.8948 m), Lantmäteriet 검사점 15번 N = 35.2955 m(격자 일치). 프리셋 영역이면 `clip`이 FR-2로 자동 판정한다(실제 격자 테스트 `test_real_grid_geoid_in_qa_range`).
- **메모리**: 남는 점 하나에 약 300 B(QA 측정, 1,600만 점 읽기 / 311만 점 남김에 978 MB). PNOA 3차(전체 반사 10–20 점/m²)면 반경 500 m에 800만–1,600만 점 → 약 2.5–5 GB. **반경 1 km 이상은 4배 이상**이므로 나눠서 돌린다.

---

## 5. 검증 (수용 기준 3)

```bash
python -m pytest -q        # 작업 공간 결과(재작업 1): 격자 없음 67 passed, 4 skipped / 실제 격자 67 passed, 4 skipped
```

두 구성에서 건너뛰는 테스트가 서로 다르다(격자가 있어야 도는 것 4개 ↔ 격자가 없어야 도는 것 4개). 71개 모두 한 구성 이상에서 통과한다.

| 파일 | 확인하는 것 |
|---|---|
| `tests/test_transform.py` | **알려진 기준점**: IGN 측지점 Son Fe(ETRS89 경위도 → UTM31, 1 mm 표기, 축척계수 일치), Lantmäteriet SWEREF 99 13 30 검사점 3개(< 0.6 mm), Lantmäteriet Gauss–Krüger 계산 예(< 0.01 mm), EPSG 지침 7-2 지구중심 예(cm 표기), IGN ERGNSS MALL 관측소 로그(축·부호 확인). **pyproj 왕복**: 원래 좌표 → 경위도·타원체고 → ECEF → 역변환, 두 지역 각 2000점 **최대 오차 < 1 mm**. ENU를 PROJ `topocentric`와 비교(< 1 µm). 합성 지오이드로 h = H + N 정확히(< 1 mm). 격자 없을 때 ballpark 대신 오류. 실제 격자가 있으면 Son Fe(±0.10 m)와 SWEN17 검사점 15(±2 mm) |
| `tests/test_clip.py` | laspy로 만든 **합성 LAZ** 타일(사포블라 4개, 말뫼 1개)로 끝까지 실행. 독립 구현(해석적 지오이드 + PROJ topocentric)으로 계산한 기대 점 집합과 **정확히 같은 점**이 남는지, ECEF 높이·위치 오차 < 1 mm, ENU 오차 < 1 mm, 잡음·withheld 제거, 추가 차원 보존, LAS 1.2 입력 승격, 타일 누락 시 멈춤, 헤더 CRS 불일치 시 멈춤, 최신 스캔 선택, 경위도 상자 |
| `tests/test_tiles.py` | 두 지역 타일 계산, 원과 만나지 않는 모서리 타일 제외, 이름 해석 |
| `tests/test_stac.py` | 실제 STAC 응답을 본뜬 가짜 HTTP로 검색·페이지 넘김·최신 선택·인증 헤더·401 안내 |
| `tests/test_cli.py` | plan → fetch(누락 코드 2) → import(헤더로 거르기) → clip → attribution.json 내용, 격자 없을 때 코드 3, ITRF 옵션, PROJ 사용자 폴더 격자 인식 |
| `tests/test_coverage_check.py` | FR-0 `check-coverage`: 세션(ok·partial·outside·no_gps·indoor·no_gt, manual_start_point, 촬영 전 이동 점 무시), `_inbox`(메모 start= ±5분, 하루 궤적), GPX 파일, 종료 코드 5와 보고서, 제안한 `plan`을 실행하면 해결되는지, T-001 예제 세션이 덮이는지, `contracts/regions.json`과 지역 ID·정답 출처 일치 |
| `tests/test_first_run.py` | meta의 first_run_checks·정표고 통계·분류별 수·QC GeoJSON·ENU up_axis, STAC 점 수 대조, 실제 격자로 QA 기대 범위(48.94–48.96 / 35.69–35.71 m), 잘못된 격자·PROJ 네트워크 실패 → 코드 3과 원인 메시지(트레이스백 없음), 남서 규칙 이름 탐지·"이름 규칙 불일치 의심" 표시, 격자 미러 대체 |

QA 독립 재측정용: `gtlidar/synthetic.py`(합성 타일·GTX 지오이드 생성기)를 그대로 쓸 수 있다.

---

## 6. 첫 실행 점검 목록 (FR-0~FR-10, 실데이터를 정답으로 쓰기 전)

S8 QA 검수 1회차 7장의 목록이다. **모두 확인되기 전에는 정답으로 쓰지 않는다.** "자동"은 도구가 판정해 `meta.json`의 `first_run_checks`(또는 `coverage_check.json`)에 적는 항목이다.

| ID | 확인 | 기대 | 어디서 | 자동 |
|---|---|---|---|---|
| FR-0 | **촬영 위치가 정답 영역 안인가** (T-008 S1~S4 핵심 실외 세션) | 모든 실외 P0 세션의 시작점 둘레 150 m와 촬영 중 GPS가 영역 안. 밖이면 제안된 `plan --center/--radius`로 영역 추가 | 촬영 전: 계획 장소로 `check-coverage --gps sites.csv --each-point`. 촬영 후: `check-coverage` (3.5) | 자동 (종료 코드 5) |
| FR-1 | 지오이드 격자 | 두 격자 모두 available | `fetch.py grids --check` | 자동 (종료 코드 3) |
| FR-2 | `transform.geoid_undulation_m` | **사포블라 48.94–48.96 m**(평균 48.951), **말뫼 35.69–35.71 m**(평균 35.701). 다른 영역은 나라별 상식 범위(스페인 35–60, 스웨덴 15–45 m) | meta.json | 자동 |
| FR-3 | `warnings` | 빈 목록(헤더 CRS 없음·이름 불일치 경고 없음) | meta.json | 자동 |
| FR-4 | `inputs[].file_crs_horizontal_epsg`, `naming_check` | 25831 / 3006, `consistent`. PNOA가 `consistent_sw_rule`이면 이름 규칙이 남서 모서리 → 정답은 유효, README·계획 이름만 고침 | meta.json | 자동 |
| FR-5 | 입력 헤더 | PNOA: LAS 1.4, 포인트 형식 8. Lantmäteriet: COPC, 점 수 = STAC `pc:count`(2025 스캔 15,707,967) | meta.json `inputs` | 자동 |
| FR-6 | 밀도·잡음 비율 | PNOA ≥ 5 점/m². Lantmäteriet 1–2.5 점/m²(QA 기대; 타일 평균이 전체 반사 기준 2.51이라 도시 중심은 조금 넘을 수 있음 — 자동 판정 상한은 2.5, 넘으면 `check`로 보고 사람이 판단). 잡음 클래스(7, 18) 제외 ≤ 5 % | meta.json | 자동 |
| FR-7 | **지반 높이 상식 검사**: 지면(분류 2) 정표고 H 중앙값을 지형도 표고와 비교 | 차이 < 2 m (QA 참고: 사포블라 시가지 10 m대, 말뫼 구시가 수 m대 — 지형도로 확인). 수십 m 차이면 높이 기준 혼동 | `meta.height_sanity.ground_H_m` + 지형도(CNIG/IGN, Lantmäteriet Min karta) | 값만 자동, 비교는 사람 |
| FR-8 | **수평 절대 위치**: 건물(PNOA 분류 6, Lantmäteriet는 건물 분류가 없어 미분류 1) 표본을 OSM 건물 윤곽과 겹쳐 봄 | 윤곽 대비 < 1 m | `qc/*_points_lonlat.geojson`을 QGIS에서 OpenStreetMap 배경과 함께 열기 → 그림 저장 | 표본만 자동 |
| FR-9 | 타일 이음매 | 사포블라 4타일 경계에 빈 띠·이중 띠 없음 | ENU LAZ를 CloudCompare 등으로 | 사람 |
| FR-10 | 출처·시점 | `attribution.json`의 PNOA 제품 식별자를 CNIG 화면 문구와 대조. 스캔 연도(PNOA 2024, Lantmäteriet 2025)를 P0 촬영 시점(2026-12)과 함께 기록 → 그 사이 변화(공사 등)는 C2C 강건 통계로 처리 | attribution.json | 사람 |

참고: Lantmäteriet 점 밀도(약 1.8 점/m²)는 성기므로 P0 C2C는 **점-면 거리**를 기본으로 한다(`qa/metric_validation_plan.md` C2b, T-003 반영).

### 6.1 한계와 확인 필요

1. **PNOA 파일 이름의 좌표 = 북서 모서리** — 가정. 첫 실데이터에서 FR-4가 판정한다. 남서 규칙이면 `naming_check = consistent_sw_rule`, `fetch`가 남서 규칙 이름을 알려 준다(정답 자체는 헤더 범위로 처리되므로 유효).
2. PNOA 출처 표기의 생산자 부분 `scne.es`와 제품 식별자 문자열 — CNIG 다운로드 화면의 인용 문구로 최종 확인(FR-10).
3. 발레아레스 3차 파일 이름의 연도·로트 표기(2024 / BAL 추정)와 CNIG 'Temática' 연도의 의미.
4. Lantmäteriet 다운로드 인증 방식(HTTP Basic 가정)과 다른 호스트로의 리디렉션 여부 — 첫 실행에서 확인.
5. Lantmäteriet 라이선스 표기 불일치(영문 페이지 CC0 vs 이용 조건 CC BY 4.0) — CC BY 4.0을 따름.
6. 입력 타일끼리 포인트 형식이나 추가 차원이 다르면 멈춘다(사포블라·말뫼는 각각 한 촬영이라 해당 없음).
7. 실제 LiDAR 데이터로는 아직 돌려 보지 않았다(작업 공간에서 외부 접속 불가). 실제 지오이드 격자로는 테스트했다(재작업 1).
8. `check-coverage`의 `_inbox` 검사는 메모의 `start=`(사람이 적은 현지 시각)에 기대는 **사전 점검**이다. 확정 판정은 T-002 변환 뒤 `sessions/` 검사로 한다.
