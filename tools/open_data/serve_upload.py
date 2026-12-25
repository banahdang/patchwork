"""Check the public folder of a live server run and upload it to runs/<tag>/ of the PRIVATE results repo (L-007).

    python -m tools.open_data.serve_upload --folder <run>/public --tag serve-20261222T120000 --repo OWNER/NAME | --dry
    python -m tools.open_data.serve_upload --check-repo OWNER/NAME          # exists and is private? (before anything is paid for)

User decision 2026-12-22: numbers and point maps may be stored, photos may not. So this is an allow list, and one file that does
not fit stops the WHOLE upload (exit 3). Per file:

* the name is on the list and the size is below that name's limit
* text (json, html, log, txt, csv): UTF-8 without control characters, no picture signature anywhere (raw, base64, hex, escaped), no
  data: URI, no long base64 text (also not wrapped into lines); session JSON parses and has short strings only
* the timeline page: its one data block has the known keys, and its base64 fields are exactly as long as their point count says
* the point map: exactly the four arrays, their types and shapes, distinct finite points, no byte in the archive that is not theirs

What this cannot see: a picture written as NUMBERS or as a plausible point cloud (e.g. a flat grid of points in its colours).
Writes MANIFEST.txt, the list of what is there. The repo must exist; it is never created here.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import struct
import sys
import zipfile
import zlib
from pathlib import Path

import numpy as np

KIB, MIB = 2 ** 10, 2 ** 20
SESSION = r"(?:session_\d\d+|selfcheck)/"
ALLOWED = {  # name -> (what it is, largest size)
    r"MANIFEST\.txt": ("이 목록", 256 * KIB),
    r"serve\.log": ("서버가 찍은 줄 (접속 열쇠는 지움)", 3 * MIB),
    r"serve_status\.json": ("실행 요약: 세션별 지연, 자기 점검 결과", 1 * MIB),
    SESSION + r"latency\.json": ("지연 분해, 창별 기록, 폰 기종과 브라우저 이름", 8 * MIB),
    SESSION + r"accuracy\.json": ("라이브와 배치의 불일치 수치 (기준값과 비교한 정확도가 아님)", 64 * KIB),
    SESSION + r"run\.json": ("설정과 결과 지문(digest)", 64 * KIB),
    SESSION + r"clock\.json": ("시계 맞춤용 핑 시각", 1 * MIB),
    SESSION + r"map_points\.npz": ("점 지도 (위치, 색, 신뢰도)", 12 * MIB),
    SESSION + r"timeline\.html": ("지도가 자라는 과정 (점과 시간만, 사진 없음)", 1_300_000),
    r"job/(?:status\.json|cost\.json|timings\.csv|plan\.txt|commit\.txt)": ("작업 단계와 비용", 256 * KIB),
    r"job/[A-Za-z0-9_]+\.log": ("준비 단계의 기록 (끝부분)", 3 * MIB),
}
MAX_POINTS = 400_000  # the largest map of live.controls (max_points at degree 1)
MAX_PAGE_POINTS = 90_000  # live.timeline_page: 60,000 over all snapshots, at least 200 each
MAP_ARRAYS = {"points": ("<f4", 3), "colors": ("|u1", 3), "conf": ("<f4", 0), "n_views": (("<i4", "<i8", "<u4"), 0)}  # name -> (dtype, columns)
MAX_STRING = 600  # characters of one JSON string (live.net.serve cuts at 400)
MAX_WORD = 200  # of these, base64 characters without a break
MAX_RUN = 2000  # base64 characters without a break in any text

B64 = rb"[A-Za-z0-9+/_-]"
HEAD = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM", b"II*\0", b"MM\0*")
RAW = re.compile(rb"\xff\xd8\xff|\x89PNG\r?\n|GIF8[79]a|RIFF.{4}WEBP|ftyp(?:hei[cfxms]|hev[cx]|mif1|msf1|avi[fs])", re.S)
CODED = re.compile(rb"[/_]9j[/_]" + B64 + rb"{40}|iVBORw0KGgo|R0lGOD[dl]h" + B64 + rb"{20}|UklGR" + B64 + rb"{40}|AAAA" + B64 + rb"[GWm2]Z0eXB"  # base64
                   rb"|(?i:ffd8ff[c-f][0-9a-f][0-9a-f]{60}|89504e470d0a1a0a)|(?i:\\+xff\\+xd8\\+xff|\\+u00ff\\+u00d8\\+u00ff)")  # hex, escapes
DATA_URI = re.compile(rb"(?i:data\s*:\s*(?:image|video)\s*/)(?!jpeg;base64,'\+v)"  # the page's own script builds one from D.views, which must be empty
                      rb"|(?i:data\s*:[^,'\"<>]{0,200};\s*base64\s*,)\s*" + B64 + rb"{32}")
WORD = re.compile(B64 + rb"{40,}")
BREAK = re.compile(rb"={0,2}(?:\\[nr]|[\s\"',;\\]){1,12}")  # between the lines of a wrapped base64 text
DATA_BLOCK = re.compile(rb'<script type="application/json" id="data">(.*?)</script>', re.S)
PAGE_KEYS = {"lo", "ext", "snaps", "cams", "fwd", "updates", "conf_min", "sensitivity"}
SNAP_KEYS = {"update", "t", "n_map", "n_shown", "pos", "rgb", "conf", "n_cams"}
CONTROL = re.compile("[\x00-\x07\x0e-\x1a\x1c-\x1f\x7f-\x9f]")


class Bad(ValueError):
    pass


def entry(rel: str):
    return next((v for pat, v in ALLOWED.items() if re.fullmatch(pat, rel)), None)


def describe(rel: str):
    return (entry(rel) or (None,))[0]


def picture_in(data: bytes) -> bool:
    """A picture inside arbitrary bytes. Three bytes FF D8 FF alone occur by chance in numbers and colours, so a JPEG must also go on
    like one: segments that follow each other."""
    for m in RAW.finditer(data):
        if not m.group().startswith(b"\xff\xd8"):
            return True
        i, n = m.start() + 2, 0
        while n < 4 and i + 4 <= len(data) and data[i] == 0xFF and data[i + 1] >= 0xC0:
            i, n = i + 2 + int.from_bytes(data[i + 2: i + 4], "big"), n + 1
        if n == 4:
            return True
    return False


def check_text(data: bytes) -> None:
    if RAW.search(data):
        raise Bad("a picture inside")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Bad("not a text file") from None
    if CONTROL.search(text):
        raise Bad("control characters in a text file")
    # the common ways to write the same characters differently
    data = data.replace(b"\\/", b"/")
    data = re.sub(rb"(?:\\u00|%|&#x)([2-7][0-9a-fA-F]);?", lambda m: bytes([int(m.group(1), 16)]), data)
    if DATA_URI.search(data) or CODED.search(data):
        raise Bad("a picture inside")
    n, used, end = 0, set(), None  # of the words that follow each other, separated by line ends or quotes only
    for m in WORD.finditer(data):
        if end is None or m.start() - end > 26 or not BREAK.fullmatch(data, end, m.start()):
            n, used = 0, set()
        n, used, end = n + len(m.group()), used | set(m.group()), m.end()
        if n >= MAX_RUN and len(used) >= 12:  # not lines of dashes
            raise Bad(f"{MAX_RUN} or more base64 characters")


def check_json(data: bytes) -> None:
    try:
        o = json.loads(data)
    except (ValueError, RecursionError):
        raise Bad("not JSON") from None
    todo = [o]
    while todo:
        o = todo.pop()
        if isinstance(o, dict):
            todo += [*o.keys(), *o.values()]
        elif isinstance(o, list):
            todo += o
        elif isinstance(o, str):
            if len(o) > MAX_STRING:
                raise Bad(f"a string of {len(o)} characters")
            if re.search(r"[A-Za-z0-9+/_=-]{%d}" % (MAX_WORD + 1), o):
                raise Bad(f"a string with more than {MAX_WORD} base64 characters in a row")


def check_page(data: bytes) -> None:
    """The timeline page: point fields against their count, then everything else as text."""
    blocks = DATA_BLOCK.findall(data)
    if len(blocks) != 1:
        raise Bad("not a timeline page")
    try:
        d = json.loads(blocks[0])
        if not isinstance(d, dict) or set(d) != PAGE_KEYS or not isinstance(d["snaps"], list):
            raise Bad("unexpected data in the page")
        total = 0
        for s in d["snaps"]:
            if not isinstance(s, dict) or set(s) != SNAP_KEYS or type(s["n_shown"]) is not int or s["n_shown"] < 0:
                raise Bad("unexpected data in the page")
            total += s["n_shown"]
            for k, size in (("pos", 6), ("rgb", 3), ("conf", 1)):
                b = base64.b64decode(s.pop(k), validate=True)
                if len(b) != size * s["n_shown"]:
                    raise Bad("a point field of the page has another length than its points")
                if picture_in(b):
                    raise Bad("a picture inside")
    except Bad:
        raise
    except (ValueError, TypeError, RecursionError):
        raise Bad("unreadable data in the page") from None
    if total > MAX_PAGE_POINTS:
        raise Bad(f"more than {MAX_PAGE_POINTS:,} points in the page")
    rest = json.dumps(d).encode()
    check_json(rest)
    check_text(DATA_BLOCK.sub(lambda m: rest, data))


def _members(data: bytes) -> dict:
    """name -> bytes of every array file. Every byte of the archive must belong to one of them."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos, at = sorted(z.infolist(), key=lambda i: i.header_offset), 0
        names = [i.filename for i in infos]
        if sorted(names) != sorted(f"{k}.npy" for k in MAP_ARRAYS):
            raise Bad(f"unexpected arrays {sorted(str(n)[:30] for n in names)[:6]}")
        cd = 0
        for i in infos:
            if i.header_offset != at or i.comment or i.extra or i.flag_bits & ~0x800 or i.file_size > MAX_POINTS * 12 + 1024:
                raise Bad("something besides the arrays in the archive")
            n_name, n_extra = struct.unpack_from("<HH", data, at + 26)
            extra = data[at + 30 + n_name: at + 30 + n_name + n_extra]
            if data[at: at + 4] != b"PK\3\4" or data[at + 30: at + 30 + n_name] != i.filename.encode() or (
                    extra and extra != struct.pack("<HHQQ", 1, 16, i.file_size, i.compress_size)):  # numpy writes the zip64 sizes
                raise Bad("something besides the arrays in the archive")
            at += 30 + n_name + n_extra
            raw = data[at: at + i.compress_size]
            at += i.compress_size
            if i.compress_type == zipfile.ZIP_DEFLATED:
                x = zlib.decompressobj(-15)
                body = x.decompress(raw, i.file_size + 1)
                if not x.eof or x.unused_data or x.unconsumed_tail:
                    raise Bad("something besides the arrays in the archive")
            elif i.compress_type == zipfile.ZIP_STORED:
                body = raw
            else:
                raise Bad("unexpected compression")
            if len(body) != i.file_size or zlib.crc32(body) != i.CRC:
                raise Bad("damaged archive")
            out[i.filename[:-4]] = body
            cd += 46 + n_name
        if z.comment or z.start_dir != at or len(data) != at + cd + 22:
            raise Bad("something besides the arrays in the archive")
    return out


def check_map(data: bytes) -> None:
    n, arrays = None, {}
    for k, body in _members(data).items():
        kinds, cols = MAP_ARRAYS[k]
        f = io.BytesIO(body)
        if np.lib.format.read_magic(f) != (1, 0):
            raise Bad(f"{k}: unexpected array format")
        shape, fortran, dt = np.lib.format.read_array_header_1_0(f)
        if dt.str not in ((kinds,) if isinstance(kinds, str) else kinds) or len(shape) != (2 if cols else 1) or (cols and shape[1] != cols) or (fortran and shape[0] > 1):
            raise Bad(f"{k}: not a point list")
        if shape[0] > MAX_POINTS:
            raise Bad(f"more than {MAX_POINTS:,} points")
        if (n := shape[0] if n is None else n) != shape[0]:
            raise Bad("arrays of different length")
        head = f.tell()
        text = f"{{'descr': {dt.str!r}, 'fortran_order': {fortran}, 'shape': {shape}, }}"
        if len(body) - head != dt.itemsize * n * (cols or 1) or head > 256 or body[10: head].decode("latin-1").split() != text.split():
            raise Bad(f"{k}: bytes that are not the array")
        if picture_in(body[head:]):
            raise Bad("a picture inside")
        arrays[k] = np.frombuffer(body, dt, offset=head).reshape(shape)
    p, c = arrays["points"], arrays["conf"]
    if n and not (np.isfinite(p).all() and np.isfinite(c).all() and c.min() >= 0 and c.max() <= 1.001 and arrays["n_views"].min() >= 0 and arrays["n_views"].max() <= 100_000):
        raise Bad("values that no point map has")
    if n > 1 and len(np.unique(np.ascontiguousarray(p + 0.0).view("V12"))) < 0.99 * n:  # one point per voxel; a picture's pixels with empty positions
        raise Bad("many points at one place: not a point map")


def add_logs(src: Path, dst: Path, limit: int = 2 * MIB) -> None:
    """The step logs for the upload: the end of each, readable characters only (compilers and progress bars print others)."""
    dst.mkdir(parents=True, exist_ok=True)
    for p in sorted(Path(src).glob("*.log")):
        if p.is_file() and not p.is_symlink():
            data = p.read_bytes()[-limit:].decode("utf-8", "ignore")
            (dst / p.name).write_text(CONTROL.sub("", data), encoding="utf-8")


def problem(p: Path, rel: str):
    """Why this file must not leave the machine, or None."""
    if p.is_symlink():
        return "link"
    known = entry(rel)
    if known is None:
        return "not on the allow list"
    if p.stat().st_size > known[1]:
        return f"larger than {known[1] / MIB:.2f} MiB"
    data = p.read_bytes()
    if data.startswith(HEAD) or data[8:12] in (b"WEBP", b"avif", b"heic") or data[4:8] == b"ftyp":
        return "is a picture or a video"
    try:
        if p.suffix == ".npz":
            check_map(data)
        elif p.suffix == ".html":
            check_page(data)
        else:
            check_text(data)
            if p.suffix == ".json" and not rel.startswith("job/"):  # job/*.json is written by the shell
                check_json(data)
    except Bad as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - what cannot be read is not uploaded
        return f"unreadable ({type(exc).__name__})"
    return None


def check(folder: Path) -> list:
    """Problems of the folder ([] = may be uploaded)."""
    bad = []
    for p in sorted(Path(folder).rglob("*")):
        if p.is_dir() and not p.is_symlink():
            continue
        rel = p.relative_to(folder).as_posix()
        why = problem(p, rel)
        if why:
            bad.append(f"{rel}: {why}")
    return bad


def write_manifest(folder: Path, tag: str) -> int:
    files = [p for p in sorted(Path(folder).rglob("*")) if p.is_file() and p.name != "MANIFEST.txt"]
    rows = [f"{p.stat().st_size:>10,}  {p.relative_to(folder).as_posix():<34} {describe(p.relative_to(folder).as_posix()) or '?'}" for p in files]
    (Path(folder) / "MANIFEST.txt").write_text(
        f"runs/{tag}/ 에 올린 것 (받은 사진은 작업의 임시 디스크에만 있었고 세션마다 지움. 올리기 전에 사진이 섞였는지 검사함)\n"
        "시험 전용 저장소다. 시험이 끝나면 저장소째 삭제한다 (폴더만 지우면 이전 커밋에 남는다)\n\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return len(files) + 1


def one_line(exc) -> str:
    return f"{type(exc).__name__}: {str(exc)[:250]}".replace("\n", " ")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.open_data.serve_upload")
    ap.add_argument("--folder", type=Path)
    ap.add_argument("--tag")
    ap.add_argument("--repo")
    ap.add_argument("--dry", action="store_true", help="check and write the manifest only")
    ap.add_argument("--logs", type=Path, help="first copy the ends of this folder's *.log to <folder>/job")
    ap.add_argument("--check-repo", metavar="OWNER/NAME", help="only: does this private dataset repo exist (exit 1 = no)")
    a = ap.parse_args(argv)
    if a.check_repo:
        from tools.open_data import hf_upload

        try:
            hf_upload.require_private(a.check_repo)
        except SystemExit as exc:
            print(f"OUT_REPO=fail({exc})")
            return 1
        except Exception as exc:  # noqa: BLE001 - a network hiccup now says nothing about the upload later
            print(f"OUT_REPO=not checked ({one_line(exc)})")
            return 0
        print(f"OUT_REPO=ok ({a.check_repo}, private)")
        return 0
    if a.folder is None or a.tag is None:
        ap.error("--folder and --tag are needed")
    if not re.fullmatch(r"serve-[A-Za-z0-9_.-]+", a.tag) or ".." in a.tag:
        print(f"refused: tag {a.tag!r} must start with serve- (one folder per run)")
        return 2
    if a.logs:
        add_logs(a.logs, a.folder / "job")
    bad = check(a.folder)
    if bad:
        print("refused, nothing uploaded: " + "; ".join(bad[:10]))
        return 3
    n = write_manifest(a.folder, a.tag)
    if a.dry or not a.repo:
        print(f"checked {n} files, no photos found; not uploaded (dry)")
        return 0
    from tools.open_data import hf_upload

    try:
        hf_upload.upload(a.folder, a.repo, a.tag, create=False)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one line for the job log
        print(one_line(exc))
        return 1
    print(f"{n} files -> {a.repo}/runs/{a.tag}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
