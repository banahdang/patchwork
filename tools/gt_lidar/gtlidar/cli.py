"""Command line interface (run from a Mac / GPU-server terminal with internet access).

    python fetch.py plan  --region es-sapobla
    python fetch.py fetch --region se-malmo          # Lantmäteriet: automatic (needs LM_USERNAME/LM_PASSWORD)
    python fetch.py import --region es-sapobla --from ~/Downloads   # PNOA: after manual download
    python fetch.py clip  --region es-sapobla
    python fetch.py run   --region se-malmo          # plan + fetch + clip
    python fetch.py grids                            # geoid grids (once per machine)
"""

from __future__ import annotations

import argparse
import getpass
import glob
import json
import os
import shutil
import sys
from datetime import datetime, timezone

from pyproj import Transformer

from . import __version__
from . import attribution, grids, stac
from .aoi import AOI, plan_tiles
from .clip import ClipOptions, CoverageError, clip, inspect_file, select_inputs
from .crs import GEOG2D, GeoidGridMissing
from .sources import DATASETS, REGIONS, resolve

EXIT_MISSING_TILES = 2
EXIT_GEOID = 3
EXIT_AUTH = 4
EXIT_COVERAGE = 5


def default_data_base() -> str:
    return os.environ.get("PATCHWORK_DATA") or os.path.join(os.path.expanduser("~"), "Claude",
                                                            "PATCHWORK_data")


def default_out_root() -> str:
    return os.path.join(default_data_base(), "gt_lidar")


# --------------------------------------------------------------------------
# argument handling
# --------------------------------------------------------------------------

def _add_common(p: argparse.ArgumentParser):
    g = p.add_argument_group("area")
    g.add_argument("--region", choices=sorted(REGIONS), help="preset region (centre + 500 m)")
    g.add_argument("--center", help="LAT,LON (decimal degrees, ETRS89 ~ WGS84)")
    g.add_argument("--radius", type=float, help="radius in metres (default 500 with --center)")
    g.add_argument("--bbox", help="MIN_LON,MIN_LAT,MAX_LON,MAX_LAT instead of a circle")
    g.add_argument("--name", help="folder / region id for a custom area")
    g.add_argument("--dataset", choices=sorted(DATASETS),
                   help="dataset (default: preset's; pnoa-cob3 / lm-skog)")
    g.add_argument("--utm-zone", type=int, help="PNOA only: override UTM zone")
    g.add_argument("--vertical-epsg", type=int, help="PNOA only: override vertical CRS")
    p.add_argument("--out-root", default=default_out_root(),
                   help="root folder; data goes to <out-root>/<region>/ "
                        "(default: $PATCHWORK_DATA/gt_lidar or ~/Claude/PATCHWORK_data/gt_lidar)")


def _resolve_area(a):
    if a.region:
        preset = REGIONS[a.region]
        radius = a.radius or preset.radius_m
        aoi = AOI.circle(preset.center_lat, preset.center_lon, radius)
        region_id = a.name or (a.region if radius == preset.radius_m else f"{a.region}-r{radius:g}")
        dataset = a.dataset or preset.dataset
    elif a.center or a.bbox:
        if not a.dataset:
            raise SystemExit("--dataset is required with --center/--bbox")
        if a.bbox:
            vals = [float(v) for v in a.bbox.split(",")]
            aoi = AOI.from_bbox(*vals)
        else:
            lat, lon = (float(v) for v in a.center.split(","))
            aoi = AOI.circle(lat, lon, a.radius or 500.0)
        region_id = a.name or "custom"
        dataset = a.dataset
    else:
        raise SystemExit("give --region or --center/--bbox")
    src = resolve(dataset, aoi.center_lat, aoi.center_lon, a.utm_zone, a.vertical_epsg)
    region_dir = os.path.join(os.path.expanduser(a.out_root), region_id)
    return aoi, src, region_id, region_dir


# --------------------------------------------------------------------------
# plan
# --------------------------------------------------------------------------

def make_plan(aoi, src, region_id, region_dir, online=False, session=None) -> dict:
    tiles = plan_tiles(aoi, src)
    to_geo = Transformer.from_crs(src.horizontal_crs, GEOG2D, always_xy=True)
    rows = []
    for t in tiles:
        cx, cy = (t.min_x + t.max_x) / 2, (t.min_y + t.max_y) / 2
        lon, lat = to_geo.transform(cx, cy)
        row = t.as_dict()
        row["center_native"] = [cx, cy]
        row["center_lonlat"] = [round(lon, 6), round(lat, 6)]
        if src.dataset.source == "pnoa":
            sep = "_"
            row["expected_filename_glob"] = (f"PNOA{sep}*{sep}{t.key}{sep}H{src.utm_zone:02d}"
                                             f"{sep}NPC0*.LAZ" if src.key == "pnoa-cob3" else
                                             f"PNOA{sep}*{sep}{t.key}{sep}ORT-CLA-*.LAZ")
        rows.append(row)
    plan = {
        "schema": "patchwork.gt_lidar.plan/v1",
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": f"gt_lidar {__version__}",
        "region_id": region_id,
        "dataset": src.key,
        "dataset_title": src.dataset.title,
        "horizontal_crs": src.horizontal_crs,
        "native_crs": src.compound_crs,
        "geoid_grid": src.geoid_grid,
        "tile_size_m": src.dataset.tile_size_m,
        "tile_naming": src.dataset.tile_naming,
        "aoi": aoi.as_dict(),
        "aoi_native_bounds": list(aoi.native_bounds(src.horizontal_crs, margin_m=0.0)),
        "aoi_lonlat_bounds": list(aoi.lonlat_bounds()),
        "tiles": rows,
        "automatic_download": src.dataset.auto_download,
    }
    if src.dataset.source == "pnoa":
        plan["tile_key_assumption"] = ("EEE-NNNN = upper-left (NW) corner in UTM km - "
                                       "unverified, every file is re-checked by header bounds")
    if online and src.dataset.source == "lantmateriet":
        items = stac.search(aoi.lonlat_bounds(margin_deg=0.001), session=session)
        nb = aoi.native_bounds(src.horizontal_crs, margin_m=0.0)
        items = [i for i in items if stac.intersects(i, nb)]
        plan["stac_items"] = [i.as_dict() for i in items]
        plan["stac_selected_latest"] = {k: v.id for k, v in stac.select(items).items()}
    os.makedirs(region_dir, exist_ok=True)
    with open(os.path.join(region_dir, "tile_plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    if src.dataset.source == "pnoa":
        write_manual_pnoa(plan, region_dir, src)
    return plan


def write_manual_pnoa(plan: dict, region_dir: str, src) -> str:
    cat = "LIDA3" if src.key == "pnoa-cob3" else "LIDA2"
    product = ("LiDAR - 3ª Cobertura (2022-2025)" if src.key == "pnoa-cob3"
               else "LiDAR - 2ª Cobertura (2015-2021)")
    c = plan["aoi"]
    lines = [
        f"# {plan['region_id']} — PNOA LiDAR 수동 다운로드 절차 (자동 생성)",
        "",
        f"- 제품: **{product}** ({plan['dataset']})",
        f"- 영역: 중심 {c['center_lat']:.6f}N, {c['center_lon']:.6f}E"
        + (f", 반경 {c['radius_m']:g} m" if c.get('radius_m') else ""),
        f"- 좌표계: {plan['native_crs']} (ETRS89 / UTM {src.utm_zone}N + 정표고)",
        f"- 필요한 타일 {len(plan['tiles'])}개 (1 km 격자, 이름의 EEE-NNNN = UTM km, 북서 모서리 가정):",
        "",
        "| 타일 코드 | 기대 파일 이름 | 타일 중심 UTM (x, y) | 타일 중심 경위도 |",
        "|---|---|---|---|",
    ]
    for t in plan["tiles"]:
        cx, cy = t["center_native"]
        lon, lat = t["center_lonlat"]
        lines.append(f"| {t['key']} | `{t.get('expected_filename_glob', '')}` | "
                     f"{cx:.0f}, {cy:.0f} | {lat:.6f}N, {lon:.6f}E |")
    lines += [
        "",
        "## 절차",
        "",
        f"1. 브라우저에서 https://centrodedescargas.cnig.es/CentroDescargas/catalogo.do?Serie={cat} 를 연다 "
        f"(제품 '{product}').",
        "2. 오른쪽 위 'Regístrate'(무료 가입)·로그인을 해 둔다. CNIG 다운로드 안내서는 사용자 식별 "
        "없이는 내려받을 수 없다고 적고 있다.",
        "3. 검색 조건 'Ámbito'에서 **Coordenadas** → 'Geográficas ETRS89' 또는 'UTM ETRS89 huso "
        f"{src.utm_zone}'를 고르고, 위 표의 타일 중심 좌표를 하나씩 넣어 검색한다. "
        "(또는 'Municipio' → 해당 시·군 이름으로 한 번에 검색)",
        "4. 'Temática'에서 **Clasificación avanzada (NPC03)** 항목을 고른다 (연도가 여러 개면 "
        "Illes Balears 비행 연도인 2024부터 시도; 연도 표기와 비행 연도의 관계는 확인 필요). "
        "NPC03이 없으면 NPC02를 고른다.",
        "5. 결과 목록에서 이름에 위 표의 타일 코드(예: `501-4403`)가 들어 있고 지역 약어(BAL 등)가 맞는 "
        "LAZ 파일을 찾는다. '파일 위치 보기(Localizar en mapa)'로 지도 위치를 확인할 수 있다. "
        "이름의 좌표가 북서 모서리라는 것은 가정이다(확인 필요). 남서 모서리 규칙이라면 북쪽 km 값이 "
        "1 작은 이름(예: `501-4402`)이 된다. 좌표 검색 결과에 그 좌표를 덮는 파일이 나오면 이름과 "
        "상관없이 그 파일을 받으면 된다 — `import`가 헤더 범위로 다시 확인한다.",
        "6. 각 파일의 장바구니 아이콘(Añadir a la cesta) → 장바구니에서 'Iniciar descarga' → 이용 설문 "
        "제출 → 라이선스(LiDAR-PNOA-cob3) 확인 후 파일별로 내려받는다. (여러 개는 Java 일괄 다운로더도 가능)",
        "7. 내려받은 LAZ를 한 폴더(예: ~/Downloads)에 두고 아래를 실행한다:",
        "",
        "```bash",
        f"python fetch.py import --region {plan['region_id']} --from ~/Downloads",
        f"python fetch.py clip   --region {plan['region_id']}",
        "```",
        "",
        "`import`는 파일 이름이 아니라 **LAS 헤더 범위**로 영역과 겹치는지 확인하므로, 이름 규칙 가정이 "
        "틀려도 필요한 파일만 들어간다. `clip`은 영역이 100% 덮이지 않으면 멈추고 빠진 범위를 알려 준다.",
    ]
    path = os.path.join(region_dir, "MANUAL_DOWNLOAD.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def cmd_plan(a) -> int:
    aoi, src, region_id, region_dir = _resolve_area(a)
    plan = make_plan(aoi, src, region_id, region_dir, online=a.online)
    print(f"[plan] {region_id}: {src.key} {src.compound_crs}, {len(plan['tiles'])} tile(s)")
    for t in plan["tiles"]:
        print(f"  - {t['key']}  native {t['native_bounds']}")
    for k, v in plan.get("stac_selected_latest", {}).items():
        print(f"  * STAC latest for {k}: {v}")
    print(f"[plan] wrote {os.path.join(region_dir, 'tile_plan.json')}")
    if src.dataset.source == "pnoa":
        print(f"[plan] manual steps: {os.path.join(region_dir, 'MANUAL_DOWNLOAD.md')}")
    return 0


# --------------------------------------------------------------------------
# fetch / import
# --------------------------------------------------------------------------

def _raw_dir(region_dir: str) -> str:
    d = os.path.join(region_dir, "raw")
    os.makedirs(d, exist_ok=True)
    return d


def _lm_auth(a):
    creds = stac.credentials_from_env()
    if creds:
        return creds
    user = getattr(a, "lm_user", None)
    if user:
        return (user, getpass.getpass(f"Lantmäteriet/Geotorget password for {user}: "))
    raise SystemExit("Lantmäteriet download needs LM_USERNAME and LM_PASSWORD "
                     "(Geotorget account that ordered 'Laserdata Nedladdning, skog'), or --lm-user.")


def fetch_lantmateriet(a, aoi, src, region_dir, session=None) -> list:
    items = stac.search(aoi.lonlat_bounds(margin_deg=0.001), session=session)
    nb = aoi.native_bounds(src.horizontal_crs, margin_m=0.0)
    items = [i for i in items if stac.intersects(i, nb)]
    chosen = stac.select(items, scan=a.scan, year=a.year)
    if not chosen:
        raise SystemExit("STAC search returned no matching 'Laserdata Skog' items")
    raw = _raw_dir(region_dir)
    with open(os.path.join(raw, "stac_items.json"), "w", encoding="utf-8") as f:
        json.dump({"searched_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "all": [i.as_dict() for i in items],
                   "selected": {k: v.as_dict() for k, v in chosen.items()}}, f, indent=2)
    auth = _lm_auth(a)
    results = []
    for key, it in sorted(chosen.items()):
        dest = os.path.join(raw, it.filename)
        if os.path.exists(dest) and not a.force:
            print(f"[fetch] exists, skip: {it.filename}")
            results.append({"path": dest, "source_url": it.data_href, "status": "exists"})
            continue
        print(f"[fetch] {key}: {it.id} ({it.datetime[:10]}, {it.density} pts/m2) -> {dest}")
        res = stac.download(it.data_href, dest, auth=auth, session=session)
        res.update({"source_url": it.data_href, "status": "downloaded"})
        results.append(res)
    return results


def _raw_infos(region_dir: str, dataset_key: str) -> list:
    raw = _raw_dir(region_dir)
    infos = []
    for p in sorted(set(glob.glob(os.path.join(raw, "*.la[sz]")) +
                        glob.glob(os.path.join(raw, "*.LA[SZ]")))):
        try:
            info = inspect_file(p)
        except Exception:
            continue
        if info["parsed_dataset"] and info["parsed_dataset"] != dataset_key:
            continue
        infos.append(info)
    return infos


def pnoa_missing(plan: dict, region_dir: str) -> list:
    """Planned tiles not covered (>50 % of tile area) by any raw file's LAS header bounds.

    Uses header bounds, not file names, so a wrong naming assumption cannot hide a tile.
    Each item: key, status ('missing' | 'name_mismatch'), native bounds, centre lon/lat,
    the name the tile would have under the SW-corner rule, and raw files that carry the
    planned name but hold another area (-> naming rule suspected wrong, QA F-2).
    """
    infos = _raw_infos(region_dir, plan["dataset"])
    size = plan["tile_size_m"]
    missing = []
    for t in plan["tiles"]:
        x0, y0, x1, y1 = t["native_bounds"]
        area = (x1 - x0) * (y1 - y0)
        best = 0.0
        for i in infos:
            ox = max(0.0, min(x1, i["maxs"][0]) - max(x0, i["mins"][0]))
            oy = max(0.0, min(y1, i["maxs"][1]) - max(y0, i["mins"][1]))
            best = max(best, ox * oy / area)
        if best >= 0.5:
            continue
        same_name = [{"name": i["name"], "header_bounds": [round(i["mins"][0], 2),
                                                           round(i["mins"][1], 2),
                                                           round(i["maxs"][0], 2),
                                                           round(i["maxs"][1], 2)]}
                     for i in infos if i.get("tile_key") == t["key"]]
        missing.append({
            "key": t["key"],
            "status": "name_mismatch" if same_name else "missing",
            "native_bounds": t["native_bounds"],
            "center_lonlat": t.get("center_lonlat"),
            "alt_key_if_sw_rule": f"{int(round(x0 / 1000.0)):03d}-{int(round(y0 / 1000.0)):04d}",
            "files_with_this_name": same_name,
            "tile_size_m": size,
        })
    return missing


def _print_missing(tag: str, missing: list, region_dir: str, dataset_key: str) -> None:
    print(f"{tag} PNOA has no automatic download API. Tiles not covered by files in raw/:")
    for m in missing:
        lon, lat = m["center_lonlat"] or (None, None)
        b = m["native_bounds"]
        where = (f"E {b[0]:.0f}-{b[2]:.0f}, N {b[1]:.0f}-{b[3]:.0f}"
                 + (f"; centre {lat:.6f}N {lon:.6f}E" if lat is not None else ""))
        if m["status"] == "name_mismatch":
            f0 = m["files_with_this_name"][0]
            print(f"{tag}   {m['key']}: NAMING RULE MISMATCH SUSPECTED - {f0['name']} has this "
                  f"name but covers {f0['header_bounds']}, not the needed area ({where}).")
            print(f"{tag}     search the centre coordinate in CNIG and take the file it returns; "
                  f"under the SW-corner rule its name would be ...{m['alt_key_if_sw_rule']}...")
        else:
            print(f"{tag}   {m['key']}: missing ({where}); under the SW-corner rule the name "
                  f"would be ...{m['alt_key_if_sw_rule']}...")
    sw = [i["name"] for i in _raw_infos(region_dir, dataset_key)
          if i.get("naming_check") == "consistent_sw_rule"]
    if sw:
        print(f"{tag} NOTE: {len(sw)} file(s) in raw/ match the SW-corner reading of their names "
              f"(e.g. {sw[0]}) -> PNOA names use the SW corner; download the SW-rule names.")
    print(f"{tag} follow {os.path.join(region_dir, 'MANUAL_DOWNLOAD.md')} then run `import`.")


def cmd_fetch(a) -> int:
    aoi, src, region_id, region_dir = _resolve_area(a)
    plan = make_plan(aoi, src, region_id, region_dir)
    if src.dataset.source == "lantmateriet":
        try:
            fetch_lantmateriet(a, aoi, src, region_dir)
        except stac.AuthError as exc:
            print(f"[fetch] {exc}", file=sys.stderr)
            return EXIT_AUTH
        return 0
    missing = pnoa_missing(plan, region_dir)
    if missing:
        _print_missing("[fetch]", missing, region_dir, src.key)
        return EXIT_MISSING_TILES
    print("[fetch] all planned PNOA tiles present in raw/")
    return 0


def cmd_import(a) -> int:
    aoi, src, region_id, region_dir = _resolve_area(a)
    make_plan(aoi, src, region_id, region_dir)
    nb = aoi.native_bounds(src.horizontal_crs, margin_m=2.0)
    raw = _raw_dir(region_dir)
    paths = []
    for pat in ("*.laz", "*.las", "*.LAZ", "*.LAS"):
        paths += glob.glob(os.path.join(os.path.expanduser(a.from_dir), pat))
    n = 0
    for p in sorted(set(paths)):
        try:
            info = inspect_file(p)
        except Exception as exc:
            print(f"[import] skip unreadable {p}: {exc}")
            continue
        fb = (info["mins"][0], info["mins"][1], info["maxs"][0], info["maxs"][1])
        if not (fb[0] < nb[2] and nb[0] < fb[2] and fb[1] < nb[3] and nb[1] < fb[3]):
            continue
        if info["parsed_dataset"] and info["parsed_dataset"] != src.key:
            print(f"[import] skip {info['name']}: dataset {info['parsed_dataset']}")
            continue
        dest = os.path.join(raw, info["name"])
        if not os.path.exists(dest):
            (shutil.move if a.move else shutil.copy2)(p, dest)
        n += 1
        print(f"[import] {info['name']} (tile {info['tile_key']}, {info['point_count']} pts)")
    print(f"[import] {n} file(s) overlap the AOI -> {raw}")
    return 0 if n else EXIT_MISSING_TILES


# --------------------------------------------------------------------------
# clip
# --------------------------------------------------------------------------

def run_clip(a, aoi, src, region_id, region_dir) -> dict:
    raw = _raw_dir(region_dir)
    paths = sorted(set(glob.glob(os.path.join(raw, "*.la[sz]")) +
                       glob.glob(os.path.join(raw, "*.LA[SZ]"))))
    nb = aoi.native_bounds(src.horizontal_crs, margin_m=2.0)
    chosen, skipped = select_inputs(paths, src.key, nb, scan=a.scan, year=a.year)
    for name, why in skipped:
        print(f"[clip] skip {name}: {why}")
    if not chosen:
        raise CoverageError(f"no usable input files in {raw}")
    frames = tuple(f.strip() for f in a.frames.split(",") if f.strip())
    # STAC pc:count per file (FR-5) and the QA-measured geoid range of the preset area (FR-2)
    urls, counts = {}, {}
    stac_json = os.path.join(raw, "stac_items.json")
    if os.path.exists(stac_json):
        with open(stac_json, encoding="utf-8") as f:
            for it in json.load(f).get("selected", {}).values():
                fname = it["data_href"].rsplit("/", 1)[-1]
                urls[fname] = it["data_href"]
                if it.get("pc_count") is not None:
                    counts[fname] = int(it["pc_count"])
    preset = REGIONS.get(region_id)
    exp_geoid = None
    if (preset and aoi.kind == "circle" and preset.expected_geoid_mean_m
            and abs(aoi.center_lat - preset.center_lat) < 1e-9
            and abs(aoi.center_lon - preset.center_lon) < 1e-9
            and aoi.radius_m == preset.radius_m and src.key == preset.dataset):
        exp_geoid = preset.expected_geoid_mean_m
    opts = ClipOptions(
        frames=frames,
        drop_classes=(tuple(int(c) for c in a.drop_classes.split(",") if c != "")
                      if a.drop_classes is not None else None),
        keep_classes=(tuple(int(c) for c in a.keep_classes.split(",")) if a.keep_classes else None),
        geoid_grid_path=a.geoid_grid,
        allow_no_geoid=a.no_geoid,
        allow_partial=a.allow_partial,
        ignore_file_crs=a.ignore_file_crs,
        enu_origin=(tuple(float(v) for v in a.enu_origin.split(",")) if a.enu_origin else None),
        itrf2020_epoch=a.itrf2020_epoch,
        expected_point_counts=counts or None,
        expected_geoid_mean_m=exp_geoid,
        qc_geojson=not a.no_qc,
    )
    if a.proj_network:
        import pyproj
        pyproj.network.set_network_enabled(True)
    meta = clip(aoi, src, chosen, region_dir, region_id, opts, skipped)

    # attribution.json - always written next to the outputs
    files = [dict(i, source_url=urls.get(i["name"])) for i in meta["inputs"]]
    if aoi.kind == "circle":
        where = (f"circle r={aoi.radius_m:g} m around {aoi.center_lat:.6f}N "
                 f"{aoi.center_lon:.6f}E (horizontal ENU distance)")
    else:
        where = f"lon/lat box {list(aoi.bbox)}"
    mods = [f"clipped to {where}",
            f"classes removed: {meta['class_filter']['dropped']}",
            f"transformed from {src.compound_crs} to ETRS89 geocentric (EPSG:4936)"
            + (" with geoid " + str(meta['transform']['geoid_grid'])
               if meta["transform"]["geoid_applied"] else " WITHOUT geoid"),
            "local ENU frame added (see meta.json enu_frame)"]
    if a.itrf2020_epoch is not None:
        mods.append(f"ECEF moved to ITRF2020 epoch {a.itrf2020_epoch}")
    rec = attribution.build(src.dataset, region_id, files, mods,
                            retrieved_from=sorted(set(urls.values())))
    attribution.write(os.path.join(region_dir, "attribution.json"), rec)

    print(f"[clip] {region_id}: kept {meta['counts']['kept']} points "
          f"({meta['density_points_per_m2'] or 0:.2f} pts/m2), coverage "
          f"{meta['coverage']['covered_fraction']:.1%}")
    gu = meta["transform"]["geoid_undulation_m"]
    if gu:
        print(f"[clip] geoid undulation N: min {gu['min']:.3f} mean {gu['mean']:.3f} "
              f"max {gu['max']:.3f} m (applied={meta['transform']['geoid_applied']})")
    for k, o in meta["outputs"].items():
        print(f"[clip] {k}: {o['path']}")
    for w in meta["warnings"]:
        print(f"[clip] WARNING: {w}")
    print("[clip] first-run checks (README 6; 'check' = look before using as ground truth):")
    for c in meta["first_run_checks"]:
        obs = c["observed"] if not isinstance(c["observed"], list) else "; ".join(
            map(str, c["observed"])) or "-"
        print(f"[clip]   {c['id']:5s} {c['status']:6s} {c['what']}: {obs}")
    print(f"[clip] wrote {os.path.join(region_dir, 'meta.json')} and attribution.json")
    return meta


def cmd_clip(a) -> int:
    aoi, src, region_id, region_dir = _resolve_area(a)
    try:
        run_clip(a, aoi, src, region_id, region_dir)
    except GeoidGridMissing as exc:
        print(f"[clip] {exc}", file=sys.stderr)
        return EXIT_GEOID
    except CoverageError as exc:
        print(f"[clip] {exc}", file=sys.stderr)
        return EXIT_MISSING_TILES
    return 0


def cmd_run(a) -> int:
    aoi, src, region_id, region_dir = _resolve_area(a)
    plan = make_plan(aoi, src, region_id, region_dir)
    if src.dataset.source == "lantmateriet":
        try:
            fetch_lantmateriet(a, aoi, src, region_dir)
        except stac.AuthError as exc:
            print(f"[run] {exc}", file=sys.stderr)
            return EXIT_AUTH
    else:
        missing = pnoa_missing(plan, region_dir)
        if missing:
            _print_missing("[run]", missing, region_dir, src.key)
            return EXIT_MISSING_TILES
    try:
        run_clip(a, aoi, src, region_id, region_dir)
    except GeoidGridMissing as exc:
        print(f"[run] {exc}", file=sys.stderr)
        return EXIT_GEOID
    except CoverageError as exc:
        print(f"[run] {exc}", file=sys.stderr)
        return EXIT_MISSING_TILES
    return 0


def cmd_grids(a) -> int:
    st = grids.status()
    for name, ok in st.items():
        print(f"[grids] {name}: {'available' if ok else 'MISSING'} - {grids.GRIDS[name][0]}")
    if a.check:
        return 0 if all(st.values()) else EXIT_GEOID
    todo = [n for n, ok in st.items() if not ok]
    if not todo:
        return 0
    rc = 0
    for r in grids.download(todo, dest_dir=a.dest):
        if r["status"] == "failed":
            rc = EXIT_GEOID
            print(f"[grids] FAILED {r['name']}: " + " | ".join(r["errors"]), file=sys.stderr)
            continue
        print(f"[grids] {r['status']}: {r['path']} {('from ' + r['url']) if 'url' in r else ''}")
        if r.get("sha256_matches_checked_value") is False:
            print(f"[grids] NOTE: sha256 {r['sha256']} differs from the value checked on "
                  "2026-11-21 (new grid release?) - record it in the run notes")
    return rc


# --------------------------------------------------------------------------
# check-coverage (FR-0)
# --------------------------------------------------------------------------

def cmd_check_coverage(a) -> int:
    from . import coverage_check as cc
    rpath = cc.find_regions_json(a.regions)
    regions = cc.load_regions(rpath)
    print(f"[coverage] region registry: {rpath or 'built-in copy of T-001 v1.1'}")
    results = []
    if a.gps:
        if not a.region:
            raise SystemExit("--gps needs --region")
        results += cc.check_files(a.gps, a.region, regions, a.out_root, a.margin,
                                  each_point=a.each_point)
    else:
        sessions = os.path.expanduser(a.sessions or os.path.join(default_data_base(), "sessions"))
        inbox = os.path.expanduser(a.inbox or os.path.join(sessions, "_inbox"))
        print(f"[coverage] sessions: {sessions}\n[coverage] inbox:    {inbox}")
        results += cc.scan_sessions(sessions, regions, a.out_root, a.margin)
        if not a.no_inbox:
            results += cc.scan_inbox(inbox, regions, a.out_root, a.margin)
        if a.region:
            results = [r for r in results if r.region_id == a.region]
    summ = cc.summarise(results)
    for r in results:
        extra = ""
        if r.start_disk_inside_fraction is not None:
            extra += f" start-disk {r.start_disk_inside_fraction:.0%}"
        if r.track_inside_fraction is not None:
            extra += f" track {r.track_inside_fraction:.0%} of {r.n_points} pts"
        if r.distance_to_gt_centre_m is not None:
            extra += f", {r.distance_to_gt_centre_m:.0f} m from GT centre"
        print(f"  {r.status:8s} {r.capture}{extra}  [{r.detail}]")
        if r.suggestion:
            print(f"           -> {r.suggestion}")
    report = a.report or os.path.join(os.path.expanduser(a.out_root), "coverage_check.json")
    os.makedirs(os.path.dirname(os.path.abspath(report)), exist_ok=True)
    with open(report, "w", encoding="utf-8") as f:
        json.dump({"schema": "patchwork.gt_lidar.coverage_check/v1",
                   "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "margin_m": a.margin, "regions_json": rpath, "summary": summ,
                   "results": [r.as_dict() for r in results]}, f, ensure_ascii=False, indent=2)
    print(f"[coverage] {summ['counts']} -> {report}")
    if summ["problems"]:
        print(f"[coverage] {summ['problems']} outdoor capture(s) not (fully) inside a GT area: "
              "make extra GT areas with the suggested `plan` commands, then `fetch`/`clip`.")
        return EXIT_COVERAGE
    return 0


# --------------------------------------------------------------------------

def _add_clip_args(p):
    p.add_argument("--frames", default="native,ecef,enu",
                   help="comma list of native,ecef,enu (default all)")
    p.add_argument("--drop-classes", default=None,
                   help="classes to drop (default: dataset noise classes; '' keeps all)")
    p.add_argument("--keep-classes", default=None, help="keep only these classes, e.g. 2,6")
    p.add_argument("--geoid-grid", default=None, help="explicit geoid grid file (vgridshift)")
    p.add_argument("--proj-network", action="store_true",
                   help="let PROJ fetch missing grid parts from cdn.proj.org on demand")
    p.add_argument("--no-geoid", action="store_true",
                   help="DEBUG ONLY: proceed without geoid (heights wrong by ~35-50 m)")
    p.add_argument("--allow-partial", action="store_true", help="accept incomplete coverage")
    p.add_argument("--ignore-file-crs", action="store_true",
                   help="ignore a header CRS that differs from the dataset definition")
    p.add_argument("--enu-origin", default=None, help="LAT,LON,H_ELLIPSOIDAL (default centre,0)")
    p.add_argument("--itrf2020-epoch", type=float, default=None,
                   help="also move ECEF output to ITRF2020 at this epoch, e.g. 2026.9")
    p.add_argument("--no-qc", action="store_true",
                   help="do not write qc/*_points_lonlat.geojson (FR-8 overlay sample)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fetch.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"gt_lidar {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="compute tiles for the area, write tile_plan.json")
    _add_common(p)
    p.add_argument("--online", action="store_true", help="Lantmäteriet: also query STAC")
    p.set_defaults(func=cmd_plan)

    for name, func, hlp in (("fetch", cmd_fetch, "download tiles (Lantmäteriet automatic)"),
                            ("run", cmd_run, "plan + fetch + clip")):
        p = sub.add_parser(name, help=hlp)
        _add_common(p)
        p.add_argument("--scan", help="Lantmäteriet scan id, e.g. 18a003 (default newest)")
        p.add_argument("--year", type=int, help="acquisition year (default newest)")
        p.add_argument("--lm-user", help="Geotorget user (password prompted) if no env vars")
        p.add_argument("--force", action="store_true", help="re-download existing files")
        if name == "run":
            _add_clip_args(p)
        p.set_defaults(func=func)

    p = sub.add_parser("import", help="copy manually downloaded LAS/LAZ that overlap the area")
    _add_common(p)
    p.add_argument("--from", dest="from_dir", required=True, help="folder with LAS/LAZ files")
    p.add_argument("--move", action="store_true", help="move instead of copy")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("clip", help="clip raw tiles and write native/ECEF/ENU + metadata")
    _add_common(p)
    p.add_argument("--scan", help="use this acquisition only (e.g. 18a003, BAL)")
    p.add_argument("--year", type=int, help="use this acquisition year only")
    _add_clip_args(p)
    p.set_defaults(func=cmd_clip)

    p = sub.add_parser("check-coverage",
                       help="FR-0: are the captures (session GPS / inbox GPX) inside GT areas?")
    p.add_argument("--sessions", help="sessions root (default $PATCHWORK_DATA/sessions)")
    p.add_argument("--inbox", help="_inbox root (default <sessions>/_inbox)")
    p.add_argument("--no-inbox", action="store_true", help="skip the _inbox day folders")
    p.add_argument("--gps", nargs="+", help="check these gps.csv / .gpx files instead")
    p.add_argument("--each-point", action="store_true",
                   help="with --gps: every point is a separate site (planned locations)")
    p.add_argument("--region", help="region id (required with --gps; else a filter)")
    p.add_argument("--margin", type=float, default=150.0,
                   help="disk around the start point that must be inside (default 150 m, "
                        "the per-session GT cut of p0_eval 5.5)")
    p.add_argument("--regions", help="contracts/regions.json (default: found in the repo)")
    p.add_argument("--report", help="JSON report path (default <out-root>/coverage_check.json)")
    p.add_argument("--out-root", default=default_out_root(), help="GT root, as for clip")
    p.set_defaults(func=cmd_check_coverage)

    p = sub.add_parser("grids", help="install geoid grids into the PROJ user data dir")
    p.add_argument("--check", action="store_true", help="only report availability")
    p.add_argument("--dest", default=None, help="target dir (default PROJ user data dir)")
    p.set_defaults(func=cmd_grids)
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    return int(a.func(a) or 0)
