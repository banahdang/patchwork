#!/usr/bin/env python3
"""First-pass review of a real (or simulated) S23 spike test: session zip(s) + test_report.json -> Markdown table.

  python3 test/check_export.py --zip patchwork_se-malmo_20261221_s23_001.zip [--zip ...] \
        --report test_report.json [--out review.md] [--sheet contact_sheet.jpg] [--json review.json]

What it does
  F1-F11 file checks on every zip: T-001 validator (contracts/validate.py), counts, strictly increasing times,
         frames / IMU rows / GPS fixes inside shutter-closed intervals (must be 0, and nothing may have been
         thrown away at export), image size vs intrinsics, pose quaternions, clock pairs, link to the test report
  R1-R16 the on-device checklist of the T-005 report (7.1): an automatic verdict with the evidence value, or
         "사람 확인 필요" / "판정 불가" with one line saying what is missing
  ST-xx  the verdict the app itself recorded for every scenario (what failed, with values)

Principle: PASS only on evidence. A missing value, a wrong format, an empty list, or zero samples to judge is
never a PASS: the row says "판정 불가" (cannot be judged) and the overall verdict is "보류". The app's own
`status` is cross-checked against the recorded value where the rule is simple (stop lag, step rates, ...).

Verdicts: PASS, FAIL, 사람 확인 필요 (HUMAN), 판정 불가 (UNJUDGEABLE), 미실시 (NOT RUN).
Exit code:  0  no FAIL (there may be HUMAN / 판정 불가 / 미실시 rows)
            1  at least one FAIL
            2  input error: a file is missing, unreadable or has the wrong format ("입력 오류: ...")
            3  the tool itself failed (a bug or a missing helper such as the validator): never a FAIL
A report or zip that shows signs of a mock XR run (any of: simulated flag, device.id mock, model SIMULATED,
test_mode.sim, fault_injected, mock/sim in the page URL, SIMULATED_ file name, ...) is NOT a device result:
the banner says so and the overall verdict is "SIM", even when the flag itself was removed.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEFAULT_VALIDATOR = REPO / "contracts" / "validate.py"

PASS, FAIL, HUMAN, UNJ, NOTRUN = "PASS", "FAIL", "사람 확인 필요", "판정 불가", "미실시"
EXIT_OK, EXIT_FAIL, EXIT_INPUT, EXIT_TOOL = 0, 1, 2, 3


class InputError(Exception):
    """The input (zip / report) is missing, unreadable or malformed: exit code 2, not a FAIL."""


class ToolError(Exception):
    """A helper the tool depends on did not work (validator missing, ...): exit code 3, not a FAIL."""


@dataclass
class Row:
    id: str
    name: str
    verdict: str
    evidence: str = ""
    human: str = ""
    cls: str = "자동"  # 자동 | 자동+사람 | 사람


@dataclass
class Z:
    path: Path
    root: Path
    sdir: Path
    meta: dict
    session_id: str
    poses: list = field(default_factory=list)
    intr: dict = field(default_factory=dict)
    ext: dict = field(default_factory=dict)
    sim_reasons: list = field(default_factory=list)
    validator: dict = field(default_factory=dict)
    linked: bool = True  # False when the zip belongs to a different test report
    link_note: str = ""

    @property
    def simulated(self) -> bool:
        return bool(self.sim_reasons)


# ------------------------------------------------------------------ small safe helpers
def dget(d, *keys, default=None):
    """Nested dict access that never raises."""
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


def isnum(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def fnum(x):
    """float or None (accepts numbers and numeric strings, never booleans)."""
    if isnum(x):
        return float(x)
    if isinstance(x, str):
        try:
            v = float(x.strip().split()[0])
            return v if math.isfinite(v) else None
        except (ValueError, IndexError):
            return None
    return None


def parse_utc(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


# ------------------------------------------------------------------ simulation evidence (not only the flag)
def zip_sim_reasons(meta: dict, ext: dict, name: str, session_id: str) -> list[str]:
    r = []
    if ext.get("simulated"):
        r.append("extensions.t005.simulated=true")
    dev = meta.get("device") if isinstance(meta.get("device"), dict) else {}
    model = str(dev.get("model", ""))
    if str(dev.get("id", "")).lower() == "mock":
        r.append("device.id=mock")
    if model.upper().startswith("SIMULATED") or "mock" in model.lower():
        r.append(f"device.model={model[:30]}")
    if dget(meta, "app", "mode") == "mock-xr":
        r.append("app.mode=mock-xr")
    tm = ext.get("test_mode") if isinstance(ext.get("test_mode"), dict) else {}
    if tm.get("sim"):
        r.append("test_mode.sim=true")
    if tm.get("fault_injected"):
        r.append(f"test_mode.fault_injected={tm.get('fault_injected')}")
    if str(meta.get("notes", "")).upper().startswith("SIMULATED"):
        r.append("notes: SIMULATED")
    if "_mock_" in session_id:
        r.append("session_id에 mock")
    if name.upper().startswith("SIMULATED") or "__SIMULATED_" in name.upper():
        r.append("파일 이름 SIMULATED")
    return r


def report_env_sim_reasons(rep: dict) -> list[str]:
    """Evidence about the page / device the report was written on (not per run flags)."""
    r = []
    model = str(dget(rep, "device", "model", default=""))
    if model.upper().startswith("SIMULATED") or "mock" in model.lower():
        r.append(f"device.model={model[:30]}")
    url = str(dget(rep, "page", "url_search", default=""))
    for key in ("mock=1", "sim=1", "fault=", "sim_run="):
        if key in url:
            r.append(f"page.url_search에 {key}")
    return r


def session_is_sim(s: dict) -> bool:
    if not isinstance(s, dict):
        return False
    return bool(s.get("simulated")) or str(s.get("zip_name", "")).upper().startswith("SIMULATED") or "_mock_" in str(s.get("session_id", ""))


def run_sim_reasons(run: dict, rep: dict) -> list[str]:
    r = []
    if run.get("simulated"):
        r.append("simulated=true")
    if run.get("fault"):
        r.append(f"fault={run.get('fault')}")
    sess = next((s for s in rep.get("sessions", []) if isinstance(s, dict) and s.get("session_key") and s.get("session_key") == run.get("session_key")), None)
    if sess and session_is_sim(sess):
        r.append("연결된 세션이 모의")
    r += report_env_sim_reasons(rep)
    return r


# ------------------------------------------------------------------ report validation
def load_report(path: str) -> dict:
    try:
        rep = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InputError(f"보고 파일이 없습니다: {path}")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise InputError(f"보고 파일을 읽을 수 없습니다 ({Path(path).name}): {e}")
    if not isinstance(rep, dict):
        raise InputError("보고 파일의 최상위가 JSON 객체가 아닙니다")
    if not str(rep.get("schema", "")).startswith("patchwork-spike-test-report"):
        raise InputError(f"schema가 patchwork-spike-test-report/* 가 아닙니다: {rep.get('schema')!r}")
    if not isinstance(rep.get("report_id"), str) or not rep["report_id"].strip():
        raise InputError("report_id가 없거나 문자열이 아닙니다 (zip과 대조할 수 없음)")
    runs = rep.get("runs")
    if not isinstance(runs, list):
        raise InputError("runs 가 목록이 아닙니다")
    for i, r in enumerate(runs):
        if not isinstance(r, dict) or not isinstance(r.get("scenario"), str) or not isinstance(r.get("verdict"), str):
            raise InputError(f"runs[{i}] 형식 오류: scenario / verdict 문자열이 필요합니다")
        if "checks" in r and not (isinstance(r["checks"], list) and all(isinstance(c, dict) for c in r["checks"])):
            raise InputError(f"runs[{i}].checks 형식 오류 (객체 목록이어야 함)")
    if "sessions" in rep and not (isinstance(rep["sessions"], list) and all(isinstance(s, dict) for s in rep["sessions"])):
        raise InputError("sessions 형식 오류 (객체 목록이어야 함)")
    rep.setdefault("sessions", [])
    return rep


# ------------------------------------------------------------------ loading zips
def safe_extract(zpath: Path, dest: Path) -> None:
    try:
        with zipfile.ZipFile(zpath) as z:
            for n in z.namelist():
                p = Path(n)
                if p.is_absolute() or ".." in p.parts:
                    raise InputError(f"{zpath.name}: 안전하지 않은 경로 {n}")
            z.extractall(dest)
    except FileNotFoundError:
        raise InputError(f"zip 파일이 없습니다: {zpath}")
    except zipfile.BadZipFile as e:
        raise InputError(f"{zpath.name}: zip 형식이 아닙니다 ({e})")


def load_zip(zpath: Path, work: Path, validator: Path) -> Z:
    dest = work / zpath.stem
    dest.mkdir(parents=True)
    safe_extract(zpath, dest)
    metas = list(dest.glob("*/*/meta.json"))
    if len(metas) != 1:
        raise InputError(f"{zpath.name}: 세션 폴더(meta.json)가 정확히 1개여야 하는데 {len(metas)}개입니다")
    sdir = metas[0].parent
    try:
        meta = json.loads(metas[0].read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("meta.json이 객체가 아님")
        sid = meta["session_id"]
        if not isinstance(sid, str):
            raise ValueError("session_id가 문자열이 아님")
    except (KeyError, ValueError, OSError) as e:
        raise InputError(f"{zpath.name}: meta.json 오류 ({e})")
    poses = []
    try:
        with open(sdir / "poses.csv", newline="") as f:
            for r in csv.DictReader(f):
                poses.append((int(r["frame_id"]), float(r["t_device"]), float(r["tx"]), float(r["ty"]), float(r["tz"]), float(r["qx"]), float(r["qy"]), float(r["qz"]), float(r["qw"])))
    except (OSError, KeyError, ValueError) as e:
        raise InputError(f"{zpath.name}: poses.csv 오류 ({type(e).__name__}: {e})")
    try:
        intr = json.loads((sdir / "intrinsics.json").read_text())
        if not isinstance(intr, dict):
            raise ValueError("객체가 아님")
    except (OSError, ValueError) as e:
        raise InputError(f"{zpath.name}: intrinsics.json 오류 ({e})")
    ext = dget(meta, "extensions", "t005", default={})
    if not isinstance(ext, dict):
        ext = {}
    z = Z(zpath, dest, sdir, meta, sid, poses, intr, ext, zip_sim_reasons(meta, ext, zpath.name, sid))
    # contract validator (isolated mode, JSON output). A validator that cannot run is a TOOL error, not a FAIL.
    if not validator.exists():
        raise ToolError(f"검증기를 찾을 수 없습니다: {validator}")
    proc = subprocess.run([sys.executable, "-I", str(validator), "--json", str(sdir)], capture_output=True, text=True)
    try:
        rep = json.loads(proc.stdout)[0]
        errs = [i for i in rep["issues"] if i["level"] == "error"]
        warns = [i for i in rep["issues"] if i["level"] == "warning"]
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"검증기 출력을 해석할 수 없습니다 (rc {proc.returncode}): {(proc.stderr or proc.stdout)[-200:]!r} ({type(e).__name__})")
    z.validator = {"ok": bool(rep["ok"]), "errors": errs, "warnings": warns, "version": rep.get("contract_version"), "rc": proc.returncode}
    return z


def link_zips_to_report(zips: list[Z], rep: dict | None) -> list[Row]:
    """F11: the zip must belong to the report it is judged with (same report_id, session listed)."""
    rows = []
    if rep is None:
        return rows
    for z in zips:
        tag = f"[{z.session_id}] "
        zrid = dget(z.ext, "test_mode", "report_id")
        listed = [s for s in rep.get("sessions", []) if s.get("session_id") == z.session_id]
        if not zrid:
            z.linked, z.link_note = False, "zip에 test_mode.report_id가 없음"
            rows.append(Row("F11", tag + "zip ↔ 시험 보고 연결 (report_id)", UNJ, "zip에 test_mode.report_id가 없어 이 보고의 시험에서 나온 것인지 알 수 없음 (시험 모드를 끈 채 만든 zip?)", "시험 모드에서 ST-09로 만든 zip을 넣기"))
        elif zrid != rep["report_id"]:
            z.linked, z.link_note = False, f"report_id 불일치 (zip {zrid} / 보고 {rep['report_id']})"
            rows.append(Row("F11", tag + "zip ↔ 시험 보고 연결 (report_id)", FAIL, f"zip의 report_id {zrid} ≠ 보고의 report_id {rep['report_id']} → 다른 시험의 zip입니다. 이 zip은 보고와 묶지 않고 R 항목에 쓰지 않습니다"))
        elif not listed:
            z.linked, z.link_note = False, "보고의 sessions에 없음"
            rows.append(Row("F11", tag + "zip ↔ 시험 보고 연결 (report_id)", UNJ, "report_id는 같지만 이 세션이 보고의 sessions[]에 없음 (보고를 내려받은 뒤 만든 zip?)", "보고서를 zip 내보내기 뒤에 다시 내려받기"))
        else:
            rows.append(Row("F11", tag + "zip ↔ 시험 보고 연결 (report_id)", PASS, f"report_id {zrid[:8]}… 일치 · 보고의 sessions[]에 있음"))
    return rows


# ------------------------------------------------------------------ F rows (per zip)
def intervals_of(z: Z) -> list[tuple[float, float]]:
    out = []
    for iv in dget(z.meta, "capture", "shutter_closed_intervals", default=[]) or []:
        if isinstance(iv, (list, tuple)) and len(iv) == 2 and isnum(iv[0]) and isnum(iv[1]):
            out.append((float(iv[0]), float(iv[1])))
    return out


def dropped_of(z: Z) -> dict | None:
    d = dget(z.ext, "capture", "dropped_at_export")
    return d if isinstance(d, dict) else None


def clock_map(z: Z):
    """device seconds -> UTC epoch seconds (least squares over the recorded pairs), or None."""
    pairs = dget(z.meta, "clock_sync", "pairs", default=[]) or []
    try:
        t = np.array([float(p["t_device"]) for p in pairs])
        u = np.array([parse_utc(p["utc"]) for p in pairs])
    except (KeyError, TypeError, ValueError):
        return None
    if len(t) < 2 or float(np.ptp(t)) <= 0:
        return None
    a, b = np.polyfit(t, u, 1)
    return lambda x: a * np.asarray(x, dtype=float) + b


def file_checks(z: Z) -> list[Row]:
    rows: list[Row] = []
    tag = f"[{z.session_id}] "
    v = z.validator
    rows.append(Row("F1", tag + "계약 검증기 (contracts/validate.py)", PASS if v["ok"] and not v["errors"] else FAIL,
                    f"오류 {len(v['errors'])} · 경고 {len(v['warnings'])} (계약 {v.get('version')})" + ("".join(f" · {e['code']}" for e in v["errors"][:3]))))
    imgs = sorted((z.sdir / "rgb").glob("*.jpg"))
    n_pose, n_img = len(z.poses), len(imgs)
    n_meta = dget(z.meta, "capture", "rgb", "count")
    ids_pose = {p[0] for p in z.poses}
    ids_img = {int(p.stem) for p in imgs if p.stem.isdigit()}
    ev = f"이미지 {n_img} · 자세 {n_pose} · meta {n_meta}"
    sv = dget(z.ext, "capture", default={})
    if sv:
        ev += f" · 기기 저장 {sv.get('frames_saved_on_device')} → 내보냄 {sv.get('frames_exported')}"
    if n_pose == 0 or n_img == 0:
        rows.append(Row("F2", tag + "프레임·자세 개수 일치", FAIL, ev + " → 프레임 0개는 세션이 될 수 없음 (0 = 0 = 0 을 일치로 읽지 않음)"))
    else:
        ok = isnum(n_meta) and n_pose == n_img == n_meta and ids_pose == ids_img
        rows.append(Row("F2", tag + "프레임·자세 개수 일치", PASS if ok else FAIL, ev))
    ts = [p[1] for p in z.poses]
    mono = all(b > a for a, b in zip(ts, ts[1:]))
    rows.append(Row("F3", tag + "시각 단조 증가 (t_device)", PASS if mono and ts else FAIL, f"{len(ts)}개, {ts[0]:.3f} → {ts[-1]:.3f} s" if ts else "자세 없음 (0개)"))

    iv = intervals_of(z)
    inside = [t for t in ts if any(a <= t <= b for a, b in iv)]
    drop = dropped_of(z)
    late = dget(z.ext, "capture", "skipped_at_capture", "discarded_after_close", default=0)
    d_shutter = drop.get("shutter") if drop else None
    n_frames = len(ts)
    if n_frames == 0:
        rows.append(Row("F4", tag + "셔터 닫힘 구간 안 프레임 0", UNJ, "프레임이 0개라 판정할 대상이 없음"))
    elif not drop or not isnum(d_shutter):
        rows.append(Row("F4", tag + "셔터 닫힘 구간 안 프레임 0", FAIL if inside else UNJ,
                        f"구간 {len(iv)}개 · 파일 안 프레임 {len(inside)} · extensions.t005.capture.dropped_at_export.shutter 값이 없음 → 내보내기가 버린 개수를 알 수 없어 판정 불가"))
    elif inside or d_shutter > 0:
        rows.append(Row("F4", tag + "셔터 닫힘 구간 안 프레임 0", FAIL,
                        f"구간 {len(iv)}개 · 파일 안 프레임 {len(inside)} · 내보내기 때 걸러낸 프레임 {d_shutter} (0이어야 함)" + (" → 기록기가 닫힌 동안 프레임을 저장했음 (내보내기 필터가 가렸을 뿐)" if d_shutter > 0 else "")))
    elif not iv:
        rows.append(Row("F4", tag + "셔터 닫힘 구간 안 프레임 0", UNJ, "셔터를 닫은 구간이 0개라 시험된 것이 없음 (ST-07을 같은 세션에서 하기)", "ST-07 → ST-09를 같은 세션에서"))
    else:
        rows.append(Row("F4", tag + "셔터 닫힘 구간 안 프레임 0", PASS,
                        f"구간 {len(iv)}개 · 파일 안 프레임 {len(inside)} · 내보내기 때 걸러낸 프레임 {d_shutter} · 기록기가 막은 프레임 {dget(z.ext, 'capture', 'skipped_at_capture', 'shutter', default='-')} · 닫힌 뒤 폐기 {late}"))

    # image size vs intrinsics
    w, h = z.intr.get("width"), z.intr.get("height")
    sizes = {}
    for p in imgs:
        with Image.open(p) as im:
            sizes[im.size] = sizes.get(im.size, 0) + 1
    size_ok = bool(sizes) and isnum(w) and isnum(h) and list(sizes.keys()) == [(w, h)]
    src = z.intr.get("source", {}) if isinstance(z.intr.get("source"), dict) else {}
    pm = src.get("projection_matrix")
    k_ok, k_ev = True, ""
    pp_ok = all(isnum(z.intr.get(k)) for k in ("fx", "fy", "cx", "cy")) and isnum(w) and isnum(h) and 0 < z.intr["cx"] < w and 0 < z.intr["cy"] < h
    if pm and pp_ok and isnum(w) and isnum(h) and len(pm) >= 10:
        fx, fy, cx, cy = pm[0] * w / 2, pm[5] * h / 2, (1 - pm[8]) * w / 2, (1 + pm[9]) * h / 2
        k_ok = all(abs(a - b) <= 1e-3 * max(1, abs(b)) + 1e-3 for a, b in ((fx, z.intr["fx"]), (fy, z.intr["fy"]), (cx, z.intr["cx"]), (cy, z.intr["cy"])))
        k_ev = f" · 투영행렬에서 다시 계산한 fx,fy,cx,cy {'일치' if k_ok else '불일치'}"
    ow, oh = src.get("original_width"), src.get("original_height")
    scale = dget(z.ext, "capture", "scale")
    scale_ok = True
    if isnum(ow) and isnum(oh) and isnum(scale) and isnum(w) and isnum(h):
        scale_ok = abs(w - round(ow * scale)) <= 1 and abs(h - round(oh * scale)) <= 1
    rows.append(Row("F5", tag + "이미지 크기 = 내부 파라미터 크기", PASS if size_ok and k_ok and pp_ok and scale_ok else FAIL,
                    f"JPEG {dict((f'{a}x{b}', n) for (a, b), n in sizes.items()) or '없음'} vs intrinsics {w}x{h}{k_ev} · 원본 {ow}x{oh} × {scale}"))
    q = np.array([p[5:9] for p in z.poses]) if z.poses else np.zeros((0, 4))
    norm_err = float(np.max(np.abs(np.linalg.norm(q, axis=1) - 1))) if len(q) else None
    rows.append(Row("F6", tag + "자세 쿼터니언 (노름 1±1e-3, qw ≥ 0)", PASS if norm_err is not None and norm_err < 1e-3 and (q[:, 3] >= 0).all() else FAIL,
                    f"최대 노름 오차 {norm_err:.2e}" if norm_err is not None else "자세 0개"))

    # F7: IMU in closed intervals (file) + what the export had to drop (self-report) - both must be 0
    imu = z.sdir / "imu.csv"
    t_imu = np.zeros(0)
    if imu.exists():
        try:
            arr = np.loadtxt(imu, delimiter=",", skiprows=1, usecols=0, ndmin=1)
            t_imu = np.asarray(arr, dtype=float)
        except (ValueError, OSError, IndexError):
            t_imu = np.zeros(0)
    tol = 1e-5  # meta rounds interval ends to 1 us; a row on the very edge is a rounding artefact, not a leak
    n_in = int(sum(((t_imu > a + tol) & (t_imu < b - tol)).sum() for a, b in iv)) if len(t_imu) else 0
    d_imu = drop.get("imu_shutter") if drop else None
    if n_in > 0 or (isnum(d_imu) and d_imu > 0):
        rows.append(Row("F7", tag + "셔터 닫힘 구간 안 IMU 행 0", FAIL,
                        f"IMU {len(t_imu)}행 · 파일의 구간 안 {n_in} · 내보내기 때 걸러낸 IMU {d_imu if isnum(d_imu) else '(값 없음)'} (0이어야 함)" + (" → 기록기가 닫힌 동안 IMU를 저장했음" if isnum(d_imu) and d_imu > 0 else "")))
    elif len(t_imu) == 0:
        rows.append(Row("F7", tag + "셔터 닫힘 구간 안 IMU 행 0", UNJ, "IMU 행이 0개라 판정할 표본이 없음 (동작 센서 차단? 기록 없음)"))
    elif not iv:
        rows.append(Row("F7", tag + "셔터 닫힘 구간 안 IMU 행 0", UNJ, f"IMU {len(t_imu)}행이 있으나 셔터를 닫은 구간이 0개라 시험된 것이 없음"))
    elif not isnum(d_imu):
        rows.append(Row("F7", tag + "셔터 닫힘 구간 안 IMU 행 0", UNJ, f"IMU {len(t_imu)}행 · 구간 안 0 · 그러나 dropped_at_export.imu_shutter 값이 없어(구버전 빌드?) 내보내기가 버린 개수를 알 수 없음"))
    else:
        rows.append(Row("F7", tag + "셔터 닫힘 구간 안 IMU 행 0", PASS,
                        f"IMU {len(t_imu)}행 · 구간 {len(iv)}개 · 파일의 구간 안 {n_in} (경계 ±10 µs 제외) · 내보내기 때 걸러낸 IMU {d_imu} · 기록기가 막은 IMU {dget(z.ext, 'capture', 'skipped_at_capture', 'imu_shutter', default='-')}"))

    # F7g: the same for GPS
    gps = z.sdir / "gps.csv"
    t_gps = np.zeros(0)
    if gps.exists():
        try:
            t_gps = np.asarray(np.loadtxt(gps, delimiter=",", skiprows=1, usecols=0, ndmin=1), dtype=float)
        except (ValueError, OSError, IndexError):
            t_gps = np.zeros(0)
    cm = clock_map(z)
    g_in = 0
    if len(t_gps) and cm is not None:
        for a, b in iv:
            ua, ub = float(cm(a)), float(cm(b))
            g_in += int(((t_gps > ua + 1e-3) & (t_gps < ub - 1e-3)).sum())
    d_gps = drop.get("gps_shutter") if drop else None
    if g_in > 0 or (isnum(d_gps) and d_gps > 0):
        rows.append(Row("F7g", tag + "셔터 닫힘 구간 안 GPS 기록 0", FAIL, f"GPS {len(t_gps)}행 · 파일의 구간 안 {g_in} · 내보내기 때 걸러낸 GPS {d_gps if isnum(d_gps) else '(값 없음)'} (0이어야 함)"))
    elif len(t_gps) == 0:
        rows.append(Row("F7g", tag + "셔터 닫힘 구간 안 GPS 기록 0", UNJ, "GPS 기록이 0개라 판정할 표본이 없음 (GPS를 켜지 않았거나 신호 없음)", "필수 아님: 위치 기록을 켠 세션에서만 판정됨"))
    elif not iv or cm is None:
        rows.append(Row("F7g", tag + "셔터 닫힘 구간 안 GPS 기록 0", UNJ, f"GPS {len(t_gps)}행 · 닫힘 구간 {len(iv)}개 · 시계 대응 {'있음' if cm else '없음'} → 판정 불가"))
    elif not isnum(d_gps):
        rows.append(Row("F7g", tag + "셔터 닫힘 구간 안 GPS 기록 0", UNJ, f"GPS {len(t_gps)}행 · 구간 안 0 · dropped_at_export.gps_shutter 값이 없어 내보내기가 버린 개수를 알 수 없음"))
    else:
        rows.append(Row("F7g", tag + "셔터 닫힘 구간 안 GPS 기록 0", PASS, f"GPS {len(t_gps)}행 · 구간 {len(iv)}개 · 파일의 구간 안 {g_in} · 내보내기 때 걸러낸 GPS {d_gps}"))

    pairs = dget(z.meta, "clock_sync", "pairs", default=[]) or []
    rows.append(Row("F8", tag + "시계 대응 쌍 (≥ 2, 시작·종료)", PASS if len(pairs) >= 2 else FAIL, f"{len(pairs)}쌍 · 불확도 {dget(z.meta, 'clock_sync', 'uncertainty_s')} s"))
    if z.simulated:
        rows.append(Row("F9", tag + "모의(SIMULATED) 세션", HUMAN, "모의 증거: " + " · ".join(z.sim_reasons) + " → 실기기 결과가 아님", "실기기에서 만든 zip으로 다시 검수"))
    fi = dget(z.ext, "test_mode", "fault_injected")
    if fi:
        rows.append(Row("F10", tag + "결함 주입 실행", HUMAN, f"fault_injected = {fi} (시뮬레이션용 결함: FAIL이 나오는 것이 정상)", "실제 시험에서는 나오면 안 됨"))
    return rows


# ------------------------------------------------------------------ report helpers
def runs_of(rep: dict, sid: str) -> list[dict]:
    return [r for r in rep.get("runs", []) if r.get("scenario") == sid]


def run_problem(run: dict) -> str | None:
    """A recorded verdict that contradicts its own checks (hand-edited or corrupt report)."""
    cs = run.get("checks") or []
    fails = [c for c in cs if c.get("status") == "fail"]
    if run.get("verdict") == "PASS" and fails:
        return f"{run.get('scenario')} 판정은 PASS인데 check {len(fails)}개가 fail ({', '.join(str(c.get('id')) for c in fails[:3])})"
    if run.get("verdict") == "FAIL" and not fails:
        return f"{run.get('scenario')} 판정은 FAIL인데 fail인 check가 없음"
    if run.get("verdict") in ("PASS", "FAIL") and not cs:
        return f"{run.get('scenario')} 판정은 {run.get('verdict')}인데 checks가 비어 있음 (근거 없음)"
    return None


def last_done(rep: dict, sid: str, real_first: bool = True) -> dict | None:
    rs = [r for r in runs_of(rep, sid) if r.get("verdict") in ("PASS", "FAIL")]
    if real_first:
        real = [r for r in rs if not run_sim_reasons(r, rep)]
        rs = real or rs
    return rs[-1] if rs else None


def check(run: dict, cid: str) -> dict | None:
    return next((c for c in (run.get("checks") or []) if c.get("id") == cid), None)


def failing(run: dict) -> list[dict]:
    return [c for c in (run.get("checks") or []) if c.get("status") == "fail"]


def fmt_fail(run: dict) -> str:
    f = failing(run)
    return "; ".join(f"{c.get('label')} = {c.get('value')} (기대 {c.get('expect')})" for c in f[:4]) if f else ""


_RATE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*=")


def recheck(cid: str, c: dict):
    """Recompute simple rules from the recorded value. True / False / None (cannot parse) / 'skip' (no rule)."""
    v = c.get("value")
    if cid == "start":
        x = fnum(v)
        return None if x is None or x <= 0 else x <= 5
    if cid == "stop_lag":
        x = fnum(v)
        return None if x is None else x <= 1.0
    if cid in ("false_shake", "false_twist"):
        x = fnum(v)
        return None if x is None else x <= 2
    if cid == "direction":
        x = fnum(v)
        return None if x is None else x >= 0.8
    if cid in ("rate1", "rate4"):
        m = _RATE.match(str(v))
        if not m or int(m.group(2)) <= 0:
            return None
        r = int(m.group(1)) / int(m.group(2))
        return 0.8 <= r <= 1.2
    if cid == "fps_each":
        xs = [fnum(p) for p in str(v).split("/")]
        return None if len(xs) != 4 or any(x is None for x in xs) else all(x >= 30 for x in xs)
    return "skip"


def evidence(run: dict | None, ids: list[str]) -> tuple[list[dict], list[str], list[str]]:
    """The required checks of a run. Returns (checks that count as evidence, FAIL reasons, cannot-judge reasons).
    A check is evidence only when it exists, has status pass/fail and a recorded value."""
    got, fails, unj = [], [], []
    if run is None:
        return got, fails, ["시나리오 기록 없음"]
    for cid in ids:
        c = check(run, cid)
        if c is None:
            unj.append(f"근거 항목 {cid} 없음")
            continue
        st, val = c.get("status"), c.get("value")
        if st not in ("pass", "fail", "warn", "info"):
            unj.append(f"{cid}: status 형식 오류 ({st!r})")
            continue
        if st == "fail":
            fails.append(f"{c.get('label')} = {val} (기대 {c.get('expect')})")
            got.append(c)
            continue
        if st in ("info", "warn"):
            unj.append(f"{cid}: 판정 근거가 아닌 항목 ({st})")
            continue
        if val is None or (isinstance(val, str) and not val.strip()):
            unj.append(f"{cid}: 값이 없는데 pass로 적혀 있음")
            continue
        rc = recheck(cid, c)
        if rc is None:
            unj.append(f"{cid}: 값 형식을 읽을 수 없음 ({str(val)[:30]!r})")
            continue
        if rc is False:
            fails.append(f"{c.get('label')}: 앱은 pass로 적었으나 기록된 값 {val} 은 기준을 넘음 (기대 {c.get('expect')})")
        got.append(c)
    return got, fails, unj


def need(rep: dict | None, sid: str):
    """-> (run, None) or (None, Row-like with verdict NOTRUN / FAIL)."""
    if rep is None:
        return None, Row("", "", NOTRUN, "test_report.json 없음")
    r = last_done(rep, sid)
    if not r:
        return None, Row("", "", NOTRUN, f"{sid} 미실시 또는 판정 없음")
    p = run_problem(r)
    if p:
        return None, Row("", "", FAIL, "보고 내부 모순: " + p)
    return r, None


def sess_zip(rep: dict | None, zips: list[Z], run: dict | None) -> Z | None:
    if not run or not rep:
        return None
    sid = next((s.get("session_id") for s in rep.get("sessions", []) if s.get("session_key") and s.get("session_key") == run.get("session_key")), None)
    return next((z for z in zips if z.session_id == sid and z.linked), None)


def real_days(rep: dict) -> tuple[list[str], list[str]]:
    """ST-06 days recomputed from runs[] (not from the report's own summary): finished PASS/FAIL run with a
    comfort answer and checks, no simulation evidence, local day from started_utc and tz_offset_min."""
    tz = rep.get("tz_offset_min")
    tz = float(tz) if isnum(tz) else 0.0
    days, notes = set(), []
    if not isnum(rep.get("tz_offset_min")):
        notes.append("보고에 tz_offset_min이 없어 UTC 날짜로 셈")
    for r in runs_of(rep, "ST-06"):
        if r.get("verdict") not in ("PASS", "FAIL"):
            continue
        if not (r.get("checks") and isinstance(r.get("answers"), dict) and r["answers"].get("comfort1") is not None):
            continue
        if run_sim_reasons(r, rep):
            continue
        try:
            t = parse_utc(r["started_utc"]) - tz * 60
        except (KeyError, TypeError, ValueError):
            notes.append("started_utc 형식 오류인 실행은 세지 않음")
            continue
        days.add(datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"))
    return sorted(days), notes


# ------------------------------------------------------------------ R rows
# Fixed classification: what the tool CAN judge by itself when the evidence exists.
#   자동 = decided from recorded values; 자동+사람 = decided by the tool only if the evidence is in the input (else a human step);
#   사람 = the tool prepares the evidence (contact sheet) but a person must look.
R_CLASS = {f"R{i}": "자동" for i in range(1, 17)}
R_CLASS.update({"R4": "사람", "R11": "자동+사람", "R12": "자동+사람", "R14": "자동+사람"})

R5_ST04 = [f"{t}_{k}" for t in ("turn_l1", "turn_r1", "turn_l10", "turn_r10") for k in ("turn", "map")] + ["yaw_offset"]
R5_ST06 = [f"walk{k}_{x}" for k in (1, 3, 10) for x in ("valid", "ratio")] + ["jump13_auto", "jump310_auto", "jump101_auto"]
R6_IDS = ["rate1", "rate4", "stop_lag", "false_shake", "false_twist", "direction"]
R7_IDS = ["close_latency", "A_eq_B", "audit", "audit_imu", "restore", "C_gt_B", "rapid_final"]
R8_ST08 = ["duration", "fps_each", "fps_end", "saved_even", "temp", "freeze"]
R8_ST09 = ["export_ok", "frames", "no_leak", "file_saved"]
R10_IDS = ["denied_shown", "text", "frames0"]


def r_rows(rep: dict | None, zips: list[Z], sheet: Path | None, frows_by_zip: dict) -> list[Row]:
    R: list[Row] = []
    lz = [z for z in zips if z.linked]  # zips that belong to this report (or no report given)

    def add(i, name, verdict, ev="", human="", cls="자동"):
        R.append(Row(f"R{i}", name, verdict, ev, human, cls))

    def judged(i, name, run, ids, tail="", human="", cls="자동", pass_verdict=PASS):
        """Common rule: FAIL if any required check failed, 판정 불가 if evidence is missing, else PASS."""
        got, fails, unj = evidence(run, ids)
        ev = " · ".join(f"{c.get('label')}: {c.get('value')}" for c in got[:4] if c.get("status") == "pass") + tail
        if fails:
            add(i, name, FAIL, ev + " → " + "; ".join(fails[:3]), "", cls)
        elif unj:
            add(i, name, UNJ, (ev + " · " if ev else "") + "근거 부족: " + "; ".join(unj[:4]), human or "해당 시나리오를 처음부터 다시 실행해 보고를 새로 내려받기", cls)
        else:
            add(i, name, pass_verdict, ev, human, cls)

    def sim_tag(*runs):
        return " [모의]" if any(r and run_sim_reasons(r, rep or {}) for r in runs) else ""

    # R1 AR start
    run, miss = need(rep, "ST-01")
    N1 = "HTTPS에서 AR 시작 (≤5초, 버튼 보임)"
    if miss:
        add(1, N1, miss.verdict, miss.evidence, "ST-01을 목록에서 시작", "자동")
    else:
        c = check(run, "start")
        if c and c.get("status") == "info" and c.get("value") is not None and not isnum(c.get("value")):
            add(1, N1, HUMAN, "시작 시간이 측정되지 않음", "ST-01을 목록에서 시작해 다시 재기", "자동+사람")
        else:
            judged(1, N1, run, ["start"], tail=" s · [보여요]를 눌러 DOM 오버레이 버튼이 보였음" + (" [모의: 가상 시계]" if sim_tag(run) else ""))
    # R2 fps
    r1, m1 = need(rep, "ST-01")
    r8, m8 = need(rep, "ST-08")
    N2 = "fps ≥ 30, 10분 뒤 ≥ 90%"
    if (m1 and m1.verdict == FAIL) or (m8 and m8.verdict == FAIL):
        add(2, N2, FAIL, (m1 or m8).evidence)
    else:
        parts, bad, unj = [], [], []
        if r1:
            m = r1.get("run_fps")
            mean, low = (fnum(m.get("mean_fps")), fnum(m.get("low1_fps"))) if isinstance(m, dict) else (None, None)
            if mean is None or mean <= 0:
                unj.append("ST-01 run_fps.mean_fps 없음/0")
            else:
                parts.append(f"ST-01 평균 {mean} / 하위1% {low}")
                if mean < 30:
                    bad.append("ST-01 평균 < 30")
        if r8:
            got, fails, u = evidence(r8, ["fps_each", "fps_end"])
            unj += u
            bad += fails
            parts += [f"ST-08 {c.get('label')}: {c.get('value')}" for c in got if c.get("status") == "pass"]
        for z in [x for x in lz if isinstance(x.ext.get("perf"), dict)][:2]:
            pf = z.ext["perf"]
            mf = fnum(pf.get("mean_fps"))
            if mf is None or mf <= 0:
                unj.append(f"[{z.session_id}] perf.mean_fps 없음/0")
                continue
            parts.append(f"[{z.session_id}] 세션 전체 평균 {mf} / 하위1% {pf.get('low1_fps')} · 스플랫 {pf.get('splat_count')}")
            if mf < 30:
                bad.append(f"{z.session_id} 세션 평균 < 30")
        tag = " [모의: 가상 시계 60Hz]" if sim_tag(r1, r8) else ""
        if bad:
            add(2, N2, FAIL, " · ".join(parts) + " → " + ", ".join(bad))
        elif unj:
            add(2, N2, UNJ, " · ".join(parts) + (" · " if parts else "") + "근거 부족: " + "; ".join(unj[:4]), "ST-01·ST-08을 다시 실행")
        elif r1 and r8:
            add(2, N2, PASS, " · ".join(parts) + tag, "스플랫 100만 개 변형(?n=1000000)은 별도 시험", "자동+사람")
        else:
            add(2, N2, NOTRUN, " · ".join(parts), "ST-08(10분)을 실행", "자동")
    # R3 camera size
    N3 = "카메라 이미지 크기 → 저장 크기 기록"
    z0 = next((z for z in lz if isinstance(dget(z.ext, "capture", "camera_image"), dict)), None)
    if z0:
        c = z0.ext["capture"]
        vals = [dget(c, "camera_image", "width"), dget(c, "camera_image", "height"), dget(c, "stored_image", "width"), dget(c, "stored_image", "height")]
        if not all(isnum(x) and x > 0 for x in vals):
            add(3, N3, UNJ, f"[{z0.session_id}] 카메라/저장 이미지 크기 값이 없거나 0 이하 {vals}")
        else:
            add(3, N3, PASS, f"카메라 {vals[0]}×{vals[1]} → 저장 {vals[2]}×{vals[3]} (cap_scale {c.get('scale')}) [{z0.session_id}]" + (" [모의]" if z0.simulated else ""))
    else:
        add(3, N3, NOTRUN, "연결된 세션 zip 없음" + (f" ({', '.join(z.link_note for z in zips if not z.linked)})" if any(not z.linked for z in zips) else ""), "ST-09 zip 필요")
    # R4 orientation
    run, miss = need(rep, "ST-01")
    ans = (run.get("answers") or {}).get("orient") if run else None
    sheet_note = f"contact_sheet 파일: {sheet}" if sheet else "--sheet 로 contact_sheet.jpg를 만들어 열기"
    if miss and miss.verdict == FAIL:
        add(4, "저장 이미지 방향 (똑바름)", FAIL, miss.evidence)
    elif ans in ("flipped", "sideways"):
        add(4, "저장 이미지 방향 (똑바름)", FAIL, f"사용자 응답: {ans}", "camera-capture.js의 uFlipY 한 줄 수정 (T-005 보고 6장 2번)", "자동+사람")
    elif ans == "upright" and z0:
        add(4, "저장 이미지 방향 (똑바름)", HUMAN, f"사용자 응답: 똑바름 (썸네일) · {sheet_note}", "contact_sheet의 사진 위쪽이 실제 장면의 위쪽(하늘·천장)인지 눈으로 확인. 코드로는 판정할 수 없음", "사람")
    else:
        add(4, "저장 이미지 방향 (똑바름)", HUMAN if z0 else NOTRUN, f"사용자 응답: {ans or '없음'} · {sheet_note}", "contact_sheet로 확인 (ST-01 질문에도 답하기)", "사람")
    # R5 rotation / scale
    run4, m4 = need(rep, "ST-04")
    run6, m6 = need(rep, "ST-06")
    N5 = "회전 1:1, 배율 전환 튐 없음, 1 m → 1·3·10 m"
    if (m4 and m4.verdict == FAIL) or (m6 and m6.verdict == FAIL):
        add(5, N5, FAIL, (m4 if m4 and m4.verdict == FAIL else m6).evidence)
    elif m4 and m6:
        add(5, N5, NOTRUN, "ST-04, ST-06 미실시", "ST-04·ST-06 실행")
    elif m4 or m6:
        add(5, N5, NOTRUN, f"{'ST-04' if m4 else 'ST-06'} 미실시", "ST-04·ST-06 둘 다 실행")
    else:
        g4, f4, u4 = evidence(run4, R5_ST04)
        g6, f6, u6 = evidence(run6, R5_ST06)
        ev = [f"ST-04 {run4['verdict']}", f"ST-06 {run6['verdict']}"]
        for k in ("jump13_auto", "jump310_auto", "jump101_auto"):
            c = check(run6, k)
            if c and c.get("status") == "pass":
                ev.append(f"{str(c.get('label')).split(' 전환')[0]} 튐 {c.get('value')}")
        for k in (1, 3, 10):
            c = check(run6, f"walk{k}_ratio")
            if c and c.get("status") == "pass":
                ev.append(f"×{k} 1 m → {str(c.get('value')).split('=')[-1].strip()} 배")
        tag = " [모의]" if sim_tag(run4, run6) else ""
        if f4 or f6:
            add(5, N5, FAIL, " · ".join(ev) + tag + " → " + "; ".join((f4 + f6)[:3]))
        elif u4 or u6:
            add(5, N5, UNJ, " · ".join(ev) + tag + " · 근거 부족: " + "; ".join((u4 + u6)[:4]), "ST-04·ST-06을 처음부터 다시 실행")
        else:
            add(5, N5, PASS, " · ".join(ev) + tag)
    # R6 steps
    run, miss = need(rep, "ST-05")
    N6 = "제자리 걷기 감지율·오감지·정지"
    if miss:
        add(6, N6, miss.verdict, "ST-05 미실시" if miss.verdict == NOTRUN else miss.evidence, "ST-05 실행" if miss.verdict == NOTRUN else "")
    else:
        cal = run.get("calibration") if isinstance(run.get("calibration"), dict) else {}
        judged(6, N6, run, R6_IDS, tail=f" · 보정 peakMin {cal.get('peakMin')}" + (" [모의]" if sim_tag(run) else ""))
    # R7 shutter (app self-check + file cross-check)
    run, miss = need(rep, "ST-07")
    N7 = "셔터: 1초 안 좌석, 닫힌 동안 저장 불변, 복귀"
    if miss:
        add(7, N7, miss.verdict, "ST-07 미실시" if miss.verdict == NOTRUN else miss.evidence, "ST-07 실행" if miss.verdict == NOTRUN else "")
    else:
        got, fails, unj = evidence(run, R7_IDS)
        gps_c = check(run, "audit_gps")
        gps_note = f"GPS {gps_c.get('value')}" if gps_c and gps_c.get("status") in ("pass", "fail") else "GPS 표본 없음: 이 부분은 판정 불가 (필수 아님)"
        ev = f"앱 자체 판정 {run['verdict']}: " + " · ".join(f"{c.get('label')} {c.get('value')}" for c in got if c.get("id") in ("close_latency", "A_eq_B", "audit", "audit_imu")) + f" · {gps_note}"
        if gps_c and gps_c.get("status") == "fail":
            fails.append(f"{gps_c.get('label')}: {gps_c.get('value')}")
        z7 = sess_zip(rep, lz, run)
        if fails:
            add(7, N7, FAIL, ev + " → " + "; ".join(fails[:3]))
        elif unj:
            add(7, N7, UNJ, ev + " · 근거 부족: " + "; ".join(unj[:4]), "ST-07을 처음부터 다시 실행 (동작 센서 허용)")
        elif z7 is None:
            # the file cross-check is possible only with the zip of the ST-07 session
            add(7, N7, HUMAN, ev + " · ST-07 세션 zip 없음", "ST-07 직후 [내보내기]로 zip을 만들어 이 도구에 넣기 (파일 안 프레임·시각 대조)", "자동+사람")
        else:
            fz = {r.id: r for r in frows_by_zip[z7.session_id]}
            f4, f7, f7g = fz.get("F4"), fz.get("F7"), fz.get("F7g")
            st = (run.get("measures") or {}).get("shutter_times", {}) or {}
            diffs = []
            evs = z7.ext.get("shutter_events", [])
            for typ, key in (("close", "last_close_utc"), ("open", "last_open_utc")):
                u = st.get(key)
                cand = [e for e in evs if isinstance(e, dict) and e.get("type") == typ and e.get("utc")]
                if u and cand:
                    try:
                        diffs.append(min(abs(parse_utc(e["utc"]) - parse_utc(u)) for e in cand))
                    except (ValueError, TypeError):
                        pass
            tmatch = len(diffs) == 2 and max(diffs) <= 2.5
            file_ev = " · ".join(f"{k}: {r.verdict}" for k, r in (("F4 프레임", f4), ("F7 IMU", f7), ("F7g GPS", f7g)) if r)
            if any(r and r.verdict == FAIL for r in (f4, f7, f7g)) or (diffs and not tmatch):
                add(7, N7, FAIL, ev + f" · 파일 대조: {file_ev} · 앱 기록 시각과 파일 셔터 이벤트 차이 {', '.join(f'{d:.2f}s' for d in diffs) or '대조 불가'}")
            elif not diffs or not tmatch or not f4 or f4.verdict != PASS or not f7 or f7.verdict != PASS:
                add(7, N7, UNJ, ev + f" · 파일 대조: {file_ev} · 시각 차이 {', '.join(f'{d:.2f}s' for d in diffs) or '대조 불가'} → 파일 쪽 근거가 충분하지 않아 PASS를 내지 않음", "ST-07 → ST-09를 같은 세션에서 (셔터 구간·IMU가 있어야 함)")
            else:
                add(7, N7, PASS, ev + f" · 파일 대조: {file_ev} · 앱 시각과 파일 이벤트 차이 {', '.join(f'{d:.2f}s' for d in diffs)}" + (" [모의]" if sim_tag(run) else ""))
    # R8 10 min
    run8, m8 = need(rep, "ST-08")
    run9, m9 = need(rep, "ST-09")
    N8 = "10분: 발열·fps·힙·내보내기 시간·파일 크기"
    if (m8 and m8.verdict == FAIL) or (m9 and m9.verdict == FAIL):
        add(8, N8, FAIL, (m8 if m8 and m8.verdict == FAIL else m9).evidence)
    elif m8:
        add(8, N8, NOTRUN, "ST-08 미실시", "ST-08 → 바로 ST-09")
    else:
        g8, f8, u8 = evidence(run8, R8_ST08)
        g9, f9, u9 = evidence(run9, R8_ST09) if run9 else ([], [], [])
        ev = [f"ST-08 {run8['verdict']}"] + [f"{c.get('label')} {c.get('value')}" for c in g8 if c.get("id") in ("temp", "saved_even") and c.get("status") == "pass"]
        heap = check(run8, "heap")
        if heap and heap.get("status") == "pass":
            ev.append(f"힙 {heap.get('value')}")
        if run9:
            ev += [f"ST-09 내보내기 {(check(run9, 'seconds') or {}).get('value')} s · {(check(run9, 'size') or {}).get('value')} MB"]
        tail = (" [모의]" if sim_tag(run8) else "")
        if f8 + f9:
            add(8, N8, FAIL, " · ".join(ev) + tail + " → " + "; ".join((f8 + f9)[:3]))
        elif u8 or u9:
            add(8, N8, UNJ, " · ".join(ev) + tail + " · 근거 부족: " + "; ".join((u8 + u9)[:4]), "ST-08 → ST-09를 처음부터 다시 실행")
        elif not run9:
            add(8, N8, NOTRUN, " · ".join(ev) + tail, "ST-09 미실시")
        else:
            add(8, N8, PASS, " · ".join(ev) + tail)
    # R9 validator
    N9 = "실기기 zip → validate.py 통과 (0 오류)"
    if lz:
        bad = [z for z in lz if not (z.validator["ok"] and not z.validator["errors"])]
        add(9, N9, FAIL if bad else PASS, " · ".join(f"{z.session_id}: 오류 {len(z.validator['errors'])} 경고 {len(z.validator['warnings'])}" for z in lz) + (" [모의]" if any(z.simulated for z in lz) else ""))
    else:
        add(9, N9, NOTRUN, "연결된 zip 없음" + (f" ({'; '.join(z.link_note for z in zips if not z.linked)})" if any(not z.linked for z in zips) else ""), "ST-09로 zip 내보내기")
    # R10 permission
    run, miss = need(rep, "ST-10")
    N10 = "카메라 거부 안내, 동작 센서 차단 안내"
    if miss:
        add(10, N10, miss.verdict, "ST-10 미실시" if miss.verdict == NOTRUN else miss.evidence, "ST-10 실행" if miss.verdict == NOTRUN else "")
    else:
        d = (run.get("measures") or {}).get("denied")
        r10b, mb = need(rep, "ST-10b")
        got, fails, unj = evidence(run, R10_IDS)
        if not isinstance(d, dict):
            unj.append("measures.denied(크롬이 낸 오류)가 없음")
            d = {}
        if mb and mb.verdict == FAIL:
            fails.append(mb.evidence)
        if r10b:
            fails += evidence(r10b, ["blocked", "banner", "rest_ok"])[1]
        ev = f"ST-10 {run['verdict']} · 크롬 오류 {d.get('errName')}: {str(d.get('errMessage') or '')[:60]} (카메라 권한 {d.get('cameraPermission')})"
        ev += f" · ST-10b {r10b['verdict']}" if r10b else " · ST-10b 미실시(선택)"
        if fails:
            add(10, N10, FAIL, ev + " → " + "; ".join(fails[:3]))
        elif unj:
            add(10, N10, UNJ, ev + " · 근거 부족: " + "; ".join(unj[:4]), "ST-10을 다시 실행")
        else:
            add(10, N10, PASS, ev + (" [모의]" if sim_tag(run) else ""))
    # R11 depth
    N11 = "depth-sensing 지원·동시 사용·fps 영향"
    zd = next((z for z in lz if isinstance(z.ext.get("depth_sensing"), dict) and z.ext["depth_sensing"].get("requested")), None)
    if zd:
        ds = zd.ext["depth_sensing"]
        st = ds.get("status")
        add(11, N11, PASS if st == "active" else FAIL, f"[{zd.session_id}] 상태 {st}, 표본 {ds.get('samples')}, 최소 거리 {ds.get('min_nearest')}", "벽 50 cm에서 표시 거리·경고 진동은 사람이 확인 (기록지에 적기)", "자동+사람")
    else:
        add(11, N11, NOTRUN, "?depth=1 로 만든 연결 zip 없음", "주소 끝에 ?depth=1 을 붙여 ST-03 변형을 하고 zip 내보내기", "자동+사람")
    # R12 tracking: a frame saved strictly between the start and the end of a weak/lost spell is a leak.
    # The end point is the first normal event (that frame is allowed), so the interval is OPEN at both ends.
    N12 = "추적 약함/상실 보고와 경고, 저장 멈춤"

    def tcounts(z):
        c = dget(z.ext, "tracking", "counts", default={})
        return (c.get("lost") if isnum(c.get("lost")) else 0) + (c.get("weak") if isnum(c.get("weak")) else 0)

    zt = next((z for z in lz if tcounts(z) > 0), None)
    if zt:
        tr = zt.ext["tracking"]
        evs = [e for e in (tr.get("events") or []) if isinstance(e, dict) and e.get("type") == "tracking" and isnum(e.get("t"))]
        bad_iv, cur, t0 = [], "normal", None
        for e in evs:
            if cur != "normal" and e.get("value") == "normal" and t0 is not None:
                bad_iv.append((t0, e["t"]))
            if e.get("value") != "normal" and cur == "normal":
                t0 = e["t"]
            cur = e.get("value")
        if cur != "normal" and t0 is not None:
            bad_iv.append((t0, float("inf")))
        if not evs:
            add(12, N12, UNJ, f"[{zt.session_id}] 약함/상실 횟수는 있으나 추적 이벤트 목록이 비어 구간을 알 수 없음")
        else:
            n_in = sum(1 for p in zt.poses if any(a < p[1] < b for a, b in bad_iv))
            run2 = last_done(rep, "ST-02") if rep else None
            warn = check(run2, "warning_shown") if run2 else None
            ev = f"[{zt.session_id}] 약함 {tr['counts'].get('weak')}회 · 상실 {tr['counts'].get('lost')}회 · 초 {tr.get('seconds_by_state')} · 약함/상실 구간 안 저장 프레임 {n_in} (0이어야 함, 끝점 제외)"
            if warn:
                ev += f" · 경고 표시: {warn.get('value')}"
            add(12, N12, FAIL if n_in > 0 or (warn and warn.get("status") == "fail") else PASS, ev + (" [모의]" if zt.simulated else ""))
    else:
        add(12, N12, HUMAN if lz else NOTRUN, "추적이 약해진 적이 없음 → 크롬이 약함/상실을 어떻게 알리는지 미관측", "어두운 방에서 렌즈를 손으로 가려 추적 상실을 일으킨 뒤(ST-02) 다시 내보내기", "사람")
    # R13 local floor
    N13 = "local-floor 사용 (meta.world_frame.type)"
    if lz:
        zf = lz[-1]
        ty = dget(zf.meta, "world_frame", "type")
        if not isinstance(ty, str):
            add(13, N13, UNJ, f"[{zf.session_id}] meta.world_frame.type 값이 없음")
        else:
            add(13, N13, PASS if ty == "webxr_local_floor" else FAIL, f"{ty} [{zf.session_id}]" + (" [모의]" if zf.simulated else ""))
    else:
        add(13, N13, NOTRUN, "연결된 zip 없음")
    # R14 IMU axes
    N14 = "IMU 축·부호 (세로 ay≈+9.8, 눕힘 az≈+9.8)"
    zi = next((z for z in lz if (z.sdir / "imu.csv").exists()), None)
    d = None
    if zi:
        try:
            d = np.loadtxt(zi.sdir / "imu.csv", delimiter=",", skiprows=1, ndmin=2)
            if d.shape[0] == 0 or d.shape[1] < 4:
                d = None
        except (ValueError, OSError):
            d = None
    if zi and d is None:
        add(14, N14, UNJ, f"[{zi.session_id}] imu.csv에 읽을 수 있는 행이 없음")
    elif zi:
        t, a = d[:, 0], d[:, 1:4]
        found = {"portrait": None, "flat": None, "portrait_flipped": None}
        step = max(1, int(len(t) / 6000))
        t, a = t[::step], a[::step]
        win = 40
        for i in range(0, len(t) - win, win // 2):
            seg = a[i : i + win]
            if seg.std(axis=0).max() > 0.5:
                continue
            m = seg.mean(axis=0)
            if m[1] > 8.5 and abs(m[0]) < 3 and abs(m[2]) < 3:
                found["portrait"] = found["portrait"] or m.round(2).tolist()
            elif m[1] < -8.5 and abs(m[0]) < 3 and abs(m[2]) < 3:
                found["portrait_flipped"] = found["portrait_flipped"] or m.round(2).tolist()
            elif m[2] > 8.5 and abs(m[0]) < 3 and abs(m[1]) < 3:
                found["flat"] = found["flat"] or m.round(2).tolist()
        ev = f"[{zi.session_id}] 세로 정지(ay≈+9.8): {found['portrait']} · 눕힘(az≈+9.8): {found['flat']}" + (f" · 세로가 −9.8: {found['portrait_flipped']}" if found["portrait_flipped"] else "")
        if found["portrait_flipped"]:
            add(14, N14, FAIL, ev, "")
        elif found["portrait"] and found["flat"]:
            add(14, N14, PASS, ev + (" [모의]" if zi.simulated else ""))
        else:
            add(14, N14, HUMAN, ev, "T-005 보고 7.2-E: AR 중 폰을 세로로 5초 → 탁자에 눕혀 5초 → 내보내기 (둘 다 있어야 자동 판정)", "자동+사람")
    else:
        add(14, N14, NOTRUN, "imu.csv 없음", "7.2-E 수행")
    # R15 context loss: the runtime keys must EXIST in every zip; a missing key is not "0 losses"
    N15 = "WebGL 컨텍스트 손실 0회"
    if lz:
        no_key = [z.session_id for z in lz if not (isinstance(z.ext.get("runtime"), dict) and isinstance(z.ext["runtime"].get("context_lost"), bool))]
        lost = [z for z in lz if dget(z.ext, "runtime", "context_lost") is True]
        errs = []
        if rep:
            for r in rep.get("runs", []):
                errs += [e for e in (dget(r, "events", "event_log", default=[]) or []) if isinstance(e, dict) and "contextlost" in str(e.get("name", "")).lower()]
        if lost or errs:
            add(15, N15, FAIL, f"zip {len(lz)}개 중 손실 {len(lost)}개 · 보고의 contextlost 이벤트 {len(errs)}")
        elif no_key:
            add(15, N15, UNJ, f"extensions.t005.runtime.context_lost 값이 없는 zip: {', '.join(no_key)} (키가 없는 것을 손실 0회로 읽지 않음)")
        else:
            add(15, N15, PASS, f"zip {len(lz)}개 중 손실 0개 (runtime.context_lost=false를 모두 확인)" + (" [모의: 실기기 GPU 아님]" if any(z.simulated for z in lz) else ""))
    else:
        add(15, N15, NOTRUN, "연결된 zip 없음")
    # R16 3 distinct days: RECOMPUTED from runs[], the report's own summary is only compared
    N16 = "사용자 시험 3회 (ST-06, 서로 다른 날)"
    if rep:
        days, notes = real_days(rep)
        n = len(days)
        sm = rep.get("summary") if isinstance(rep.get("summary"), dict) else {}
        claimed_n, claimed_days = sm.get("acceptance4_runs_on_distinct_days"), sm.get("st06_days")
        allr = [r for r in runs_of(rep, "ST-06") if r.get("verdict") in ("PASS", "FAIL")]
        n_sim = sum(1 for r in allr if run_sim_reasons(r, rep))
        mism = (claimed_n is not None and claimed_n != n) or (isinstance(claimed_days, list) and sorted(claimed_days) != days)
        note = (" · " + "; ".join(notes)) if notes else ""
        if mism:
            add(16, N16, FAIL, f"보고 요약({claimed_n}일 {claimed_days})이 runs[]에서 다시 센 값({n}일 {days})과 다름 → 요약을 믿지 않음{note}")
        elif n >= 3:
            add(16, N16, PASS, f"{n}일: {', '.join(days)} (runs[]에서 다시 계산, 모의 {n_sim}회 제외){note}")
        else:
            add(16, N16, NOTRUN, f"실기기 ST-06 완료 {n}일 / 3일" + (f" (모의 증거가 있는 {n_sim}회는 세지 않음)" if n_sim else "") + note, "서로 다른 날 ST-06을 끝까지 하기")
    else:
        add(16, N16, NOTRUN, "test_report.json 없음")
    return R


# ------------------------------------------------------------------ contact sheet
def contact_sheet(zips: list[Z], out: Path, n: int = 8) -> bool:
    z = next((z for z in zips if (z.sdir / "rgb").exists() and list((z.sdir / "rgb").glob("*.jpg"))), None)
    if not z:
        return False
    imgs = sorted((z.sdir / "rgb").glob("*.jpg"))
    pick = [imgs[int(i * (len(imgs) - 1) / max(1, n - 1))] for i in range(min(n, len(imgs)))]
    tiles = []
    for p in pick:
        im = Image.open(p).convert("RGB")
        im.thumbnail((200, 360))
        tile = Image.new("RGB", (im.width, im.height + 16), "white")
        tile.paste(im, (0, 16))
        ImageDraw.Draw(tile).text((2, 2), f"{p.stem} (위쪽 ↑)", fill="black")
        tiles.append(tile)
    W = sum(t.width + 6 for t in tiles)
    H = max(t.height for t in tiles)
    sheet = Image.new("RGB", (W, H), "#888")
    x = 0
    for t in tiles:
        sheet.paste(t, (x, 0))
        x += t.width + 6
    sheet.save(out, quality=88)
    return True


# ------------------------------------------------------------------ markdown
def md_escape(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def table(rows: list[Row], with_id=True) -> str:
    out = ["| # | 항목 | 판정 | 근거 값 | 사람이 볼 것 | 구분 |", "|---|---|---|---|---|---|"]
    mark = {PASS: "PASS", FAIL: "**FAIL**", HUMAN: "사람 확인 필요", UNJ: "판정 불가", NOTRUN: "미실시"}
    for r in rows:
        out.append(f"| {r.id} | {md_escape(r.name)} | {mark[r.verdict]} | {md_escape(r.evidence)} | {md_escape(r.human) or '-'} | {r.cls} |")
    return "\n".join(out)




def scenario_section(rep: dict) -> str:
    lines = ["| 시나리오 | 앱이 낸 판정 | 횟수 | 실패한 항목 (값 / 기대) | 모의 |", "|---|---|---|---|---|"]
    for sid in ["ST-01", "ST-02", "ST-03", "ST-04", "ST-05", "ST-06", "ST-07", "ST-08", "ST-09", "ST-10", "ST-10b"]:
        rs = runs_of(rep, sid)
        if not rs:
            lines.append(f"| {sid} | 미실시 | 0 | - | |")
            continue
        r = rs[-1]
        fails = "; ".join(f"{c.get('label')} = {c.get('value')} (기대 {c.get('expect')})" for c in failing(r)[:5]) or "-"
        lines.append(f"| {sid} {r.get('title','')} | {r.get('verdict')} | {len(rs)} | {md_escape(fails)} | {'예' if run_sim_reasons(r, rep) else ''} |")
    return "\n".join(lines)




def s1_row(rep: dict) -> Row:
    """S1: the app's own verdict per scenario. No judged scenario at all is NOT a pass."""
    latest, problems = {}, []
    for r in rep.get("runs", []):
        if r.get("verdict") in ("PASS", "FAIL"):
            latest[r["scenario"]] = r
            p = run_problem(r)
            if p:
                problems.append(p)
    bad = sorted(k for k, v in latest.items() if v["verdict"] == "FAIL")
    name = "앱 자체 판정: 시나리오별 최신 결과에 FAIL 없음"
    if problems:
        return Row("S1", name, FAIL, "보고 내부 모순: " + "; ".join(problems[:3]))
    if bad:
        return Row("S1", name, FAIL, f"FAIL: {', '.join(bad)} (아래 C표에 값)")
    if not latest:
        return Row("S1", name, NOTRUN, "판정된(PASS/FAIL) 시나리오가 0개라 판정할 것이 없음")
    return Row("S1", name, PASS, f"판정된 {len(latest)}개 시나리오 모두 PASS ({', '.join(sorted(latest))})")


def run(args) -> int:
    rep = load_report(args.report) if args.report else None
    zips: list[Z] = []
    with tempfile.TemporaryDirectory(prefix="pw_check_") as work_s:
        work = Path(work_s)
        for zp in args.zip:
            zips.append(load_zip(Path(zp), work, Path(args.validator)))
        link_rows = link_zips_to_report(zips, rep)
        sheet = Path(args.sheet) if args.sheet else None
        lz = [z for z in zips if z.linked]
        if sheet and not contact_sheet(lz, sheet):
            sheet = None
        frows, frows_by_zip = [], {}
        for z in zips:
            rows = file_checks(z)
            frows_by_zip[z.session_id] = rows
            frows += rows
        frows += link_rows
        rrows = r_rows(rep, zips, sheet, frows_by_zip)
        for r in rrows:
            r.cls = R_CLASS[r.id]
    if rep:
        frows.append(s1_row(rep))
    all_rows = frows + rrows
    cnt = {v: sum(r.verdict == v for r in all_rows) for v in (PASS, FAIL, HUMAN, UNJ, NOTRUN)}
    n_fail, n_pass, n_h, n_u, n_nr = cnt[FAIL], cnt[PASS], cnt[HUMAN], cnt[UNJ], cnt[NOTRUN]
    sim_reasons = []
    if rep:
        env = report_env_sim_reasons(rep)
        if rep.get("simulated"):
            sim_reasons.append("report.simulated=true")
        sim_reasons += [f"보고 {x}" for x in env]
        for r in rep.get("runs", []):
            for x in run_sim_reasons(r, {"sessions": rep.get("sessions", [])}):
                sim_reasons.append(f"{r.get('scenario')} {x}")
        for s in rep.get("sessions", []):
            if session_is_sim(s):
                sim_reasons.append(f"세션 {s.get('session_id')} 모의")
    for z in zips:
        sim_reasons += [f"zip {z.session_id}: {x}" for x in z.sim_reasons]
    sim_reasons = list(dict.fromkeys(sim_reasons))
    simulated = bool(sim_reasons)
    faults = sorted({r.get("fault") for r in (rep or {}).get("runs", []) if r.get("fault")} | {dget(z.ext, "test_mode", "fault_injected") for z in zips} - {None})
    if n_fail:
        overall = "NO-GO (FAIL 있음)"
    elif n_h or n_u or n_nr:
        overall = "보류 (사람 확인·판정 불가·미실시 항목 있음)"
    elif not (rrows and zips and rep):
        overall = "보류 (입력이 부족함)"
    else:
        overall = "GO"
    if simulated:
        overall = f"SIM — 모의 실행 결과이므로 실기기 판정이 아님 (도구가 계산한 값: {overall})"
    auto_rr = [r for r in rrows if r.cls == "자동"]
    partial_rr = [r for r in rrows if r.cls == "자동+사람"]
    human_rr = [r for r in rrows if r.cls == "사람"]
    L = [f"# {args.title}", ""]
    L.append(f"- 검수 도구: `test/check_export.py` · 입력: zip {len(zips)}개" + (f" ({', '.join(z.path.name for z in zips)})" if zips else "") + f" · 보고서: {Path(args.report).name if args.report else '없음'}")
    if rep:
        L.append(f"- 시험 보고: build `{rep.get('build')}` · report_id `{rep.get('report_id')}` · 기기 {dget(rep, 'device', 'model')} · 저장소 영속 {rep.get('persistent_storage')} · 실행 {len(rep.get('runs', []))}건")
    if simulated:
        L.append("- **모의 실행 표시(SIMULATED)**: 가상 시계·스크립트 몸·가짜 카메라로 만든 기록입니다. 실기기 결과로 쓰지 않습니다.")
        L.append("  - 모의로 본 근거: " + " · ".join(sim_reasons[:8]) + (" …" if len(sim_reasons) > 8 else ""))
    if faults:
        L.append(f"- **결함 주입 실행**: {', '.join(faults)} — FAIL이 잡혀야 하는 실행입니다.")
    L += ["", f"**1차 판정: {overall}** · PASS {n_pass} · FAIL {n_fail} · 사람 확인 필요 {n_h} · 판정 불가 {n_u} · 미실시 {n_nr}", ""]
    L.append(f"R1~R16 중 자동 판정 {len(auto_rr)}개 / 자동+사람 {len(partial_rr)}개 / 사람 {len(human_rr)}개 (이번 입력에서 실제로 PASS·FAIL이 난 항목 {sum(r.verdict in (PASS, FAIL) for r in rrows)}개)")
    L.append("종료 코드: 0 = FAIL 없음 · 1 = FAIL 있음 · 2 = 입력 오류 · 3 = 도구 오류")
    L += ["", "## A. 파일 점검 (zip)", ""]
    L.append(table(frows) if frows else "zip이 없습니다. ST-09에서 내보낸 zip을 `--zip`으로 넣으세요.")
    L += ["", "## B. R1~R16 (T-005 보고 7.1)", "", table(rrows), ""]
    if rep:
        L += ["## C. 시나리오별 앱 자체 판정 (test_report.json)", "", scenario_section(rep), ""]
        sm = rep.get("summary") if isinstance(rep.get("summary"), dict) else {}
        days, _ = real_days(rep)
        L.append(f"- 수용 기준 4(ST-06 서로 다른 날 3회): runs[]에서 다시 센 실기기 {len(days)}일 {days} (보고 요약: {sm.get('acceptance4_runs_on_distinct_days')}일)")
        cal = rep.get("step_calibration") if isinstance(rep.get("step_calibration"), dict) else None
        if cal:
            L.append(f"- 걸음 감지 보정: peakMin {cal.get('peakMin')} (허용 범위 {cal.get('lo')}~{cal.get('hi')}), 기본값에서 {cal.get('default_count')}걸음 → 실제 {cal.get('actual')}걸음" + (" [모의]" if cal.get("simulated") else ""))
        unl = [s for s in rep.get("sessions", []) if s.get("session_id") not in {z.session_id for z in zips}]
        if unl:
            L.append(f"- 보고서에는 있으나 이번에 넣지 않은 zip: {', '.join(str(s.get('session_id')) for s in unl)}")
    text = "\n".join(L) + "\n"
    if args.out:
        Path(args.out).write_text(text)
    else:
        print(text)
    if args.json:
        Path(args.json).write_text(json.dumps({"overall": overall, "counts": {"pass": n_pass, "fail": n_fail, "human": n_h, "unjudgeable": n_u, "notrun": n_nr}, "simulated": simulated, "sim_reasons": sim_reasons, "faults": faults,
                                                "rows": [r.__dict__ for r in all_rows]}, ensure_ascii=False, indent=1))
    return EXIT_FAIL if n_fail else EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zip", action="append", default=[], help="exported session zip (repeat for several)")
    ap.add_argument("--report", help="test_report.json from the app's test mode")
    ap.add_argument("--out", help="write the Markdown here (default: stdout)")
    ap.add_argument("--json", help="also write a machine-readable summary")
    ap.add_argument("--sheet", help="write a contact sheet of saved frames (for the R4 check)")
    ap.add_argument("--validator", default=str(DEFAULT_VALIDATOR))
    ap.add_argument("--title", default="S23 스파이크 검수 1차 판정")
    args = ap.parse_args(argv)  # argparse itself exits with 2 on bad arguments
    try:
        return run(args)
    except InputError as e:
        print(f"입력 오류: {e}", file=sys.stderr)
        return EXIT_INPUT
    except ToolError as e:
        print(f"도구 오류 (FAIL 아님): {e}", file=sys.stderr)
        return EXIT_TOOL
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f"도구 내부 오류 (FAIL 아님): {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_TOOL


if __name__ == "__main__":
    sys.exit(main())
