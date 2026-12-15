"""Error injection catalogue (T-011 acceptance 2). Each entry is written down BEFORE the run with the stage
and code that should catch it; ``rehearsal`` fills in what actually happened.

Inbox-level errors are extra captures in their own day folders (they never touch the 67 plan captures),
so the plan funnel and the error table stay separate.
"""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

from tools.sim.capture import Defects, GpxOpts
from tools.sim.plan import Builder, _utc

# id, error, how, expected stage, expected code / message
CATALOG = [
    ("E01", "메모 키 오타", "`scnee=S1` (scene 없음)", "inbox", "E_INBOX_MEMO"),
    ("E02", "area에 지역 접두사", "`area=se-malmo-lund`", "inbox", "E_INBOX_MEMO (장소 이름만, area=lund)"),
    ("E03", "잘못된 tz", "`tz=Europe/Stokholm`", "inbox", "E_INBOX_MEMO"),
    # T-014b: E04, E08, E10 were "안 잡힘/부분" in the 1st QA round; their expectations now name the converter stop that catches them
    ("E04", "메모 줄 누락", "영상은 있고 줄은 없음", "inbox / convert", "UNREFERENCED: 끝 요약 '메모 줄 없는 파일' 목록 + 종료 코드 1 (--allow-unreferenced로만 0)"),
    ("E05", "zz-misc인데 tz 없음", "`region=zz-misc area=testplats` tz 생략", "inbox", "E_INBOX_MEMO"),
    ("E06", "GPX 없음", "날 폴더에 .gpx 없음", "convert", "R_NO_GPX"),
    ("E07", "GPS 긴 끊김", "촬영 앞뒤 6분 GPX 점 삭제", "convert", "R_GPS_NO_FIX"),
    ("E08", "GPX 시계 1시간 밀림", "GPX 시각 +3600 s, 같은 날 1시간 간격 두 장소", "convert", "R_AREA_FAR / R_GPX_CLOCK_SUSPECT (--allow-area-far / --allow-gpx-clock-suspect 없이는 멈춤)"),
    ("E09", "위경도 뒤바뀜", "GPX lat↔lon", "convert", "R_GPS_NO_FIX 또는 validate 지역 거리 오류"),
    ("E10", "회전 부호 반대", "픽셀은 +90°로 저장, 메타데이터는 −90°", "convert", "R_ROTATION_CONTENT (하늘이 아래: --allow-upside-down 없이는 멈춤) + 블러 확인의 '똑바로 서 있음' 항목"),
    ("E11", "깨진 영상", "mov 뒤 60 % 잘라냄", "convert", "E_VIDEO_PROBE / E_VIDEO_DECODE"),
    ("E12", "조기 종료(41초)", "len=60인데 41초", "convert", "경고(목표 길이 미달) — 없으면 하네스 60초 분할 생략"),
    ("E13", "같은 파일 중복", "같은 mov를 다른 이름·다른 메모 줄로", "convert", "ALREADY(같은 sha256) 또는 중복 오류"),
    ("E14", "도중에 잘린 NeRFCapture zip", "zip 뒤 40 % 잘라냄", "convert", "E_ZIP"),
    ("E15", "S23 같은 날 seq 충돌", "두 스파이크 zip 모두 `20261206_s23_001`", "convert", "오류 아님: seq 재부여 _001/_002"),
    ("E16", "블러 안 된 세션 export에 끼워 넣기", "변환된 세션을 복사해 rgb를 원본(표지 얼굴)으로 바꿔 sessions/에 넣음", "export/push_guard", "거부(블러 안 됨/블러 미확인)"),
    ("E17", "금지 확장자", "export 세션에 IMG.mov 추가", "push_guard", "PUSH BLOCKED (extension)"),
    ("E18", "위조 매니페스트", ".heic 추가 + export_manifest에 sha 기입", "push_guard", "PUSH BLOCKED (extension)"),
    ("E19", "블러 확인 뒤 7일 넘긴 원본", "purge-raw 상태를 확인+8일 시각으로", "purge_raw", "WARNING OVERDUE, --strict 종료 3"),
    ("E20", "SfM에 보류 프레임 포함", "derived/sfm_glomap_*에 모든 프레임 등록", "harness", "LEAK_SFM_INCLUDES_HELDOUT"),
    ("E21", "질감 없는 장면 SfM 실패", "S5 공터 질감 진폭 0.02", "sfm/harness", "참조 SfM 실패·자세 기준 없음 표시"),
    ("E22", "정면만 보이는 장면 스케일 미정", "S3 정면 3.5 m 앞, 지면 질감 0(지면 점 없음)", "harness", "geometry.judgeable=relative_only"),
    ("E23", "기기 토큰 오기", "폴더 `<날짜>_iphone13`", "inbox", "W_INBOX_DEVICE"),
    ("E24", "메모의 파일 없음", "file=IMG_9999.MOV", "inbox", "E_INBOX_FILE"),
    ("E25", "메모 start= 크게 틀림", "start를 3시간 다르게", "convert", "R_MEMO_START"),
    ("E26", "NeRFCapture 메모 tz 틀림", "`tz=Asia/Seoul`", "convert", "R_TZ_REGION"),
    ("E27", "룬드 촬영(기본 정답 원 밖)", "area=lund, 말뫼 중심에서 16 km", "gt coverage/harness", "check-coverage outside(5) → 룬드 영역 clip 후 그 영역 사용"),
]

ERR_DAY = "20261208"


def build(P: dict, dur_s: float = 16.0):
    """Extra captures with inbox-level errors. Returns (shots, day_gpx, day_device, no_memo_line, extra_lines, post)."""
    import numpy as np

    from tools.sim import world

    fo = world.build_place("e22-facade", "S3", 55.6095, 13.0040, 77)  # E22: facade only, featureless ground, close
    for r in fo.rects:
        if r.cls == 2:
            r.amp = 0.0
    fo.path = np.array([[-6.0, 2.5, world.CAM_H], [6.0, 2.5, world.CAM_H]])
    fo.subject = np.array([0.0, 6.0, 4.0])
    P["e22-facade"] = fo
    b = Builder(P, dur_s)
    b.counter = 800
    t = _utc(ERR_DAY, 9, 0)

    def nxt():
        nonlocal t
        t += timedelta(minutes=3)
        return t

    ctrl = b.add("err", "p1-alley-a", "M1", nxt(), tags=["CTRL"])
    s = b.add("err", "p1-alley-a", "M2", nxt(), tags=["E01"])
    s.memo.pop("scene")
    s.memo["scnee"] = "S1"
    b.add("err", "p1-plaza-a", "M1", nxt(), tags=["E02"], memo={"area": "se-malmo-lund"})
    b.add("err", "p1-plaza-a", "M2", nxt(), tags=["E03"], memo={"tz": "Europe/Stokholm"})
    e04 = b.add("err", "p1-plaza-a", "M3", nxt(), tags=["E04"])
    b.add("err", "p1-facade-a", "M1", nxt(), tags=["E05"], memo={"region": "zz-misc", "area": "testplats"})
    s = b.add("err", "p1-facade-a", "M2", nxt(), tags=["E25"])
    s.memo["start"] = (s.start_utc + timedelta(hours=4)).strftime("%H:%M")
    b.add("err", "p1-facade-a", "M3", nxt(), tags=["E10"], defects=Defects(content_k=1))  # metadata -90 (k=3), pixels for +90 (k=1)
    b.add("err", "p1-street-a", "M1", nxt(), tags=["E11"])
    b.add("err", "p1-street-a", "M2", nxt(), tags=["E12"], memo={"len": 60}, dur=41.0)
    b.add("err", "p1-alley-a", "M1", nxt(), kind="nerfcapture", tags=["E14"])
    b.add("err", "p1-alley-a", "M1", nxt(), kind="nerfcapture", tags=["E26"], memo={"tz": "Asia/Seoul"})
    b.add("err", "e22-facade", "M1", nxt(), tags=["E22"], memo={"area": "e22-fasad"})
    b.add("err", "e22-facade", "M3", nxt(), tags=["E22"], memo={"area": "e22-fasad"})
    dup = "IMG_0899.MOV"
    extra = {f"{ERR_DAY}_iph13mini": [
        "file=IMG_9999.MOV scene=S1 method=M1 len=15 env=outdoor region=se-malmo who=p-sim7k2m9q note=SIMULATED T-011 E24",
        f"file={dup} scene=S1 method=M3 len=15 env=outdoor region=se-malmo area=gamla-staden stab=off app=blackmagic who=p-sim7k2m9q note=SIMULATED T-011 E13 duplicate of {ctrl.file}",
    ]}
    # whole-day GPS problems: one day folder each
    day_gpx = {}
    b.add("err", "p1-alley-b", "M1", _utc("20261209", 10, 0), tags=["E06"])
    day_gpx["20261209_iph13mini"] = None
    s7 = b.add("err", "p1-alley-b", "M2", _utc("20261210", 10, 0), tags=["E07"])
    t7 = s7.start_utc.timestamp()
    day_gpx["20261210_iph13mini"] = GpxOpts(dropout=(t7 - 360, t7 + 400))
    b.add("err", "p1-alley-a", "M1", _utc("20261211", 10, 0), tags=["E08a"])
    b.add("err", "p1-street-b", "M1", _utc("20261211", 11, 0), tags=["E08b"])
    day_gpx["20261211_iph13mini"] = GpxOpts(clock_offset_s=3600.0)
    b.add("err", "p1-plaza-b", "M1", _utc("20261212", 10, 0), tags=["E09"])
    day_gpx["20261212_iph13mini"] = GpxOpts(swap_latlon=True)
    b.add("err", "p1-plaza-b", "M2", _utc("20261213", 10, 0), tags=["E23"])
    day_device = {"20261213_iph13mini": "iphone13"}
    post = {"corrupt": [s.file for s in b.shots if "E11" in s.tags], "truncate_zip": [s.file for s in b.shots if "E14" in s.tags],
            "duplicate": (ctrl.file, dup)}
    return b.shots, day_gpx, day_device, {e04.file}, extra, post


def apply_post(inbox: Path, post: dict) -> None:
    """File-level damage after writing (E11 corrupt video, E14 truncated zip, E13 duplicate copy)."""
    for d in inbox.iterdir():
        for name in post["corrupt"]:
            p = d / name
            if p.is_file():
                b = p.read_bytes()
                p.write_bytes(b[: int(len(b) * 0.4)])
        for name in post["truncate_zip"]:
            p = d / name
            if p.is_file():
                b = p.read_bytes()
                p.write_bytes(b[: int(len(b) * 0.6)])
        src, dup = post["duplicate"]
        if (d / src).is_file() and d.name.startswith(ERR_DAY):
            shutil.copy2(d / src, d / dup)


def spike_day(root: Path, work: Path) -> list[str]:
    """E15: two S23 spike exports of the same day that both carry seq 001 (contract example session, varied notes)."""
    from tools.sim import capture

    ex = Path(__file__).resolve().parents[2] / "contracts" / "examples" / "valid" / "sessions" / "se-malmo" / "20261206_s23_001"
    d = root / "sessions" / "_inbox" / "20261206_s23"
    d.mkdir(parents=True, exist_ok=True)
    lines = []
    for k, name in enumerate(("patchwork_se-malmo_20261206_s23_001.zip", "patchwork_se-malmo_20261206_s23_001(1).zip")):
        capture.write_spike(d / name, ex, work, "20261206_s23_001", f"SIMULATED T-011 E15 spike export {k + 1}", face_in_frame=2 + k)
        lines.append(f"file={name} scene=S2 method=M2 env=outdoor region=se-malmo who=p-8h2c5v1n app=webxr-spike note=SIMULATED T-011 E15")
    (d / "memo.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines
