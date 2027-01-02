"""F-005: the gallery (places, scans, where and when out of the files, backup ZIP), and the page at a fixed address of its own. Headless Chrome, CPU stand-in
server: not Safari, not a phone, no real GPS.

    python3 -m pytest -q live/app/tests/test_f005.py          PW_SHOTS=<folder> also writes the screenshots
"""

import io
import json
import random
import struct
import subprocess
import threading
import time
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from live.app import build_static
from live.app.build_single import build
from live.app.tests.test_app import CAMERA, CHROME, DESK, PHONE, dev, finished, opened, shot, sync_playwright, wide
from live.app.tests.test_real import APP, FULL, KEY, Engine, page_at, tidy, until, world  # noqa: F401 - world is a fixture
from live.controls import from_preset
from live.net import serve

pytestmark = pytest.mark.skipif(sync_playwright is None or CHROME is None, reason="needs playwright and Chrome")
SMALL = {"width": 375, "height": 812}


@pytest.fixture(scope="module")
def page_file(tmp_path_factory):
    f = tmp_path_factory.mktemp("f005") / "LIVE.html"
    f.write_text(build(), encoding="utf-8")
    return f


@pytest.fixture
def host(tmp_path):
    """A plain static host: a folder, and the headers of its ``_headers`` file."""
    made = []

    def start(folder, headers=()):
        class H(SimpleHTTPRequestHandler):
            def __init__(self, *a, **k):
                super().__init__(*a, directory=str(folder), **k)

            def end_headers(self):
                for k, v in headers:
                    self.send_header(k, v)
                super().end_headers()

            def log_message(self, *a):
                pass

        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        made.append(s)
        return f"http://127.0.0.1:{s.server_address[1]}"

    yield start
    for s in made:
        s.shutdown()


# ---------------------------------------------------------------- where and when
def box(name, body, big=False):
    n = name.encode("latin-1")
    return struct.pack(">I4sQ", 1, n, 16 + len(body)) + body if big else struct.pack(">I4s", 8 + len(body), n) + body


def mvhd(t):
    return box("mvhd", struct.pack(">IIIII", 0, t, t, 600, 600) + bytes(80))


def apple(tags, quicktime=True):
    keys = b"".join(struct.pack(">I4s", 8 + len(k), b"mdta") + k.encode() for k in tags)
    vals = b"".join(box(struct.pack(">I", i + 1).decode("latin-1"), box("data", struct.pack(">II", 1, 0) + v.encode())) for i, v in enumerate(tags.values()))
    return box("meta", (b"" if quicktime else bytes(4)) + box("hdlr", bytes(8) + b"mdta" + bytes(12)) + box("keys", struct.pack(">II", 0, len(tags)) + keys) + box("ilst", vals))


XYZ = box("\xa9xyz", struct.pack(">HH", 18, 0x15C7) + b"+55.6050+013.0038/")
PLACE = {"com.apple.quicktime.location.accuracy.horizontal": "4.733", "com.apple.quicktime.location.ISO6709": "+55.6051+013.0039+012.345/", "com.apple.quicktime.creationdate": "2026-12-30T14:03:11+0100"}


def read_files(p, kind, files):
    if p.locator("#probe").count() == 0:
        p.evaluate("(() => { const i = document.createElement('input'); i.type = 'file'; i.multiple = true; i.id = 'probe'; document.body.append(i); })()")
    p.set_input_files("#probe", [str(f) for f in files])
    return p.evaluate("async (k) => { const t = performance.now(), r = await LiveGeo.read(k, [...document.getElementById('probe').files]); return { ...(r || { none: true }), ms: performance.now() - t }; }", kind)


def test_coordinates_people_type(page_file):
    good = {"55.6050, 13.0038": (55.605, 13.0038), "55,6050 13,0038": (55.605, 13.0038), "13.0038E 55.605N": (55.605, 13.0038), "-33.86; 151.2": (-33.86, 151.2), "S33.86 W70.6": (-33.86, -70.6), "55°36’18.0\"N 13°00’13.68\"E": (55.605, 13.0038),
            "북위 37도 33분 58초 동경 126도 58분 40초": (37.566111, 126.977778), "−90, 180": (-90, 180)}
    bad = ["91, 10", "10, 181", "55.6050", "abc", "<img src=x onerror=alert(1)>", "55°61'0\"N 13°0'0\"E", "1, 2, 3", "N55 N13", "1e3, 5", "NaN, 3", "5" * 500, "55,60", "55,6050", "-33,86"]
    with opened(page_file.as_uri()) as p:
        for t, w in good.items():
            r = p.evaluate("(t) => LiveGeo.parse(t)", t)
            np.testing.assert_allclose([r["lat"], r["lon"]], w, atol=1e-5, err_msg=t)
        for t in bad:
            assert p.evaluate("(t) => LiveGeo.parse(t)", t).get("error"), t
        assert "두 가지로 읽힙니다" in p.evaluate("LiveGeo.parse('55,60')")["error"] and p.evaluate("LiveGeo.parse('55, 60')") == {"lat": 55, "lon": 60}
        assert p.evaluate("LiveGeo.metres({lat: 55.605, lon: 13.0038}, {lat: 55.606, lon: 13.0038})") == pytest.approx(111.2, abs=0.5)
        b = p.evaluate("LiveGeo.best([{lat: 1, lon: 1, h_acc: 3, t: 0}, {lat: 55.6, lon: 13, h_acc: 40, t: 1e6}, {lat: 55.6001, lon: 13, h_acc: 6, alt: 20, t: 1.01e6}, {lat: 55.7, lon: 13, h_acc: 6, t: 1.02e6}, {lat: 0, lon: 0, h_acc: 1, t: 1.02e6}], 1e6)")
        assert (b["lat"], b["h_acc"], b["n"], b["alt_ref"], b["src"]) == (55.6001, 6, 3, "ellipsoid", "capture") and 11000 < b["spread"] < 11200  # smallest error, the first of equals; older than the start, and 0/0: not used


def test_place_and_time_out_of_films(page_file, tmp_path):
    t1904 = 2082844800 + 1798632000  # 2026-12-30 12:00 UTC
    files = {"android": box("ftyp", b"isom" * 4) + box("mdat", bytes(5000)) + box("moov", mvhd(t1904) + box("trak", bytes(3000)) + box("udta", XYZ)),
             "iphone": box("ftyp", b"qt  " * 4) + box("wide", b"") + box("mdat", bytes(5000), big=True) + box("moov", mvhd(t1904) + box("trak", bytes(3000)) + apple(PLACE)),
             "mp4meta": box("moov", mvhd(0) + box("udta", apple(PLACE, quicktime=False))), "none": box("moov", mvhd(0)) + box("mdat", bytes(100)),
             "zero": box("moov", mvhd(0) + box("udta", box("\xa9xyz", struct.pack(">HH", 18, 0) + b"+00.0000+000.0000/")))}
    with opened(page_file.as_uri()) as p:
        got = {}
        for k, b in files.items():
            (tmp_path / f"{k}.mp4").write_bytes(b)
            got[k] = read_files(p, "video", [tmp_path / f"{k}.mp4"])
        a, i = got["android"], got["iphone"]
        assert (a["where"]["lat"], a["where"]["lon"], a["where"]["src"], a["shot"]) == (55.605, 13.0038, "file", {"t": 1798632000000, "src": "file_header"})
        assert (i["where"]["lat"], i["where"]["alt"], i["where"]["h_acc"], i["where"]["alt_ref"]) == (55.6051, 12.345, 4.733, "unknown") and i["shot"] == {"t": 1798635791000, "src": "file"}
        assert got["mp4meta"]["where"]["lon"] == 13.0039 and got["none"]["where"] is None and got["none"]["shot"] is None and got["zero"]["where"] is None
        # 3 GB of film before the headers (a file with a hole): only some KB are read
        big = tmp_path / "big.mov"
        with open(big, "wb") as f:
            f.write(box("ftyp", b"qt  " * 4) + struct.pack(">I4sQ", 1, b"mdat", 16 + 3 * 2**30))
            f.seek(3 * 2**30, 1)
            f.write(box("moov", mvhd(t1904) + apple(PLACE)))
        r = read_files(p, "video", [big])
        assert r["where"]["lat"] == 55.6051 and r["ms"] < 3000
        # broken on purpose: never an error, never a hang
        rnd = random.Random(5)
        worst = 0
        for n in range(120):
            b = bytearray(files[rnd.choice(["android", "iphone", "mp4meta"])])
            for _ in range(rnd.randint(1, 12)):
                b[rnd.randrange(len(b))] = rnd.choice([0, 1, 7, 255, rnd.randrange(256)])
            f = tmp_path / "broken.mp4"
            f.write_bytes(bytes(b[: rnd.randrange(len(b))] if n % 3 == 0 else b))
            r = read_files(p, "video", [f])
            worst = max(worst, r["ms"])
            assert not r.get("where") or abs(r["where"]["lat"]) <= 90
        assert worst < 3000
        (tmp_path / "many.mp4").write_bytes(box("free", b"") * 200000)
        assert read_files(p, "video", [tmp_path / "many.mp4"])["ms"] < 15500


def test_films_of_another_writer(page_file, tmp_path):
    """ffmpeg writes the tags itself: not only what this test believes the format to be."""
    src = ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=5:duration=1", "-pix_fmt", "yuv420p"]
    subprocess.run(src + ["-metadata", "location=+55.6050+013.0038/", "-metadata", "creation_time=2026-12-30T12:00:00Z", str(tmp_path / "a.mp4")], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(tmp_path / "a.mp4"), "-c", "copy", "-metadata", "location=+55.6050+013.0038/", str(tmp_path / "c.mov")], check=True)
    subprocess.run(src + ["-movflags", "use_metadata_tags", "-metadata", "com.apple.quicktime.location.ISO6709=+55.6051+013.0039+012.345/", "-metadata", "com.apple.quicktime.creationdate=2026-12-30T14:03:11+0100", str(tmp_path / "b.mov")], check=True)
    with opened(page_file.as_uri()) as p:
        a, b, c = (read_files(p, "video", [tmp_path / n]) for n in ("a.mp4", "b.mov", "c.mov"))  # loci, Apple's keys, (c)xyz
        assert (c["where"]["lat"], c["where"]["lon"]) == (55.605, 13.0038) and a["where"]["lat"] == pytest.approx(55.605, abs=2e-5) and a["where"]["lon"] == pytest.approx(13.0038, abs=2e-5) and a["shot"]["t"] == 1798632000000
        assert b["where"]["lat"] == 55.6051 and b["shot"] == {"t": 1798635791000, "src": "file"}


def photo(path, lat=None, lon=None, when=None, zone=None, err=None):
    im, e = Image.new("RGB", (64, 48), "gray"), Image.Exif()
    dms = lambda v: (float(int(v)), float(int(v * 60 % 60)), round(v * 3600 % 60, 4))  # noqa: E731
    if lat is not None:
        g = e.get_ifd(0x8825)
        g.update({1: "S" if lat < 0 else "N", 2: dms(abs(lat)), 3: "W" if lon < 0 else "E", 4: dms(abs(lon)), 5: b"\x00", 6: 21.5, **({31: err} if err else {})})
    if when:
        x = e.get_ifd(0x8769)
        x[0x9003] = when
        if zone:
            x[0x9011] = zone
    im.save(path, exif=e)


def test_place_and_time_out_of_photos(page_file, tmp_path):
    photo(tmp_path / "a.jpg", 55.605, 13.0038, "2026:12:30 13:00:00", "+01:00", 30.0)
    photo(tmp_path / "b.jpg", -33.8568, -70.25, "2026:12:30 12:30:00", "+01:00", 5.0)
    photo(tmp_path / "c.jpg")
    photo(tmp_path / "d.jpg", None, None, "2026:12:30 13:00:00")
    (tmp_path / "e.heic").write_bytes(box("ftyp", b"heic" * 4))
    with opened(page_file.as_uri()) as p:
        r = read_files(p, "photos", [tmp_path / n for n in ("a.jpg", "b.jpg", "c.jpg", "e.heic")])
        assert r["where"]["lat"] == pytest.approx(-33.8568, abs=1e-5) and r["where"]["lon"] == pytest.approx(-70.25, abs=1e-5) and r["where"]["alt_ref"] == "sea_level" and r["where"]["n"] == 2 and r["heic"] == 1
        assert r["shot"] == {"t": 1798630200000, "src": "file"}  # the earliest
        assert read_files(p, "photos", [tmp_path / "c.jpg"])["where"] is None and read_files(p, "photos", [tmp_path / "d.jpg"])["shot"]["src"] == "file_local"
        b = (tmp_path / "a.jpg").read_bytes()
        rnd = random.Random(7)
        for _ in range(80):
            x = bytearray(b)
            for _ in range(8):
                x[rnd.randrange(min(600, len(x)))] = rnd.randrange(256)
            (tmp_path / "x.jpg").write_bytes(bytes(x))
            r = read_files(p, "photos", [tmp_path / "x.jpg"])
            assert "none" not in r and r["ms"] < 2000
        # on the upload screen
        p.click(".choices [data-kind=photos]")
        p.set_input_files("#file", [str(tmp_path / "e.heic")])
        p.wait_for_selector("#picked .facts")
        assert "HEIC 사진에서는 읽지 못함" in p.inner_text("#picked")


# ---------------------------------------------------------------- the gallery in the draft
COUNT = "(async () => { const n = {}; for (const s of ['records', 'files', 'places', 'scans']) n[s] = await new Promise((ok) => { const r = indexedDB.open('patchwork-live-draft'); r.onsuccess = () => { const q = r.result.transaction(s).objectStore(s).count(); q.onsuccess = () => { ok(q.result); r.result.close(); }; }; }); return n; })()"
EVIL = '<img src=x onerror="window.hacked=1"> & "집"'


def sample(p):
    dev(p, "on")
    p.click("#sample")
    finished(p)
    p.wait_for_selector("#resput:not([disabled])")


def no_examples(p):
    p.evaluate("localStorage.setItem('live-example', '1')")


def put(p, name, where=None, **more):
    p.click("#resput")
    p.wait_for_selector("#f-go")
    p.fill("#f-name", name)
    if where:
        p.fill("#f-where", where)
    for k, v in more.items():
        p.fill(f"#f-{k}", v)
    p.click("#f-go")
    p.wait_for_selector("#galfiles [data-f=map]")


def grab(p, sel, to):
    with p.expect_download() as d:
        p.click(sel)
    d.value.save_as(to)
    return d.value.suggested_filename


def test_examples_to_click(page_file, tmp_path):
    for size, name in ((SMALL, "폰"), (DESK, "책상")):
        with opened(page_file.as_uri(), size) as p:
            p.click("nav [data-go=gallery]")
            p.wait_for_selector(".card")
            t = p.inner_text("#galcards")
            assert t.count("예시 장소") == 2 and "가짜 자료" in t and "위치 없음" in t and p.evaluate("document.querySelectorAll('.card img').length") == 2
            wide(p)
            shot(p, f"갤러리1_목록_{name}")
            p.click("#galsafe summary")
            assert "사파리를 쓴 날이 7일 쌓이면" in p.inner_text("#galsafe") and "시크릿" in p.inner_text("#galsafe")
            wide(p)
            p.evaluate("document.getElementById('galsafe').scrollIntoView()")
            shot(p, f"갤러리5_보관과백업_{name}")
            p.click("[data-place=ex-yard]")
            p.wait_for_selector("#galfiles [data-f=stl]")
            t = p.inner_text("#galplace")
            assert "55.605000, 13.003800" in t and "촬영 중 GPS" in t and "±8 m" in t and "시안이라 서버가 만든 파일이 없습니다" in t and "예시 건물입니다" in t
            wide(p)
            shot(p, f"갤러리3_상세_점_{name}")
            p.click("#galbar [data-v=print]")
            p.wait_for_function("document.querySelector('#galbar [data-v=print]').getAttribute('aria-pressed') === 'true'")
            shot(p, f"갤러리3_상세_메시_{name}")
            p.evaluate("document.getElementById('galfiles').scrollIntoView()")
            p.evaluate("scrollBy(0, -70)")
            shot(p, f"갤러리4_내려받기_{name}")
            p.click("[data-scan=ex-scan-2]")
            p.wait_for_selector("#galfiles [data-no=stl]")
            assert "겉면만 만들도록 돌렸습니다" in p.inner_text("#galfiles")
            p.click("#galback")
            p.click("[data-place=ex-none]")
            p.wait_for_selector("#galfiles [data-no=surface-obj]")
            assert "고르지 않고 돌렸습니다" in p.inner_text("#galfiles") and p.locator("#galmap").count() == 0
            p.click("nav [data-go=records]")
            p.wait_for_selector("text=저장된 기록이 없습니다")  # examples are not among the records


def test_a_place_from_the_result_to_the_end(page_file, tmp_path):
    with opened(page_file.as_uri(), SMALL) as p:
        no_examples(p)
        p.click("nav [data-go=gallery]")
        p.wait_for_selector("text=아직 담은 장소가 없습니다")
        wide(p)
        sample(p)
        p.click("#resput")
        p.wait_for_selector("#f-go")
        assert "촬영 시각 모름" in p.inner_text("#dlg")
        shot(p, "갤러리2_담기창_폰")
        # what is wrong is refused, the window stays
        p.fill("#f-where", "95, 13")
        p.click("#f-go")
        assert "−90에서 90" in p.inner_text("#f-bad") and p.evaluate("document.getElementById('dlg').open")
        p.fill("#f-where", "55.6050, 13.0038")
        p.fill("#f-alt", "abc")
        p.click("#f-go")
        assert "숫자" in p.inner_text("#f-bad")
        p.fill("#f-alt", "12,5")
        p.fill("#f-name", "  ")
        p.click("#f-go")
        assert "이름" in p.inner_text("#f-bad")
        p.click("#dlg >> text=닫기")
        put(p, EVIL, "55.6050, 13.0038", alt="12,5", tags="마당, #돌담 , 마당", memo=EVIL, address="시청 앞")
        assert p.inner_text("#galname") == EVIL and p.evaluate("window.hacked") is None and p.locator("#gallery img[src=x]").count() == 0
        n = p.evaluate(COUNT)
        assert n == {"records": 1, "files": 1, "places": 1, "scans": 1}  # nothing twice
        t = p.inner_text("#galinfo")
        assert "직접 입력" in t and "정확도 모름" in t and "시청 앞" in t and "모름" in t
        wide(p)
        # files: no place in any of them, unless asked for
        rid = p.evaluate("LiveStore.scans().then((s) => s[0].run)")
        for k in ("map", "print-obj", "stl", "surface-obj", "json"):
            grab(p, f"[data-f={k}]", tmp_path / k)
            b = (tmp_path / k).read_bytes()
            body = b + b"".join(zipfile.ZipFile(io.BytesIO(b)).read(x) for x in (zipfile.ZipFile(io.BytesIO(b)).namelist() if b[:2] == b"PK" else []))
            assert b"55.60" not in body and b"13.0038" not in body and "시청".encode() not in body, k
        alive = p.evaluate(f"LiveStore.get('{rid}').then((r) => {{ const c = new Live3D.Cloud(); for (const e of r.events) if (e.buf) c.apply(e.buf); return c.alive; }})")
        assert f"element vertex {alive}".encode() in (tmp_path / "map").read_bytes()[:400]
        assert [int(x) for x in p.evaluate("[...document.querySelectorAll('#galfiles [data-f=map] small')].map((e) => e.textContent.replace(/\\D/g, ''))")] == [alive]
        p.check("#galwith")
        name = grab(p, "[data-f=map]", tmp_path / "w1")
        z = zipfile.ZipFile(tmp_path / "w1")
        assert z.testzip() is None and "place.json" in z.namelist() and name.endswith("_장소정보.zip")
        o = json.loads(z.read("place.json"))
        assert o["schema"] == "patchwork-place/1" and o["name"] == EVIL and o["tags"] == ["마당", "돌담"] and "WGS84" in o["crs"]
        assert o["location"] == {"lat": 55.605, "lon": 13.0038, "alt_m": 12.5, "alt_reference": "unknown", "h_acc_m": None, "v_acc_m": None, "source": "manual", "taken_utc": None}
        s = o["scans"][0]
        assert s["made_up"] is True and s["geometry"]["scale"] == "unknown" and s["processed_utc"].endswith("Z") and s["captured_utc"] is None
        grab(p, "[data-f=print-obj]", tmp_path / "w2")
        assert sorted(zipfile.ZipFile(tmp_path / "w2").namelist()) == ["model_print.mtl", "model_print.obj", "model_print_texture.png", "place.json"]  # in the ZIP, not a ZIP in a ZIP
        # correct it later: the source follows what was done
        p.click("#galedit")
        assert p.input_value("#f-where") == "55.605000, 13.003800" and p.input_value("#f-alt") == "12.5"
        p.fill("#f-name", "마당")
        p.click("#f-save")
        p.wait_for_function("document.getElementById('galname').textContent === '마당'")
        # taken off the records: the gallery keeps it, and says so before
        p.click("nav [data-go=records]")
        p.wait_for_selector(".rec")
        assert "갤러리에서 보기" in p.inner_text(".rec")
        wide(p)
        p.click("[data-r=edit]")
        p.click("[data-act=del]")
        p.wait_for_selector("[data-act=y]")
        assert "갤러리의 “마당”에 남습니다" in p.inner_text("#dlg")
        p.click("[data-act=y]")
        p.wait_for_selector("text=저장된 기록이 없습니다")
        assert p.evaluate(COUNT) == {"records": 1, "files": 1, "places": 1, "scans": 1}
        p.reload()
        p.click("nav [data-go=gallery]")
        p.click(".card")
        p.wait_for_selector("#galfiles [data-f=stl]")
        p.click("#galresult")  # the numbers of it can still be seen
        p.wait_for_selector("#resput:not([hidden])")
        # out of the gallery now: gone for good, and that is said
        p.click("nav [data-go=gallery]")
        p.wait_for_selector("#galdrop")
        p.click("#galdrop")
        p.wait_for_selector("#f-yes")
        assert "갤러리에만 있습니다" in p.inner_text("#dlg") and "되돌릴 수 없습니다" in p.inner_text("#dlg")
        p.click("#f-yes")
        p.wait_for_selector("text=아직 담은 장소가 없습니다")
        assert p.evaluate(COUNT) == {"records": 0, "files": 0, "places": 0, "scans": 0}


def test_near_places_are_offered_never_joined(page_file):
    with opened(page_file.as_uri()) as p:
        no_examples(p)
        sample(p)
        put(p, "가 마당", "55.6050, 13.0038")
        sample(p)
        put(p, "나 호수", "55.7000, 13.2000")
        sample(p)
        put(p, "다 위치 없음")
        # a run with a place of its own, 11 m from the first one
        rid = p.evaluate("""async () => { const r = (await LiveStore.all())[0], id = 'r-near'; await LiveStore.put({ ...r, id, name: '가까운 촬영', at: r.at + 5000, where: LiveGeo.where(55.6051, 13.0038, { h_acc: 9, src: 'capture' }), shot: { t: r.at, src: 'camera' } }); return id; }""")
        p.click("nav [data-go=records]")
        p.click(f"[data-r=put][data-id={rid}]")
        p.wait_for_selector("#f-go")
        t = p.inner_text("#dlg")
        assert "가까운 장소가 있습니다" in t and "11 m 떨어짐. 이 스캔 ±9 m, 저장된 위치 정확도 모름" in t and p.is_checked("[name=f-place][value=new]")
        assert [x for x in p.evaluate("[...document.querySelectorAll('#f-other option')].map((o) => o.textContent)")] == ["나 호수", "다 위치 없음"]
        shot(p, "갤러리2_담기창_가까운장소_폰")
        p.check("[name=f-place][value=other]")
        p.select_option("#f-other", label="다 위치 없음")
        assert p.is_visible("#f-use") and p.is_hidden("#f-name")
        p.evaluate("document.querySelector('[name=f-place]').click()")
        assert p.is_hidden("#f-use")
        p.click("#f-go")
        p.wait_for_selector("#galscans .scan >> nth=1")
        assert p.inner_text("#galname") == "가 마당" and p.evaluate("LiveStore.places().then((a) => a.length)") == 3
        p.click("#galback")
        p.wait_for_selector(".card")
        names = "[...document.querySelectorAll('.card b')].map((b) => b.textContent)"
        p.select_option("#galsort", "name")
        assert p.evaluate(names) == ["가 마당", "나 호수", "다 위치 없음"]
        p.fill("#galfind", "호수")
        assert p.evaluate(names) == ["나 호수"]
        # put into the wrong place: moved
        p.fill("#galfind", "")
        p.click(".card >> nth=0")
        p.click("[data-more] >> nth=0")
        p.select_option("#f-move", label="나 호수")
        p.click("#f-save")
        p.wait_for_function("document.getElementById('galname').textContent === '나 호수' && document.querySelectorAll('.scan').length === 2")


def backup(p, to, sel="#galbackup"):
    p.click(sel)
    p.wait_for_selector("#pk-save", timeout=60000)
    return grab(p, "#pk-save", to)


def bring(p, f, go=True):
    p.click("nav [data-go=gallery]")
    p.wait_for_selector("#galimport")
    p.set_input_files("#galin", str(f))
    p.wait_for_selector("#pk-go, #pk-bad")
    if go and p.locator("#pk-go").count():
        p.click("#pk-go")
        p.wait_for_selector("#pk-done", timeout=60000)
    t = p.inner_text("#dlg")
    p.click("#dlg >> text=닫기")
    return t


def rewrite(src, to, change=lambda n, b: (n, b), more=(), how=zipfile.ZIP_STORED):
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(to, "w", how) as b:
        for i in a.infolist():
            x = change(i.filename, a.read(i))
            if x:
                b.writestr(*x)
        for n, d in more:
            b.writestr(n, d)
    return to


def test_backup_and_back(page_file, tmp_path):
    with opened(page_file.as_uri(), SMALL) as p:
        no_examples(p)
        sample(p)
        put(p, "마당", "55.6050, 13.0038", memo="돌담 옆")
        sample(p)
        put(p, "호수")
        p.click("#galback")
        p.wait_for_selector(".card >> nth=1")
        assert "백업하지 않은 스캔 2개" in p.inner_text("#galsafe")
        p.click("#galbackup")
        p.wait_for_selector("#pk-save")
        assert "위치, 메모, 3D가 모두" in p.inner_text("#dlg")
        shot(p, "갤러리5_백업창_폰")
        grab(p, "#pk-save", tmp_path / "all.zip")
        p.wait_for_function("document.getElementById('galsafe').innerText.includes('마지막 백업')")
        before = p.evaluate("LiveStore.scans().then((a) => a.map((s) => [s.id, s.points, s.place]).sort())")
        t = bring(p, tmp_path / "all.zip")  # into the same one: nothing twice
        assert "스캔 0개" in t and "2개는 건너뛰었습니다" in t and p.evaluate(COUNT)["scans"] == 2
        # the scans go, the records stay: brought in again they use the record that is there
        p.evaluate("LiveStore.scans().then((a) => LiveStore.dropScans(a))")
        bring(p, tmp_path / "all.zip")
        assert p.evaluate(COUNT) == {"records": 2, "files": 2, "places": 2, "scans": 2}
    z = zipfile.ZipFile(tmp_path / "all.zip")
    names = z.namelist()
    assert z.testzip() is None and "gallery.json" in names and sum(n.endswith("/place.json") for n in names) == 2 and sum(n.endswith("/points_shown.ply") for n in names) == 2 and not [n for n in names if n.lower().endswith((".jpg", ".jpeg", ".mp4", ".mov"))]
    o = next(json.loads(z.read(n)) for n in names if n.endswith("/place.json") and b"13.0038" in z.read(n))
    assert all(f"places/{o['id']}/{f}" in names for f in o["scans"][0]["files"]) and len(o["scans"][0]["files"]) > 5
    # packed again by a computer: compressed, in a folder, with its own extra files. And names that try to get out
    rewrite(tmp_path / "all.zip", tmp_path / "again.zip", lambda n, b: (f"갤러리 백업/{n}", b), [("__MACOSX/갤러리 백업/._gallery.json", b"x"), ("../../evil.txt", b"x"), ("갤러리 백업/places/../../x/place.json", b"{}"), (f"갤러리 백업/places/{o['id']}/scans/{o['scans'][0]['id']}/files/../../../evil.ply", b"x"),
                                                                                                               (f"갤러리 백업/places/{o['id']}/scans/{o['scans'][0]['id']}/files/other.exe", b"x")], zipfile.ZIP_DEFLATED)
    with opened(page_file.as_uri(), SMALL) as p:  # another browser
        no_examples(p)
        t = bring(p, tmp_path / "again.zip")
        assert "스캔 2개와 새 장소 2개" in t, t
        assert p.evaluate("LiveStore.scans().then((a) => a.map((s) => [s.id, s.points, s.place]).sort())") == before
        assert p.evaluate("LiveStore.all().then((a) => a.length)") == 0  # only in the gallery
        assert not [f for f in p.evaluate("LiveStore.scans().then((a) => Promise.all(a.map(async (s) => Object.keys(await LiveStore.files(s.run))))).then((a) => a.flat())") if "evil" in f or "exe" in f]
        p.click(".card:has-text('마당')")
        p.wait_for_selector("#galfiles [data-f=stl]")
        assert "55.605000, 13.003800" in p.inner_text("#galinfo") and "돌담 옆" in p.inner_text("#galinfo")
        p.click("#galbar [data-v=surface]")
        p.wait_for_function("document.querySelector('#galbar [data-v=surface]').getAttribute('aria-pressed') === 'true'")
        # one place alone
        backup(p, tmp_path / "one.zip", "#galone")
        assert sum(n.endswith("/place.json") for n in zipfile.ZipFile(tmp_path / "one.zip").namelist()) == 1


def test_broken_and_hostile_backups(page_file, tmp_path):
    with opened(page_file.as_uri()) as p:
        no_examples(p)
        sample(p)
        put(p, "마당", "55.6050, 13.0038")
        backup(p, tmp_path / "a.zip", "#galone")
    a = (tmp_path / "a.zip").read_bytes()
    z = zipfile.ZipFile(tmp_path / "a.zip")
    stream = next(i for i in z.infolist() if i.filename.endswith("stream.bin"))
    flipped = bytearray(a)
    flipped[stream.header_offset + 200 + stream.file_size // 2] ^= 255
    cases = {"cut": a[: len(a) // 2], "text": b"hello", "empty": b"", "flip": bytes(flipped)}
    buf = io.BytesIO()
    zipfile.ZipFile(buf, "w").writestr("a.txt", "x")
    cases["other"] = buf.getvalue()

    def rec(f):
        def change(n, b):
            if not n.endswith("record.json"):
                return n, b
            r = json.loads(b)
            f(r)
            return n, json.dumps(r).encode()
        return change

    def first_map(edit):  # the head of the first 3D message, changed
        def change(n, b):
            if not n.endswith("stream.bin"):
                return n, b
            k = struct.unpack("<I", b[:4])[0]
            h = json.loads(b[4:4 + k])
            edit(h)
            j = json.dumps(h).encode()
            assert len(j) <= k or True
            return n, struct.pack("<I", k) + j[:k].ljust(k) + b[4 + k:]
        return change

    def evil(r):
        r.update(name=EVIL, memo=EVIL, why=EVIL, real=True, server={"stand_in": False, "preset": EVIL, "window": EVIL, "stride": EVIL, "method": EVIL, "settings": {"preset": EVIL, "__proto__": {"x": 1}}}, page={"sent": 5, "dropped": 0}, taken=[0, 1e300, 5])
        r["opts"].update(side=EVIL, fps=1e-9, mesh=EVIL)
        r["final"]["lane"] = {"load": 1e300, "skipped_windows": 0}
        for e in r["events"]:
            if "msg" in e:
                e["msg"]["load"] = 1e300

    hostile = {"evil": rec(evil), "late": rec(lambda r: r["events"][-1].update(t=1e15)), "far": rec(lambda r: next(e for e in r["events"] if "at" in e).update(at=10**9)), "noevents": rec(lambda r: r.update(events=5)),
               "hugeids": first_map(lambda h: h.update(n=10**9)), "badjson": lambda n, b: (n, b"{" if n.endswith("record.json") else b)}
    for k, f in hostile.items():
        cases[k] = rewrite(tmp_path / "a.zip", tmp_path / f"{k}.tmp", f).read_bytes()

    def evil_place(n, b):
        if not n.endswith("/place.json"):
            return n, b
        o = json.loads(b)
        o.update(name=EVIL, address=EVIL, tags=[EVIL, 5, None], note=EVIL, location={"lat": 1e9, "lon": 5})
        o["scans"][0].update(note=EVIL, captured_utc="x", location={"lat": "55", "lon": None})
        return n, json.dumps(o).encode()

    cases["evilplace"] = rewrite(tmp_path / "a.zip", tmp_path / "p.tmp", evil_place).read_bytes()
    with opened(page_file.as_uri()) as p:
        no_examples(p)
        said = {}
        for k, b in cases.items():
            if k in ("evil", "evilplace"):
                continue
            (tmp_path / f"{k}.zip").write_bytes(b)
            said[k] = bring(p, tmp_path / f"{k}.zip")
            assert p.evaluate(COUNT) == {"records": 0, "files": 0, "places": 0, "scans": 0}, k
        assert all("들여올 수 없습니다" in said[k] for k in ("cut", "text", "empty", "other")) and all("깨진 스캔 1개" in said[k] for k in ("flip", "late", "far", "noevents", "hugeids", "badjson")), said
        for k in ("evil", "evilplace"):
            (tmp_path / f"{k}.zip").write_bytes(cases[k])
            t = bring(p, tmp_path / f"{k}.zip")
            assert "새 장소 1개" in t or "깨진 스캔 1개" in t, t
            if p.evaluate(COUNT)["scans"]:
                p.click(".card")
                p.wait_for_selector("#galfiles [data-f=map]")
                p.click("#galresult")
                p.wait_for_selector("#resbody:not([hidden])")
                p.wait_for_timeout(300)
                p.click("#numbers summary")
                p.evaluate("LiveStore.scans().then((a) => LiveStore.dropScans(a)).then(() => LiveStore.places()).then((a) => Promise.all(a.map((x) => LiveStore.dropPlace(x.id))))")
            assert p.evaluate("window.hacked") is None and p.evaluate("document.querySelectorAll('img[src=x]').length") == 0, k
            p.click("nav [data-go=gallery]")


# ---------------------------------------------------------------- what is kept, and what when it cannot be
def test_records_of_the_version_before_stay(host, tmp_path):
    """Version 2 -> 3 of the store: written with the store.js of the commit before, read with this one."""
    old = subprocess.run(["git", "-C", str(APP.parents[1]), "show", "4db8e1f:live/app/store.js"], capture_output=True, text=True)
    if old.returncode:
        pytest.skip("commit 4db8e1f is not in this clone")
    site = tmp_path / "site"
    site.mkdir()
    for f in APP.iterdir():
        if f.suffix in (".js", ".css", ".html"):
            (site / f.name).write_bytes(f.read_bytes())
    page = (site / "index.html").read_text()
    (site / "index.html").write_text(page.replace("<title>", '<meta name="live-draft" content="1"><title>'))
    (site / "old.html").write_text('<meta charset="utf-8"><link rel="icon" href="data:,">' + "".join(f'<script src="{n}"></script>' for n in ("fake-engine.js", "mesh.js", "old.js")))
    (site / "old.js").write_text(old.stdout)
    url = host(site)
    with sync_playwright() as pw:
        from live.app.tests.test_app import FLAGS

        b = pw.chromium.launch(executable_path=CHROME, args=FLAGS)
        ctx = b.new_context(viewport=DESK, locale="ko-KR")
        q = ctx.new_page()
        q.goto(f"{url}/old.html")
        q.evaluate("""async () => { for (const k of [1, 2]) { const o = { kind: 'video', preset: 'preview', refine: true, compare: true, pace: 'real', seconds: 20, mesh: 'print' }, s = LiveFake.simulate(o);
            await LiveStore.put({ id: `old${k}`, at: 1.79e12 + k, name: `옛 기록 ${k}`, kind: 'video', opts: o, events: s.events.map((e) => (e.msg ? { t: e.t, msg: e.msg } : { t: e.t, buf: e.buf })), final: s.final, cost: 0, why: '', cut: false, memo: '메모', fake: true }); await LiveStore.putFiles(`old${k}`, LiveMesh.example('print')); } }""")
        look = "(async () => { const h = async (b) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', b))].join(); const out = []; for (const r of await LiveStore.all()) { const f = await LiveStore.files(r.id); out.push([r.id, r.name, r.memo, r.events.length, await h(r.events.find((e) => e.buf).buf), Object.keys(f).sort().join(), await h(f['model.stl'])]); } return out; })()"
        before = q.evaluate(look)
        p = ctx.new_page()  # the old page is still open in the other tab
        errors = []
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.goto(f"{url}/index.html")
        p.click("nav [data-go=records]")
        p.wait_for_selector(".rec >> nth=1")
        assert p.evaluate(look) == before and len(before) == 2 and p.evaluate("LiveStore.why") == ""
        assert p.evaluate("indexedDB.databases().then((d) => d[0].version)") == 3
        p.click("[data-r=put][data-id=old1]")  # a record of before goes into the gallery
        p.wait_for_selector("#f-go")
        p.fill("#f-name", "옛 장소")
        p.click("#f-go")
        p.wait_for_selector("#galfiles [data-f=stl]")
        assert p.evaluate(COUNT) == {"records": 2, "files": 2, "places": 1, "scans": 1} and errors == []
        b.close()


NO_STORE = "indexedDB.open = () => { throw new DOMException('no', 'SecurityError'); };"
FULL_STORE = "window.quota = true; const put0 = IDBObjectStore.prototype.put; IDBObjectStore.prototype.put = function (...a) { if (window.quota) throw new DOMException('The quota has been exceeded.', 'QuotaExceededError'); return put0.apply(this, a); };"


@pytest.mark.parametrize("script, says", [(NO_STORE, "저장을 막았습니다"), (FULL_STORE, "저장 공간이")])
def test_nothing_is_lost_silently(page_file, tmp_path, script, says):
    with opened(page_file.as_uri(), SMALL) as p:
        no_examples(p)
        p.context.add_init_script(script)
        p.reload()
        p.evaluate("LIVE.engine.speed = 4")
        sample(p)
        put(p, "마당")
        assert "백업하세요" in p.inner_text("#toast")
        p.click("#galback")
        p.wait_for_selector("#gallist .badbox")
        t = p.inner_text("#gallist")
        assert says in t and "창을 닫으면" in t
        wide(p)
        shot(p, "갤러리6_" + ("막힘" if script is NO_STORE else "가득참") + "_폰")
        backup(p, tmp_path / "a.zip")  # still possible
        assert zipfile.ZipFile(tmp_path / "a.zip").testzip() is None
        p.click("nav [data-go=records]")
        p.wait_for_selector(".rec")
        assert "사라집니다" in p.inner_text("#reclist")
        p.evaluate("LiveStore.scans().then((a) => LiveStore.dropScans(a))")
        p.evaluate("LiveStore.all().then((a) => Promise.all(a.map((r) => LiveStore.del(r.id)))).then(() => LiveStore.dropPlace('x'))")
        t = bring(p, tmp_path / "a.zip")
        assert "다 들여오지 못했습니다" in t  # never into memory only


# ---------------------------------------------------------------- two tabs (independent check of F-005)
@pytest.fixture
def two(page_file):
    """Two tabs of one browser. ``deaf``: the first one does not hear of the other, as a browser without BroadcastChannel or a tab that sleeps."""
    from contextlib import contextmanager

    @contextmanager
    def go(deaf):
        with opened(page_file.as_uri(), DESK) as a:
            no_examples(a)
            if deaf:
                a.context.add_init_script("if (!window.name) window.name = 'x'; delete window.BroadcastChannel;")
                a.reload()
                a.evaluate("LIVE.engine.speed = 4")
            b = a.context.new_page()
            errors = []
            b.on("pageerror", lambda e: errors.append(str(e)))
            b.goto(page_file.as_uri())
            yield a, b
            assert errors == [] and b.evaluate("LIVE.A.errors") == []
    return go


def copy_run(p, rid):
    p.evaluate("""async (id) => { const r = (await LiveStore.all())[0], f = await LiveStore.files(r.id); await LiveStore.put({ ...r, id, name: id, at: r.at + 1000 }); await LiveStore.putFiles(id, f); }""", rid)


def put_from_records(p, rid):
    p.click("nav [data-go=home]")
    p.click("nav [data-go=records]")
    p.click(f"[data-r=put][data-id={rid}]")
    p.wait_for_selector("#f-go")


SCANS = "LiveStore.scans().then(async (a) => { const ps = new Set((await LiveStore.places()).map((p) => p.id)), out = []; for (const s of a) out.push([ps.has(s.place), !!(await LiveStore.get(s.run)), !!(await LiveStore.files(s.run))]); return out; })"


def test_a_place_deleted_in_an_old_tab_while_another_adds_to_it(two):
    with two(True) as (a, b):
        sample(a)
        put(a, "마당")
        copy_run(a, "r-two")
        a.click("#galdrop")  # the question is open, it says one scan
        a.wait_for_selector("#f-yes")
        assert "스캔 1개가 든" in a.inner_text("#dlg")
        put_from_records(b, "r-two")
        b.check("[name=f-place][value=other]")
        b.click("#f-go")
        b.wait_for_selector(".scan >> nth=1")
        a.click("#f-yes")
        a.wait_for_selector("#dlg >> text=아직 지우지 않았습니다")  # counted again in the same writing
        assert "스캔 2개가 든" in a.inner_text("#dlg") and a.evaluate(COUNT)["scans"] == 2
        # the other way round: the place is gone while the window to add to it is open
        copy_run(b, "r-three")
        put_from_records(b, "r-three")
        b.check("[name=f-place][value=other]")
        a.click("#f-yes")
        a.wait_for_function("document.getElementById('toast').textContent === '지웠습니다'")
        b.click("#f-go")
        b.wait_for_function("document.getElementById('toast').textContent.includes('다른 창에서 지워졌습니다')")
        assert b.evaluate(SCANS) == [] and b.evaluate("LiveStore.all().then((x) => x.length)") == 3  # nothing without a place, the records stay
        b.wait_for_selector("#f-go")
        b.click("#f-go")
        b.wait_for_selector("#galfiles [data-f=stl]")
        assert b.evaluate(SCANS) == [[True, True, True]]


def test_one_run_is_in_the_gallery_once(two):
    with two(True) as (a, b):
        sample(a)
        rid = a.evaluate("LIVE.A.run.id")
        a.click("#resput")
        a.wait_for_selector("#f-go")
        put_from_records(b, rid)
        b.fill("#f-name", "먼저")
        b.click("#f-go")
        b.wait_for_selector("#galfiles [data-f=stl]")
        a.fill("#f-name", "나중")
        a.click("#f-go")
        a.wait_for_selector("#galfiles [data-f=stl]")
        assert a.inner_text("#galname") == "먼저" and "이미 담았습니다" in a.inner_text("#toast") and a.evaluate(COUNT) == {"records": 1, "files": 1, "places": 1, "scans": 1}
        # two of the same run, made by the version before: the 3D stays as long as one of them needs it
        a.evaluate("""async () => { const s = (await LiveStore.scans())[0], p = (await LiveStore.places())[0]; await LiveStore.save([['places', { ...p, id: 'p-b', name: '둘째' }], ['scans', { ...s, id: 's-b', place: 'p-b' }]]); }""")
        a.evaluate(f"LiveStore.del('{rid}')")
        a.click("#galback")
        a.click(".card:has-text('둘째')")
        a.wait_for_selector("#galfiles [data-f=stl]")
        a.click("#galdrop")
        a.wait_for_selector("#f-yes")
        assert "다른 스캔도 쓰고 있어" in a.inner_text("#dlg") and "되돌릴 수 없습니다" not in a.inner_text("#dlg")
        a.click("#f-yes")
        a.wait_for_function("document.getElementById('toast').textContent === '지웠습니다'")
        assert a.evaluate(SCANS) == [[True, True, True]]
        a.click(".card")
        a.wait_for_selector("#galfiles [data-f=stl]")
        a.click("#galdrop")
        a.click("#f-yes")
        a.wait_for_selector("text=아직 담은 장소가 없습니다")
        assert a.evaluate(COUNT) == {"records": 0, "files": 0, "places": 0, "scans": 0}


def test_scans_that_lost_their_place_come_back(page_file, tmp_path):
    with opened(page_file.as_uri(), SMALL) as p:
        no_examples(p)
        sample(p)
        put(p, "마당", "55.6050, 13.0038")
        rid = p.evaluate("LiveStore.scans().then((s) => s[0].run)")
        p.evaluate("LiveStore.places().then((a) => LiveStore.change(() => ({ ops: [['del', 'places', a[0].id]] })))")  # as the version before could leave it
        p.evaluate(f"LiveStore.del('{rid}')")
        p.click("nav [data-go=home]")
        p.click("nav [data-go=gallery]")
        p.click("#galback")
        p.wait_for_selector(".card:has-text('장소를 잃은 스캔')")
        backup(p, tmp_path / "lost.zip")  # in the backup too
        assert sum(n.endswith("/stream.bin") for n in zipfile.ZipFile(tmp_path / "lost.zip").namelist()) == 1
        p.click(".card")
        p.wait_for_selector("#galfiles [data-f=stl]")
        wide(p)
        shot(p, "갤러리7_잃은스캔_폰")
        p.click("#galedit")
        p.fill("#f-name", "돌아온 마당")
        p.click("#f-save")
        p.wait_for_function("document.getElementById('galname').textContent === '돌아온 마당'")
        assert p.evaluate(SCANS) == [[True, True, True]] and p.inner_text("#galedit") == "고치기"


@pytest.mark.parametrize("deaf", [True, False])
def test_a_backup_has_what_another_tab_added(two, tmp_path, deaf):
    with two(deaf) as (a, b):
        sample(a)
        put(a, "마당")
        a.click("#galback")
        a.wait_for_selector(".card")
        copy_run(b, "r-two")
        put_from_records(b, "r-two")
        b.fill("#f-name", "호수")
        b.click("#f-go")
        b.wait_for_selector("#galfiles [data-f=stl]")
        if not deaf:
            a.wait_for_selector(".card >> nth=1")  # heard of it by itself
            assert "백업하지 않은 스캔 2개" in a.inner_text("#galsafe")
        a.click("#galbackup")
        a.wait_for_selector("#pk-save")
        assert "장소 2개, 스캔 2개" in a.inner_text("#dlg")
        copy_run(b, "r-three")  # while the file is ready but not yet taken
        put_from_records(b, "r-three")
        b.fill("#f-name", "숲")
        b.click("#f-go")
        b.wait_for_selector("#galfiles [data-f=stl]")
        grab(a, "#pk-save", tmp_path / "a.zip")
        assert sum(n.endswith("/stream.bin") for n in zipfile.ZipFile(tmp_path / "a.zip").namelist()) == 2
        a.wait_for_function("document.getElementById('galsafe').innerText.includes('백업하지 않은 스캔 1개')")  # by what was in it, not by the clock
        # corrected later: that is not in the backup either
        a.click(".card:has-text('마당')")
        a.click("#galedit")
        a.fill("#f-memo", "새 메모")
        a.click("#f-save")
        a.wait_for_function("document.getElementById('galinfo').innerText.includes('새 메모')")
        a.click("#galback")
        a.wait_for_function("document.getElementById('galsafe').innerText.includes('백업하지 않은 스캔 2개')")


def test_two_tabs_correct_the_same_place(two):
    with two(True) as (a, b):
        sample(a)
        put(a, "마당")
        a.click("#galedit")
        a.fill("#f-memo", "첫 탭")
        b.click("nav [data-go=gallery]")
        b.click(".card")
        b.click("#galedit")
        b.fill("#f-name", "안마당")
        b.click("#f-save")
        b.wait_for_function("document.getElementById('galname').textContent === '안마당'")
        a.click("#f-save")
        a.wait_for_selector("#f-other-tab:not(:empty)")
        assert "안마당" in a.inner_text("#f-other-tab") and a.evaluate("LiveStore.places().then((x) => x[0].name)") == "안마당"
        a.click("#f-save")
        a.wait_for_function("document.getElementById('galinfo').innerText.includes('첫 탭')")


def test_missing_files_are_filled_in(page_file, tmp_path):
    with opened(page_file.as_uri(), SMALL) as p:
        no_examples(p)
        sample(p)
        put(p, "마당")
        p.click("#galback")
        backup(p, tmp_path / "a.zip")
        whole = p.evaluate("LiveStore.scans().then((s) => LiveStore.files(s[0].run)).then((f) => Object.keys(f).sort())")
        drop = "(names) => LiveStore.scans().then(async (s) => { const r = (await LiveStore.change(() => ({}))) && (s[0] ? s[0].run : (await LiveStore.all())[0].id); await LiveStore.change(() => ({ ops: names.map((n) => ['del', n, n === 'files' || n === 'records' ? r : n === 'scans' ? s[0].id : s[0].place]) })); })"
        have = "LiveStore.scans().then((s) => LiveStore.files(s[0].run)).then((f) => Object.keys(f || {}).sort())"
        for gone in (["files"], ["files", "scans", "places"], ["records"], ["places"], ["records", "files"]):
            p.evaluate(drop, gone)
            t = bring(p, tmp_path / "a.zip")
            assert p.evaluate(have) == whole and p.evaluate(SCANS) == [[True, True, True]] and p.evaluate(COUNT) == {"records": 1, "files": 1, "places": 1, "scans": 1}, (gone, t)
            assert ("채웠습니다" in t) is (gone != ["places"]), (gone, t)
        # one file of several
        p.evaluate("LiveStore.scans().then(async (s) => { const f = { ...(await LiveStore.files(s[0].run)) }; delete f['model_print.stl']; await LiveStore.putFiles(s[0].run, f); })")
        assert "1개에 채웠습니다" in bring(p, tmp_path / "a.zip") and p.evaluate(have) == whole
        assert "건너뛰었습니다" in bring(p, tmp_path / "a.zip")
        # the backup says that it has a file and has not; and one made when the files were missing already
        rewrite(tmp_path / "a.zip", tmp_path / "less.zip", lambda n, b: None if n.endswith("model_print.stl") else (n, b))

        def none(n, b):
            if "/files/" in n:
                return None
            if n.endswith("/place.json"):
                o = json.loads(b)
                o["scans"][0]["files"] = [f for f in o["scans"][0]["files"] if "/files/" not in f]
                return n, json.dumps(o).encode()
            return n, b

        rewrite(tmp_path / "a.zip", tmp_path / "none.zip", none)
        wipe = "LiveStore.places().then((a) => LiveStore.dropPlace(a[0].id)).then(() => LiveStore.all()).then((a) => Promise.all(a.map((r) => LiveStore.del(r.id))))"
        p.evaluate(wipe)
        t = bring(p, tmp_path / "less.zip")
        assert "깨진 스캔 1개" in t and "빠진 것이 있습니다" in t and p.evaluate(COUNT)["scans"] == 0
        t = bring(p, tmp_path / "none.zip")
        assert "빠진 것이 있습니다" in t and "결과 파일" in t and p.evaluate(COUNT)["scans"] == 1


ASKS = "(() => { const e = new Event('beforeunload', { cancelable: true }); dispatchEvent(e); return e.defaultPrevented; })()"


def test_closing_is_asked_about_while_something_could_be_lost(page_file):
    with opened(page_file.as_uri(), SMALL) as p:
        no_examples(p)
        assert p.evaluate(ASKS) is False
        p.evaluate("(() => { for (const k of ['put', 'putFiles']) { const f = LiveStore[k]; LiveStore[k] = async (...a) => { await new Promise((ok) => { window.write = ok; }); window.write = null; return f(...a); }; } })()")
        dev(p, "on")
        p.click("#sample")
        p.wait_for_function("LIVE.A.run && !LIVE.A.run.live", timeout=60000)
        for what in ("기록을 이 기기에 저장하는 중", "결과 파일을 이 기기에 저장하는 중"):
            p.wait_for_function("!!window.write && document.getElementById('saving').textContent.includes(%s)" % json.dumps(what))
            p.click("nav [data-go=home]")
            p.wait_for_timeout(1200)
            assert p.is_visible("#saving") and p.evaluate(ASKS) is True  # on every screen, until it is done
            shot(p, "저장하는중_폰")
            p.evaluate("window.write()")
        p.wait_for_function("document.getElementById('saving').hidden")
        assert p.evaluate(ASKS) is False
    with opened(page_file.as_uri(), SMALL) as p:  # kept in memory only
        no_examples(p)
        p.context.add_init_script(FULL_STORE)
        p.reload()
        p.evaluate("LIVE.engine.speed = 4")
        sample(p)
        assert p.evaluate("LIVE.A.run.saved") is False and p.evaluate(ASKS) is True
        p.evaluate("window.quota = false")
        put(p, "마당")  # room again: the record and the files go with the scan
        assert p.evaluate("LiveStore.loose()") == 0 and p.evaluate(ASKS) is False and p.evaluate(COUNT) == {"records": 1, "files": 1, "places": 1, "scans": 1}


# ---------------------------------------------------------------- with a server
def test_film_of_a_server_and_then_without_it(world, tmp_path):  # noqa: F811
    film = tmp_path / "곳.mov"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(world["films"] / "마당.mp4"), "-c", "copy", "-metadata", "location=+55.6050+013.0038/", "-metadata", "creation_time=2026-12-30T12:00:00Z", str(film)], check=True)
    e = Engine(tmp_path / "out", world["truth"], **FULL)
    try:
        with page_at(f"{e.url}/app/#t={KEY}", SMALL, quiet=False) as p:
            until(p, "LIVE.engine.choices")
            p.click(".choices [data-kind=video]")
            p.set_input_files("#file", str(film))
            p.wait_for_selector("#picked .facts")
            t = p.inner_text("#picked")
            assert "55.605000, 13.003800" in t and "서버로 보내지 않습니다" in t
            tidy(p)
            p.click("#opts [value=max]")
            p.click("#upgo")
            until(p, "LIVE.A.run && !LIVE.A.run.live", 150)
            if p.evaluate("LIVE.A.run.bundle.state") == "getting":
                assert p.evaluate("document.getElementById('resput').disabled")
            until(p, "!document.getElementById('resput').disabled", 30)
            p.click("#resput")
            p.wait_for_selector("#f-go")
            assert p.input_value("#f-where") == "55.605000, 13.003800" and "파일에 든 위치" in p.inner_text("#f-said") and "촬영 2026. 12. 30." in p.inner_text("#dlg")
            p.fill("#f-name", "진짜 전송")
            p.click("#f-go")
            p.wait_for_selector("#galfiles [data-f=all]")
            out = b"".join(f.read_bytes() for f in (tmp_path / "out").rglob("*") if f.is_file() and f.suffix in (".json", ".csv", ".jsonl", ".txt"))
            assert b"13.0038" not in out and b"55.605" not in out  # the place stayed here ("55.60" alone is also a number of milliseconds now and then)
            sizes = p.inner_text("#galfiles")
            e.stop()
            p.wait_for_timeout(300)
            p.click("#galback")
            p.click(".card")
            p.wait_for_selector("#galfiles [data-f=all]")
            assert p.inner_text("#galfiles") == sizes and "예시 건물입니다" in p.inner_text("#galnote") and p.locator("#galhead [data-mode=stand]").count() == 1
            for k in p.evaluate("[...document.querySelectorAll('#galbar [data-v]')].map((b) => b.dataset.v).filter(Boolean)"):
                p.click(f"#galbar [data-v={k}]")
                until(p, f"document.querySelector('#galbar [data-v={k}]').getAttribute('aria-pressed') === 'true'", 30)
            shot(p, "갤러리_서버없이_폰")
            tidy(p)
            for k in p.evaluate("[...document.querySelectorAll('#galfiles [data-f]')].map((b) => b.dataset.f)"):
                assert grab(p, f"[data-f={k}]", tmp_path / k).startswith("시험모델_진짜_전송_")
            bytes_ = p.evaluate("LiveStore.scans().then((a) => a[0].bytes)")
            t0 = time.monotonic()
            p.click("#galone")
            until(p, "!!document.getElementById('pk-save')", 60)
            took = time.monotonic() - t0
            grab(p, "#pk-save", tmp_path / "b.zip")
            print("SCAN", bytes_, "BACKUP", (tmp_path / "b.zip").stat().st_size, f"{took:.1f} s", sizes)
            assert zipfile.ZipFile(tmp_path / "b.zip").testzip() is None
    finally:
        try:
            e.stop()
        except Exception:  # noqa: BLE001 - stopped above
            pass


@pytest.mark.parametrize("mode", ["here", "server", "off", "denied"])
def test_filming_with_gps(world, tmp_path, mode):  # noqa: F811
    e = Engine(tmp_path / "out", world["truth"], settings=from_preset("preview", warm_start=3, preview=4))
    try:
        with page_at(f"{e.url}/app/#t={KEY}", SMALL, CAMERA) as p:
            if mode != "denied":
                p.context.grant_permissions(["geolocation"])
            p.context.set_geolocation({"latitude": 55.605, "longitude": 13.0038, "accuracy": 40})
            p.click("nav [data-go=capture]")
            assert p.is_checked("#c-place") and "서버로 보내지 않습니다" in p.inner_text("#capintro") and not p.is_checked("#c-gps")
            tidy(p)
            if mode == "here":
                shot(p, "갤러리_촬영전_폰")
            if mode == "off":
                p.uncheck("#c-place")
            if mode == "server":
                p.click("#capintro summary")
                p.check("#c-gps")
            p.click("#capgo")
            until(p, "LIVE.engine.job && LIVE.engine.job.sent >= 5")
            p.context.set_geolocation({"latitude": 55.6051, "longitude": 13.0038, "accuracy": 7})
            until(p, "LIVE.engine.job.first.length >= 8")
            p.click("#capstop")
            until(p, "!LIVE.A.run.live", 60)
            until(p, "!document.getElementById('resput').hidden && !document.getElementById('resput').disabled", 30)
            w = p.evaluate("LIVE.A.run.where")
            csv = list((tmp_path / "out").rglob("gps.csv"))
            assert bool(csv) is (mode == "server")  # the server only has it when it was asked for
            if mode in ("here", "server"):
                assert (w["lat"], w["h_acc"], w["src"], w["n"]) == (55.6051, 7, "capture", 2) and w["spread"] == 11
            else:
                assert w is None
            p.click("#resput")
            until(p, "!!document.getElementById('f-go')")
            t = p.inner_text("#dlg")
            assert ("촬영 중 GPS, ±7 m" in t) if w else "촬영 중 위치가 없습니다" in t
            p.click("#dlg >> text=닫기")
            if mode == "off":  # only the button asks
                p.click("#resput")
                until(p, "!!document.getElementById('f-here')")
                p.click("#f-here")
                until(p, "document.getElementById('f-where').value !== ''")
                assert "이 기기의 위치" in p.inner_text("#f-said") and p.input_value("#f-where") == "55.605100, 13.003800"
    finally:
        e.stop()


# ---------------------------------------------------------------- the page at a fixed address
def test_addresses_that_may_read(monkeypatch):
    assert serve.allowed_origins("") == () and serve.allowed_origins(" https://a.netlify.app/ ,https://a.netlify.app,http://127.0.0.1:8000") == ("https://a.netlify.app", "http://127.0.0.1:8000")
    assert serve.allowed_origins("https://a.netlify.app:443") == ("https://a.netlify.app",)  # as a browser writes it
    for bad in ("*", "https://*.netlify.app", "https://a.netlify.app/x", "http://a.netlify.app", "a.netlify.app", "null", "https://a b.c", "https://a.c\r\nX: y"):
        with pytest.raises(ValueError):
            serve.allowed_origins(bad)
    args = ["--mode", "cpu", "--run", "/tmp/x", "--tag", "t"]
    monkeypatch.setenv("LIVE_ORIGINS", "https://a.netlify.app")
    assert serve.Serve._net(None) == {"origins": ("https://a.netlify.app",)} and serve.parse_args(args)
    monkeypatch.setenv("LIVE_ORIGINS", "*")
    with pytest.raises(SystemExit):  # before anything is started
        serve.parse_args(args)
    monkeypatch.delenv("LIVE_ORIGINS")
    assert serve.Serve._net(None) == {"origins": ()}


def test_static_folder(tmp_path):
    names = build_static.build(tmp_path / "site")
    assert {"index.html", "app.js", "gallery.js", "geo.js", "pack.js", "store.js", "style.css", "_headers", "robots.txt"} <= set(names) and not [n for n in names if n.endswith(".py")]
    h = (tmp_path / "site" / "_headers").read_text()
    assert "connect-src 'self' https://*.trycloudflare.com wss://*.trycloudflare.com https://huggingface.co https://*.hf.co;" in h and "noindex" in h and "frame-ancestors 'none'" in h and "'unsafe-eval'" not in h and "Disallow: /" in (tmp_path / "site" / "robots.txt").read_text()
    assert build_static.build(tmp_path / "site") == names  # over its own one
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "a").write_text("x")
    for out, eng in ((tmp_path / "mine", build_static.ENGINES), (tmp_path / "s2", ("https://a.b; script-src *",)), (tmp_path / "s2", ("*",))):
        with pytest.raises(ValueError):
            build_static.build(out, eng)
    assert (tmp_path / "mine" / "a").exists()


def test_fixed_address_and_connection_code(world, host, tmp_path):  # noqa: F811
    site = tmp_path / "site"
    site.mkdir()
    heads = []
    url = host(site, heads)
    a = Engine(tmp_path / "a", world["truth"], **FULL, origins=(url,))
    b = Engine(tmp_path / "b", world["truth"])  # does not know this page
    try:
        build_static.build(site / "x", (a.url, b.url))
        for f in (site / "x").iterdir():
            f.rename(site / f.name)
        heads += [tuple(x.strip().split(": ", 1)) for x in (site / "_headers").read_text().splitlines()[1:] if x.strip()]
        asked = []
        with page_at(f"{url}/", SMALL, quiet=False) as p:
            p.on("request", lambda r: asked.append(r.url))
            assert p.inner_text("#fake") == "서버 연결 안 됨" and "연결 코드" in p.inner_text("#server") and p.is_hidden("#sample")
            tidy(p)
            shot(p, "고정주소1_연결코드_폰")
            p.click("nav [data-go=gallery]")
            p.wait_for_selector("text=아직 담은 장소가 없습니다")
            assert p.evaluate("LiveStore.places().then((x) => x.length)") == 0  # no examples here
            p.click("nav [data-go=home]")
            p.fill("#join", f"{a.url}/app/")
            p.click("#joinform button")
            assert "열쇠가 없습니다" in p.inner_text("#joinbad")
            p.fill("#join", f"APP_URL={a.url}/app/#t={KEY}xxxxxxxx")
            until(p, f"document.getElementById('join').value === {json.dumps(a.url)}")  # the key is off the screen at once
            p.fill("#join", f"12:00:01Z PHONE_URL={a.url}/#t={KEY}")
            p.click("#joinform button")
            until(p, "LIVE.engine.real && LIVE.engine.server.state === 'on' && LIVE.engine.choices", 30)
            assert p.evaluate("LIVE.engine.readable && !LIVE.engine.same && !LIVE.engine.linked") and "예시 건물입니다" in p.inner_text("#band") and "지금까지 비용" in p.inner_text("#server")
            tidy(p)
            shot(p, "고정주소2_연결됨_폰")
            p.click(".choices [data-kind=video]")
            p.set_input_files("#file", str(world["films"] / "마당.mp4"))
            p.wait_for_selector("#picked .facts")
            p.click("#opts [value=max]")
            p.click("#upgo")
            until(p, "LIVE.A.run && !LIVE.A.run.live", 150)
            until(p, "LIVE.A.run.bundle && LIVE.A.run.bundle.state === 'have'", 30)  # the files too, from the other address
            assert p.evaluate("LIVE.A.run.final.error") is None and p.evaluate("Object.keys(LIVE.A.run.bundle.files)").count("map.ply") == 1
            put(p, "고정 주소의 장소")
            p.reload()  # this tab still knows the server
            until(p, "LIVE.engine.real && LIVE.engine.choices", 30)
            assert p.url == f"{url}/" and p.evaluate("LIVE.engine.readable")
            # the other server does not let this page read: said, with the name of the setting
            p.click("[data-s=connect]")
            p.fill("#addr", f"{b.url}/#t={KEY}")
            p.click("[data-act=go]")
            p.wait_for_selector("#dlg >> text=LIVE_ORIGINS")
            tidy(p)
            p.click("[data-act=stay]")
            until(p, "LIVE.engine.server.state === 'reachable'", 30)
            p.click("[data-s=connect]")
            p.click("[data-act=draft]")
            until(p, "document.getElementById('joinform')")
            p.click("nav [data-go=gallery]")  # the server is gone, the gallery is not
            p.wait_for_selector(".card")
            p.click("nav [data-go=capture]")
            p.click("#capgo")
            until(p, "document.getElementById('toast').textContent.includes('연결 코드')")
            assert not [u for u in asked if KEY in u]
    finally:
        a.stop()
        b.stop()
