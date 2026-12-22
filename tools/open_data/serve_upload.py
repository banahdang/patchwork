"""Check the public folder of a live server run and upload it to runs/<tag>/ of the PRIVATE results repo (L-007).

    python -m tools.open_data.serve_upload --folder <run>/public --tag serve-20261222T120000 --repo OWNER/NAME | --dry

User decision 2026-12-22: numbers and point maps may be stored, photos may not. So this is an allow list: a file with any
other name, a picture under any name, a page with a picture in it or a point map with extra arrays stops the WHOLE upload
(exit 3). Writes MANIFEST.txt, the list of what is there and what to delete after the test.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import numpy as np

MAX_MB = 60.0
SESSION = r"(?:session_\d\d+|selfcheck)/"
ALLOWED = {
    r"MANIFEST\.txt": "이 목록",
    r"serve\.log": "서버가 찍은 줄 (접속 열쇠는 지움)",
    r"serve_status\.json": "실행 요약: 세션별 지연, 자기 점검 결과",
    SESSION + r"latency\.json": "지연 분해, 창별 기록, 폰 기종과 브라우저 이름",
    SESSION + r"run\.json": "설정과 결과 지문(digest)",
    SESSION + r"clock\.json": "시계 맞춤용 핑 시각",
    SESSION + r"map_points\.npz": "점 지도 (위치, 색, 신뢰도)",
    SESSION + r"timeline\.html": "지도가 자라는 과정 (점과 시간만, 사진 없음)",
    r"job/(?:status\.json|cost\.json|timings\.csv|plan\.txt|commit\.txt)": "작업 단계와 비용",
    r"job/[A-Za-z0-9_]+\.log": "준비 단계의 기록",
}
MAP_ARRAYS = {"points": ("f", 2), "colors": ("u", 2), "conf": ("f", 1), "n_views": ("iu", 1)}  # name -> (dtype kinds, dimensions)
MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM", b"II*\0", b"MM\0*")
EMBEDDED = re.compile(rb"data:(?:image|video)/[\w.+-]+;base64,[A-Za-z0-9+/]{32}|\"(?:photo|points|refined)\"\s*:\s*\"[A-Za-z0-9+/]{32}")


def describe(rel: str):
    return next((what for pat, what in ALLOWED.items() if re.fullmatch(pat, rel)), None)


def check(folder: Path) -> list:
    """Problems of the folder ([] = may be uploaded)."""
    bad = []
    for p in sorted(Path(folder).rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if p.is_symlink():
            bad.append(f"{rel}: link")
            continue
        if p.is_dir():
            continue
        if describe(rel) is None:
            bad.append(f"{rel}: not on the allow list")
            continue
        if p.stat().st_size > MAX_MB * 2 ** 20:
            bad.append(f"{rel}: larger than {MAX_MB:.0f} MiB")
            continue
        data = p.read_bytes()
        if data.startswith(MAGIC) or data[8:12] in (b"WEBP", b"avif", b"heic") or data[4:8] == b"ftyp":
            bad.append(f"{rel}: is a picture or a video")
        elif p.suffix == ".npz":
            try:
                with np.load(p, allow_pickle=False) as z:
                    if not set(z.files) <= set(MAP_ARRAYS):
                        bad.append(f"{rel}: unexpected arrays {sorted(set(z.files) - set(MAP_ARRAYS))}")
                    elif any(z[k].dtype.kind not in MAP_ARRAYS[k][0] or z[k].ndim != MAP_ARRAYS[k][1] or (z[k].ndim == 2 and z[k].shape[1] != 3) for k in z.files):
                        bad.append(f"{rel}: arrays are not a point list")
            except Exception as exc:  # noqa: BLE001
                bad.append(f"{rel}: unreadable ({type(exc).__name__})")
        elif EMBEDDED.search(data):
            bad.append(f"{rel}: a picture inside")
    return bad


def write_manifest(folder: Path, tag: str) -> int:
    files = [p for p in sorted(Path(folder).rglob("*")) if p.is_file() and p.name != "MANIFEST.txt"]
    rows = [f"{p.stat().st_size:>10,}  {p.relative_to(folder).as_posix():<34} {describe(p.relative_to(folder).as_posix()) or '?'}" for p in files]
    (Path(folder) / "MANIFEST.txt").write_text(
        f"runs/{tag}/ 에 올린 것 (사진 원본은 없음. 받은 사진은 작업의 임시 디스크에만 있었고 세션마다 지움)\n"
        f"시험이 끝나면 이 폴더를 통째로 지운다: runs/{tag}/\n\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return len(files) + 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.open_data.serve_upload")
    ap.add_argument("--folder", required=True, type=Path)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--repo")
    ap.add_argument("--dry", action="store_true", help="check and write the manifest only")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"serve-[A-Za-z0-9_.-]+", a.tag) or ".." in a.tag:
        print(f"refused: tag {a.tag!r} must start with serve- (one folder per run, easy to delete)")
        return 2
    bad = check(a.folder)
    if bad:
        print("refused, nothing uploaded: " + "; ".join(bad[:10]))
        return 3
    n = write_manifest(a.folder, a.tag)
    if a.dry or not a.repo:
        print(f"checked {n} files, no photos; not uploaded (dry)")
        return 0
    from tools.open_data.hf_upload import upload

    try:
        upload(a.folder, a.repo, a.tag)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one line for the job log
        print(f"{type(exc).__name__}: {str(exc)[:250]}".replace("\n", " "))
        return 1
    print(f"{n} files -> {a.repo}/runs/{a.tag}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
