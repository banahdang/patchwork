"""F-006: the online gallery. Two browsers (= two devices) on the page that build_static.py makes, at https://3dtwins.netlify.app, and a Hugging Face that is
played on this machine (fake_hf.py: what it is and is not). Headless Chrome: not Safari, not a phone, not the real service.

    python3 -m pytest -q live/app/tests/test_f006.py          PW_SHOTS=<folder> also writes the screenshots
"""

import contextlib
import hashlib
import json
import re
import shutil
import subprocess
import urllib.parse
import zipfile

import pytest

from live.app import build_static
from live.app.tests import fake_hf as F
from live.app.tests.test_app import CHROME, DESK, shot, sync_playwright
from live.app.tests.test_f005 import COUNT, SCANS, grab, no_examples, opened, page_file, put, put_from_records, sample, two  # noqa: F401 - fixtures
from live.app.tests.test_real import APP, FULL, KEY, Engine, tidy, until, world  # noqa: F401 - world is a fixture

pytestmark = pytest.mark.skipif(sync_playwright is None or CHROME is None or not shutil.which("openssl"), reason="needs playwright, Chrome and openssl")
PHONE = {"width": 375, "height": 812}
ROOT = "patchwork-online-1"
SECRETS = ("RESUME-secret", "SID-secret", "RESULT-secret")

# a run of a real server, as the records keep it (the 3D is the stand-in's), with a place and with what nobody else should get
RECORD = """async ([id, name, where]) => { const o = { kind: 'camera', preset: 'preview', refine: true, compare: true, pace: 'real', seconds: 14, mesh: 'print' }, s = LiveFake.simulate(o), files = LiveMesh.example('print', false);
  files['numbers.json'] = new TextEncoder().encode('{"fake": false}').buffer; files['map.ply'] = crypto.getRandomValues(new Uint8Array(50000)).buffer;
  await LiveStore.put({ id, at: 1798700000000, name, kind: 'camera', opts: o, events: s.events.map((e) => (e.msg ? { t: e.t, msg: e.msg } : { t: e.t, buf: e.buf })), final: { ...s.final, result: { ...(s.final.result || {}), id: 'RESULT-secret', path: '/api/results/RESULT-secret/', files: [] } }, cost: 0.1, why: '', cut: false, memo: '첫 메모', real: true,
    server: { stand_in: false, session_id: 'SID-secret', resume: 'RESUME-secret', preset: 'preview', window: 8, stride: 4 }, where: where ? { lat: 55.605, lon: 13.0038, alt: 12, alt_ref: 'ellipsoid', h_acc: 7, v_acc: 5, src: 'capture', t: 1798699990000 } : null, shot: { t: 1798699990000, src: 'camera' } }); await LiveStore.putFiles(id, files); }"""
SUMS = "async (id) => { const s = (await LiveStore.scans()).find((x) => !id || x.id === id), f = await LiveStore.files(s.run), r = await LiveStore.get(s.run), h = async (b) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', b))].map((x) => x.toString(16).padStart(2, '0')).join(''), o = {}; for (const k of Object.keys(f).sort()) o[k] = await h(f[k]); o.stream = await h(await new Blob(r.events.filter((e) => e.buf).map((e) => e.buf)).arrayBuffer()); o.messages = r.events.length; return o; }"


@pytest.fixture
def hf(tmp_path):
    h = F.FakeHF(tmp_path)
    build_static.build(tmp_path / "site", ("https://*.trycloudflare.com", "http://127.0.0.1:1"))
    h.url = h.host(tmp_path / "site")
    yield h
    h.stop()
    token_stays_home(h)


def token_stays_home(h):
    """Every request that came to any host: the tokens only in the Authorization header, only to huggingface.co."""
    for host, verb, path, auth, _ in h.log:
        assert "hf_" not in path
        assert "hf_" not in auth or host == "huggingface.co", (host, verb, path)


@contextlib.contextmanager
def devices(h, n=2, size=DESK):
    with sync_playwright() as pw:
        made, errors, asked = [], [], []
        for _ in range(n):
            b = pw.chromium.launch(executable_path=CHROME, args=h.flags)
            ctx = b.new_context(viewport=size, device_scale_factor=2 if size is PHONE else 1, has_touch=size is PHONE, is_mobile=size is PHONE, locale="ko-KR", accept_downloads=True)
            p = ctx.new_page()
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)  # refused on purpose, or an empty bucket
            p.on("request", lambda r: asked.append(r))
            p.goto(h.url)
            p.wait_for_selector("#app", state="visible")
            made.append(p)
        yield made
        errors[:] = [e for e in errors if "evil.example" not in e and "TrustedHTML" not in e and "trusted-types" not in e.lower() and "inline event handler" not in e]  # tried on purpose
        assert errors == [] and all(p.evaluate("LIVE.A.errors") == [] for p in made)
        for r in asked:
            host = urllib.parse.urlsplit(r.url).hostname
            assert host is None or host in ("huggingface.co", F.SITE, "127.0.0.1") or host.endswith((".hf.co", ".trycloudflare.com")), r.url
            assert "hf_" not in r.url
            try:
                assert "hf_" not in (r.post_data or "")
            except UnicodeDecodeError:
                pass  # a xorb
        for p in made:
            p.context.browser.close()


def join(p, token=F.GOOD, keep=True, ok=True):
    p.click("nav [data-go=gallery]")
    p.click("#on-join")
    p.fill("#on-token", token)
    if not keep:
        p.uncheck("#on-keep")
    p.click("#on-go")
    if ok:
        until(p, "!document.getElementById('dlg').open && document.getElementById('galonline').dataset.state === 'on'", 20)


def toast(p, text, timeout=30):
    until(p, f"document.getElementById('toast').textContent.includes({json.dumps(text, ensure_ascii=False)})", timeout)


def refused(p, timeout):
    until(p, "document.getElementById('dlg').open && !!document.getElementById('on-failed')", timeout)


def keep(p, name, rid="r-1", where=True):
    p.evaluate(RECORD, [rid, "촬영", where])
    put_from_records(p, rid)
    p.fill("#f-name", name)
    p.fill("#f-memo", "장소 메모")
    p.fill("#f-address", "시청 앞 비밀")
    p.click("#f-go")
    p.wait_for_selector("#galfiles [data-f=stl]")


def upload(p, nowhere=False):
    p.click("#galup")
    p.wait_for_selector("#up-go")
    if nowhere:
        p.check("#up-nowhere")
    text = p.inner_text("#dlg")
    p.click("#up-go")
    toast(p, "온라인에도 저장했습니다")
    until(p, "!!document.querySelector('#galkeep [data-w=both]')")
    return text


def unfold(p):
    p.wait_for_selector("#galonline")
    p.evaluate("(() => { const d = document.getElementById('galonline'); if (d.tagName === 'DETAILS') d.open = true; })()")


def look(p):  # the gallery list, read again from online
    if p.is_visible("#galback"):
        p.click("#galback")
    p.wait_for_selector("#galonline")
    was = len([1 for x in p.hf.log if "/tree/" in x[2]])
    unfold(p)
    p.click("#on-again")
    for _ in range(100):
        if len([1 for x in p.hf.log if "/tree/" in x[2]]) > was:
            break
        p.wait_for_timeout(50)
    p.wait_for_timeout(500)


@pytest.fixture
def pair(hf):
    @contextlib.contextmanager
    def go(size=DESK, n=2):
        with devices(hf, n, size) as d:
            for p in d:
                p.hf = hf
            yield d
    return go


# ---------------------------------------------------------------- from one device to the other and to the end
def test_from_one_device_to_the_other(hf, pair, tmp_path):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        assert "이 기기에만 있습니다" in a.inner_text("#galkeep") and not hf.files  # nothing goes by itself
        t = upload(a)
        assert all(w in t for w in ("3D와 수치", "결과 파일", "55.605000, 13.003800", "사진과 영상은 올리지 않습니다", "비공개", F.BUCKET, "크기"))
        whole = a.evaluate(SUMS, None)
        # the big files first, the entry last; all names their own
        adds = [[o["path"] for o in b_ if o["type"] == "addFile"] for b_ in hf.batches]
        adds = [x for x in adds if x]
        assert "/pending/" in adds[0][0] and all("/data/" in x for x in adds[1]) and any("/list/scans/" in x for x in adds[2]) and len(adds) == 3 and not hf.names("/pending/")
        blob = b"\n".join(hf.files.values())
        assert not [s for s in SECRETS if s.encode() in blob] and b"hf_" not in blob and KEY.encode() not in blob
        # the other device
        join(b)
        b.wait_for_selector(".card:has-text('마당')")
        assert b.inner_text(".card .wheretag") == "온라인" and b.locator(".card img").count() == 1 and b.evaluate(COUNT)["scans"] == 0
        b.click(".card")
        b.wait_for_selector("#galget:not([hidden])")
        t = b.inner_text("#galplace")
        assert "온라인에만 있습니다" in t and "장소 메모" in t and "55.605000, 13.003800" in t and "시청 앞 비밀" in t and "B)" in b.inner_text("#galget")
        before = len(hf.made)
        b.click("#galget")
        b.wait_for_selector("#galfiles [data-f=stl]")
        assert len(hf.made) > before and b.evaluate(COUNT) == {"records": 0, "files": 0, "places": 0, "scans": 0}  # looked at only
        for k in ("map", "all", "print-obj", "stl", "surface-obj", "json"):
            for p, d in ((a, "a"), (b, "b")):
                grab(p, f"[data-f={k}]", tmp_path / f"{d}-{k}")
            x, y = (tmp_path / f"a-{k}").read_bytes(), (tmp_path / f"b-{k}").read_bytes()
            if k.endswith("obj"):
                x, y = ({n: z.read(n) for n in z.namelist()} for z in (zipfile.ZipFile(tmp_path / f"a-{k}"), zipfile.ZipFile(tmp_path / f"b-{k}")))
            assert x == y or k == "json", k
            assert k.endswith("obj") or not any(s.encode() in y for s in (*SECRETS, "hf_")), k
        b.click("#galbar [data-v=print]")
        until(b, "document.querySelector('#galbar [data-v=print]').getAttribute('aria-pressed') === 'true'")
        b.click("#galkeephere")
        toast(b, "이 기기에도 담았습니다")
        b.wait_for_selector("#galkeep [data-w=both]")
        assert b.evaluate(SUMS, None) == whole and b.evaluate(SCANS) == [[True, True, True]]  # byte for byte
        # corrected here, seen there
        b.click("#galedit")
        b.fill("#f-name", "안마당")
        assert b.is_checked("#f-net")
        b.click("#f-save")
        toast(b, "이 기기와 온라인에서 고쳤습니다")
        assert len(hf.names("/list/places/")) == 1  # the replaced one is gone
        look(a)
        a.click(".card")
        a.wait_for_selector("#galdiffers")
        assert "안마당" in a.inner_text("#galdiffers") and a.inner_text("#galname") == "마당"  # what is on this device is not changed by itself
        a.click("#galmatch")
        until(a, "document.getElementById('galname').textContent === '안마당'")
        assert a.locator("#galdiffers").count() == 0
        # taken away online: stays on both devices. Then here: for good
        a.click("[data-more]")
        a.click("#f-dropnet")
        a.wait_for_selector("#drop-here")
        assert a.locator("#drop-last").count() == 0 and "이전 판을 남기지 않습니다" in a.inner_text("#dlg")
        a.click("#f-yes")
        toast(a, "온라인에서 지웠습니다")
        assert hf.names("/data/") == [] and hf.names("/list/scans/") == [] and a.evaluate(SCANS) == [[True, True, True]]
        a.click("#galdropnet")
        a.click("#f-yes")
        until(a, "!document.getElementById('dlg').open")
        assert not hf.files
        look(b)
        b.click(".card")
        b.wait_for_selector("#galkeep [data-w=here]")


def test_phone_width(hf, pair):
    with pair(PHONE) as (a, b):
        a.click("nav [data-go=gallery]")
        a.wait_for_selector("#on-join")
        tidy(a)
        shot(a, "온라인1_연결전_폰")
        a.click("#on-join")
        a.wait_for_selector("#on-token")
        tidy(a)
        shot(a, "온라인2_토큰_폰")
        href = a.get_attribute(".howto a", "href")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
        assert q["repos"] == [f"bucket:{F.BUCKET}"] and q["repoPermissions"] == ["repo.content.read", "repo.write"] and q["tokenType"] == ["fineGrained"]
        a.click("#dlg >> text=닫기")
        join(a)
        keep(a, "마당")
        a.evaluate("document.getElementById('galkeep').scrollIntoView()")
        a.evaluate("scrollBy(0, -70)")
        shot(a, "온라인3_보관한곳_폰")
        a.click("#galup")
        tidy(a)
        shot(a, "온라인4_올리기전_폰")
        hf.delay["/xorbs/"] = 1.5
        a.click("#up-go")
        a.wait_for_selector("#on-bar")
        tidy(a)
        shot(a, "온라인5_올리는중_폰")
        toast(a, "온라인에도 저장했습니다")
        hf.delay.clear()
        join(b)
        keep(b, "부엌", "r-9", False)
        b.click("#galback")
        b.wait_for_selector(".card >> nth=1")
        tidy(b)
        b.evaluate("document.getElementById('toast').className = ''")
        shot(b, "온라인6_목록_폰")
        b.click(".card:has-text('마당')")
        b.wait_for_selector("#galget:not([hidden])")
        tidy(b)
        shot(b, "온라인7_온라인에만_폰")
        b.click("#galget")
        b.wait_for_selector("#galfiles [data-f=stl]")
        tidy(b)
        shot(b, "온라인8_내려받아보기_폰")
        b.click("[data-more]")
        b.wait_for_selector("#f-dropnet")
        tidy(b)
        b.click("#f-dropnet")
        b.wait_for_selector("#drop-last")
        tidy(b)
        shot(b, "온라인9_마지막하나_폰")


def test_without_the_place(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        upload(a, nowhere=True)
        blob = b"\n".join(hf.files.values())
        for word in ("55.60", "13.0038", "시청", "1798699990000"):
            assert word.encode() not in blob or word.startswith("1798"), word
        assert "위치 없이 올렸습니다" in a.inner_text("#galkeep") and a.locator("#galdiffers").count() == 0  # the difference was wished for
        # correcting it does not put the place up by the way
        a.click("#galedit")
        assert a.is_checked("#f-nowhere")
        a.fill("#f-name", "안마당")
        a.click("#f-save")
        toast(a, "이 기기와 온라인에서 고쳤습니다")
        assert not [1 for x in hf.files.values() if b"55.60" in x or "시청".encode() in x] and "55.605000" in a.inner_text("#galinfo")
        join(b)
        b.click(".card:has-text('안마당')")
        b.click("#galkeephere")
        toast(b, "이 기기에도 담았습니다")
        until(b, "document.getElementById('galinfo').innerText.includes('위치')")
        assert "55.60" not in b.inner_text("#galplace") and b.evaluate("LiveStore.places().then((p) => p[0].where)") is None


# ---------------------------------------------------------------- what can go wrong on the way
def test_stopped_and_broken_off(hf, pair):
    with pair() as (a, b):
        join(a)
        join(b)
        keep(a, "마당")
        hf.delay["/xorbs/"] = 3
        a.click("#galup")
        a.click("#up-go")
        a.wait_for_selector("#on-bar")
        a.keyboard.press("Escape")
        a.keyboard.press("Escape")
        a.mouse.click(5, 5)
        until(a, "document.getElementById('dlg').open", 2)
        assert a.evaluate("(() => { const e = new Event('beforeunload', { cancelable: true }); dispatchEvent(e); return e.defaultPrevented; })()")  # not lost by a slip
        a.click("#on-stop")
        toast(a, "그만두었습니다")
        hf.delay.clear()
        a.wait_for_timeout(500)
        assert not hf.files and a.evaluate("(() => { const e = new Event('beforeunload', { cancelable: true }); dispatchEvent(e); return e.defaultPrevented; })()") is False
        # the line breaks for good: nothing is listed, and the next try goes through
        hf.cut = ("/xorbs/", 99)
        a.click("#galup")
        a.click("#up-go")
        refused(a, 60)
        assert a.get_attribute("#on-failed", "data-kind") == "offline" and not hf.files
        hf.cut = ("/xorbs/", 1)  # once: tried again by itself
        a.click("#on-retry")
        toast(a, "온라인에도 저장했습니다")
        files = dict(hf.files)
        # broken off between the files and the entry, by a page that is closed: the other device sees nothing of it, and may clear it away after a day
        entry = [p for p in files if "/list/scans/" in p][0]
        sid = entry.split("/")[3]
        up = json.loads(files[entry])["upload"]

        def left(rev, **more):
            """The data of that upload and the note that it has begun, as a page that was closed leaves them."""
            hf.files.clear()
            hf.files.update({k.replace(up, rev): v for k, v in files.items() if "/data/" in k})
            note = {"schema": "patchwork-online/1", "kind": "pending", "scan_id": sid, "upload": rev, "files": sorted({k.rsplit("/", 1)[1] for k in files if "/data/" in k}), **more}
            hf.files[f"{ROOT}/pending/{sid}/{rev}.json"] = json.dumps(note).encode()
            hf.when.clear()
            hf.when.update({k: "2026-12-30T10:00:00.000Z" for k in hf.files})

        old = "0mf000000-" + up.split("-")[1]
        left(up)
        look(b)
        assert b.locator(".card").count() == 0 and "스캔 0개" in b.inner_text("#galonline") and b.locator("#on-tidy").count() == 0  # it could still be under way
        left(old)
        hf.when.clear()  # by the clock of the service it is young (the clock of the device was wrong)
        look(b)
        assert b.locator("#on-tidy").count() == 0
        left(old)
        look(b)
        b.click("#on-tidy")
        t = b.inner_text("#tidy-list")
        assert "stream.bin" in t and "KB" in t and hf.files
        b.click("#dlg >> text=그대로 두기")
        assert len(hf.files) > 5
        b.click("#on-tidy")
        hf.files[f"{ROOT}/data/{sid}/{old}/model_z.glb"] = b"1"  # not what was shown any more
        b.click("#f-yes")
        toast(b, "아직 치우지 않았습니다")
        assert len(hf.files) > 5
        left(old)
        look(b)
        b.click("#on-tidy")
        b.click("#f-yes")
        toast(b, "치웠습니다")
        assert not hf.files
        # a file is missing or has another size: not shown either
        for change in (lambda f: f.pop([k for k in f if k.endswith("stream.bin")][0]), lambda f: f.update({[k for k in f if k.endswith("model_print.stl")][0]: b"short"})):
            hf.files.clear()
            hf.files.update(files)
            change(hf.files)
            look(b)
            assert b.locator(".card:has-text('스캔 1개')").count() == 0 and "자료가 모자란 항목 1개" in b.inner_text("#galonline") and b.locator("#on-tidy").count() == 0


def test_download_broken_off_or_changed(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        upload(a)
        join(b)
        b.click(".card")
        hf.cut = ("stream.bin", 99)  # once or twice it goes on by itself: test_big_and_new_files
        b.click("#galget")
        refused(b, 60)
        hf.cut = None
        assert b.get_attribute("#on-failed", "data-kind") in ("offline", "broken") and b.evaluate(COUNT)["scans"] == 0
        b.click("#on-retry")
        b.wait_for_selector("#galfiles [data-f=stl]")
        # same size, other bytes: the sum says so
        b.reload()
        b.click("nav [data-go=gallery]")
        b.click(".card")
        k = hf.names("model_print.stl")[0]
        good = hf.files[k]
        hf.files[k] = bytes([good[0] ^ 1]) + good[1:]
        b.click("#galkeephere")
        refused(b, 30)
        assert b.get_attribute("#on-failed", "data-kind") == "broken" and b.evaluate(COUNT)["scans"] == 0
        hf.files[k] = good
        # stopped in the middle
        b.click("#dlg >> text=닫기")
        hf.delay["model"] = 1
        b.click("#galget")
        until(b, "document.getElementById('galget').textContent.includes('그만두기')")
        b.click("#galget")
        until(b, "document.getElementById('galget').textContent.includes('내려받아 보기')", 20)
        hf.delay.clear()
        # deleted over there while this page still shows it
        a.click("#galdropnet")
        a.click("#f-yes")
        toast(a, "온라인에서 지웠습니다")
        b.click("#galget")
        refused(b, 30)
        assert b.get_attribute("#on-failed", "data-kind") == "gone"
        b.click("#dlg >> text=닫기")
        b.wait_for_selector("text=아직 담은 장소가 없습니다")


def test_offline_expired_and_no_right_are_told_apart(hf, pair):
    with pair(n=1) as (a,):
        for token, kind, word in (("hello", None, "모양이 아닙니다"), (F.OLD, None, "만료"), (F.OTHER, None, "권한이 없을 때도")):
            join(a, token, ok=False)
            until(a, f"document.getElementById('on-bad').textContent.includes({json.dumps(word)})", 20)
            assert a.input_value("#on-token") == ("" if token != "hello" else "hello") and a.evaluate("localStorage.getItem('live-online-token')") is None
            a.click("#dlg >> text=닫기")
        # may only look
        join(a, F.READER)
        keep(a, "마당")
        assert a.is_disabled("#galup") and "쓰기 권한이 없습니다" in a.inner_text("#galkeep")
        a.click("#galback")
        assert "보기만" in a.inner_text("#galonline")
        a.click("#galonline summary")
        a.click("#on-part")
        until(a, "document.getElementById('galonline').dataset.state === 'off'")
        assert a.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage)").count("hf_") == 0
        # one that may do too much, and a bucket that is not private
        join(a, F.WIDE)
        assert "다른 것에도 권한이 있습니다" in a.inner_text("#gallist")
        hf.private = False
        a.reload()
        a.click("nav [data-go=gallery]")
        until(a, "document.getElementById('galonline') && document.getElementById('galonline').dataset.state === 'on'")
        assert "공개되어 있습니다" in a.inner_text("#gallist")
        a.click(".card")
        a.wait_for_selector("#galup")
        assert a.is_disabled("#galup")
        hf.private = True
        a.click("#galback")
        unfold(a)
        a.click("#on-part")
        # it stops working later: the gallery of this device is still there
        join(a)
        a.click(".card")
        upload(a)
        a.context.set_offline(True)
        a.click("#galback")
        unfold(a)
        a.click("#on-again")
        until(a, "document.getElementById('galonline').dataset.kind === 'offline'", 30)
        assert "마지막" in a.inner_text("#gallist") or "에 본 것입니다" in a.inner_text("#galonline")
        shot(a, "온라인_끊김_책상")
        a.click(".card")
        a.wait_for_selector("#galfiles [data-f=stl]")
        # deleting here what is said to be online, while that cannot be looked at: not promised
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-left")
        assert a.locator("#drop-net").count() == 0
        a.click("#dlg >> text=그대로 두기")
        a.evaluate("LiveStore.del('r-1')")
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-lost")
        assert "확인하지 못했습니다" in a.inner_text("#drop-lost")
        a.click("#dlg >> text=그대로 두기")
        a.context.set_offline(False)
        a.evaluate("localStorage.setItem('live-online-token', '%s')" % F.OLD)
        a.reload()
        a.click("nav [data-go=gallery]")
        until(a, "document.getElementById('galonline') && document.getElementById('galonline').dataset.kind === 'token'", 30)
        assert a.locator(".card").count() == 1 and a.is_visible("#on-join")
        tidy(a)


def test_the_token_stays_where_it_belongs(hf, pair):
    with pair(n=1) as (a,):
        join(a, keep=False)
        assert a.evaluate("[localStorage.getItem('live-online-token'), sessionStorage.getItem('live-online-token') !== null]") == [None, True]
        keep(a, "마당")
        upload(a)
        # nothing of it in the page, in the database, in the files that are taken away
        assert "hf_" not in a.content().replace("hf_로", "").replace("hf_...", "") and a.evaluate("JSON.stringify(LIVE.A, (k, v) => (v instanceof ArrayBuffer ? 0 : v)).includes('hf_')") is False
        assert a.evaluate("Object.keys(new LiveOnline.HfHub('a/b', 'hf_xxxxxxxxxxxx')).some((k) => JSON.stringify(new LiveOnline.HfHub('a/b', 'hf_xxxxxxxxxxxx')[k]).includes('hf_'))") is False
        a.click("#galone")
        until(a, "!!document.getElementById('pk-save')", 30)
        f = hf.site.parent / "b.zip"
        grab(a, "#pk-save", f)
        z = zipfile.ZipFile(f)
        assert not [n for n in z.namelist() if b"hf_" in z.read(n)]
        # the only door does not open to others, and takes the token off for the storage hosts
        bad = a.evaluate("""async (t) => { const out = []; const h = new LiveOnline.HfHub('evil.example/../../x', t); for (const u of ['https://evil.example/a']) { try { await fetch(u); out.push('open'); } catch { out.push('shut'); } } return out; }""", F.GOOD)
        assert bad == ["shut"]  # by the page's own policy
        a.context.pages[0].reload()
        a.click("nav [data-go=gallery]")
        until(a, "document.getElementById('galonline') && document.getElementById('galonline').dataset.state === 'on'", 20)  # this tab knows it
        q = a.context.new_page()  # another tab does not
        q.goto(hf.url)
        q.click("nav [data-go=gallery]")
        q.wait_for_selector("#on-join")
        q.close()
        # forgotten in one tab: the other tab lets go of it too
        unfold(a)
        a.click("#on-part")
        join(a)
        q = a.context.new_page()
        q.goto(hf.url)
        q.click("nav [data-go=gallery]")
        until(q, "document.getElementById('galonline') && document.getElementById('galonline').dataset.state === 'on'", 20)
        unfold(a)
        a.click("#on-part")
        until(q, "document.getElementById('galonline').dataset.state === 'off'")
        q.close()


def test_a_server_page_asks_for_no_token(page_file, world, tmp_path):  # noqa: F811
    """/app/ of a GPU server: another address every time, and its code comes from there."""
    e = Engine(tmp_path / "out", world["truth"])
    try:
        from live.app.tests.test_real import page_at

        with page_at(f"{e.url}/app/#t={KEY}", PHONE, quiet=False) as p:
            p.click("nav [data-go=gallery]")
            p.wait_for_selector("#galonline")
            assert p.get_attribute("#galonline", "data-state") == "none" and "고정 주소 화면에서만" in p.inner_text("#galonline") and p.locator("#on-join").count() == 0
            p.evaluate("localStorage.setItem('live-online-token', '%s')" % F.GOOD)
            p.click("nav [data-go=home]")
            p.click("nav [data-go=gallery]")
            p.wait_for_timeout(500)
            assert p.locator("#on-part").count() == 0
            tidy(p)
    finally:
        e.stop()


# ---------------------------------------------------------------- files that this page does not know yet: what a mesh is made of, a GLB
MORE = """async ([rid, size]) => { const f = { ...(await LiveStore.files(rid)) }, big = new Uint8Array(size); for (let i = 0; i < size; i += 65536) crypto.getRandomValues(big.subarray(i, Math.min(size, i + 65536)));
  f['material.pwm'] = big.buffer; f['model.glb'] = crypto.getRandomValues(new Uint8Array(60000)).buffer; await LiveStore.putFiles(rid, f); }"""


def test_big_and_new_files(hf, pair, tmp_path):
    size = 30_000_000
    with pair() as (a, b):
        join(a)
        a.evaluate(RECORD, ["r-1", "촬영", True])
        a.evaluate(MORE, ["r-1", size])
        put_from_records(a, "r-1")
        a.fill("#f-name", "마당")
        a.click("#f-go")
        a.wait_for_selector("#galfiles [data-f='file-model.glb']")
        assert "메시 재료 (material.pwm)" in a.inner_text("#galfiles") and "방 모습을 알아볼 수 있는 사진" in a.inner_text("#galfiles")
        whole = a.evaluate(SUMS, None)
        a.click("#galup")
        a.wait_for_selector("#up-go")
        t = a.inner_text("#dlg")
        assert "메시 재료 1개 30 MB: 방 모습을 알아볼 수 있는 사진 포함" in t and "줄인 사진이 들어 있습니다" in t
        shot(a, "온라인_메시재료_책상")
        a.check("#up-noroom")
        assert "방 모습을 알아볼 수 있는 사진 포함" not in a.inner_text("#dlg .updl")
        a.click("#up-go")
        toast(a, "온라인에도 저장했습니다")
        assert not hf.names("material.pwm") and len(hf.names("model.glb")) == 1
        until(a, "document.getElementById('galkeep').innerText.includes('메시 재료 없이 올렸습니다')")
        # later, with a line that breaks while the big one is on its way: goes on by itself, and when it gives up "again" does not send all of it again
        hf.cut = ("/xorbs/", 1)
        a.click("#galmore")
        assert "방 모습을 알아볼 수 있는 사진" in a.inner_text("#dlg")
        a.click("#more-go")
        toast(a, "파일을 더 올렸습니다", 60)
        assert len(hf.names("material.pwm")) == 1 and len(hf.names("/list/scans/")) == 1 and len(hf.files[hf.names("material.pwm")[0]]) == size
        until(a, "document.querySelector('#galkeep [data-w=both]') && !document.getElementById('galmore') && !document.getElementById('galkeep').innerText.includes('없이 올렸')")
        # the other device: looking at the 3D does not fetch the big one, which is offered by itself
        join(b)
        b.click(".card")
        hf.log.clear()
        b.click("#galget")
        b.wait_for_selector("#galfiles [data-f='file-material.pwm']")
        assert not [x for x in hf.log if "material.pwm" in x[2]] and [x for x in hf.log if "model.glb" in x[2]]
        hf.cut = ("material.pwm", 2)  # broken off twice in the middle: goes on from there
        grab(b, "[data-f='file-material.pwm']", tmp_path / "m")
        assert hashlib.sha256((tmp_path / "m").read_bytes()).hexdigest() == whole["material.pwm"] and len([x for x in hf.log if x[0] == "us.aws.cdn.hf.co" and "material.pwm" in x[2]]) >= 2
        b.click("#galkeephere")
        b.uncheck("#keep-room")
        b.click("#keep-go")
        toast(b, "이 기기에도 담았습니다")
        b.click("#gallack")
        toast(b, "빠진 파일을 채웠습니다")
        assert b.evaluate(SUMS, None) == whole
        # a backup carries them too
        b.click("#galone")
        until(b, "!!document.getElementById('pk-save')", 60)
        grab(b, "#pk-save", tmp_path / "b.zip")
        assert {"material.pwm", "model.glb"} <= {n.rsplit("/", 1)[-1] for n in zipfile.ZipFile(tmp_path / "b.zip").namelist()}
        b.evaluate("LiveStore.places().then((x) => LiveStore.dropPlace(x[0].id))")
        b.click("nav [data-go=home]")
        b.click("nav [data-go=gallery]")
        b.set_input_files("#galin", str(tmp_path / "b.zip"))
        b.click("#pk-go")
        until(b, "!!document.getElementById('pk-done')", 60)
        assert b.evaluate(SUMS, None) == whole


def test_an_upload_that_gave_up_goes_on(hf, pair):
    with pair() as (a, b):
        join(a)
        a.evaluate(RECORD, ["r-1", "촬영", True])
        a.evaluate(MORE, ["r-1", 20_000_000])
        put_from_records(a, "r-1")
        a.fill("#f-name", "마당")
        a.click("#f-go")
        a.wait_for_selector("#galup")
        done = []

        def after_first(ops):
            if not done and any("/data/" in x["path"] for x in ops):
                done.append(1)
                hf.refuse = ("/xet-write-token", 403)
                hf.cut = ("/xorbs/", 99)

        hf.on_batch = after_first  # the small ones are there, then nothing goes any more
        a.click("#galup")
        a.click("#up-go")
        refused(a, 90)
        n = len(hf.names("/data/"))
        assert n > 5 and not hf.names("/list/") and not hf.names("material.pwm")
        join(b)
        assert b.locator(".card").count() == 0
        hf.cut = hf.refuse = None
        before = len(hf.batches)
        a.click("#on-retry")
        toast(a, "온라인에도 저장했습니다", 60)
        sent = [o["path"].rsplit("/", 1)[1] for x in hf.batches[before:] for o in x if "/data/" in o["path"]]
        assert sent == ["material.pwm"] and len(hf.names("/data/")) == n + 1  # only what was missing
        # given up for good: what was there is taken away
        a.click("#galdropnet")
        a.click("#f-yes")
        toast(a, "온라인에서 지웠습니다")
        done.clear()
        a.click("#galup")
        a.click("#up-go")
        refused(a, 90)
        assert hf.names("/data/")
        hf.cut = hf.refuse = None
        a.click("#dlg >> text=닫기")
        for _ in range(50):
            if not hf.files:
                break
            a.wait_for_timeout(200)
        assert not hf.files


def test_two_devices_add_files_to_one_scan(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        upload(a)
        join(b)
        b.click(".card")
        b.click("#galkeephere")
        toast(b, "이 기기에도 담았습니다")
        for p, name in ((a, "model_a.glb"), (b, "model_b.glb")):
            p.evaluate("async (n) => { const s = (await LiveStore.scans())[0], f = { ...(await LiveStore.files(s.run)) }; f[n] = crypto.getRandomValues(new Uint8Array(5000)).buffer; await LiveStore.putFiles(s.run, f); }", name)
            p.click("nav [data-go=home]")
            p.click("nav [data-go=gallery]")
            p.click("#galmore")
            p.wait_for_selector("#more-go")
        hf.delay["/v1/shards"] = 1.5
        for p in (a, b):
            p.evaluate("document.getElementById('more-go').click()")
        for p in (a, b):
            until(p, "!document.getElementById('dlg').open", 60)
        hf.delay.clear()
        look(a)
        a.click(".card")
        a.wait_for_selector("#gallack")  # the other one's, neither was lost
        a.click("#gallack")
        toast(a, "빠진 파일을 채웠습니다")
        assert {"model_a.glb", "model_b.glb"} <= set(a.evaluate(SUMS, None))


# ---------------------------------------------------------------- at the same time
def test_two_devices_at_the_same_time(hf, pair):
    with pair() as (a, b):
        for p, n, r in ((a, "마당", "r-a"), (b, "호수", "r-b")):
            join(p)
            keep(p, n, r)
            p.click("#galup")
            p.wait_for_selector("#up-go")
        a.evaluate("document.getElementById('up-go').click()")
        b.evaluate("document.getElementById('up-go').click()")
        for p in (a, b):
            toast(p, "온라인에도 저장했습니다")
            look(p)
            p.wait_for_selector(".card >> nth=1")
        assert len(hf.names("/list/scans/")) == 2 and len(hf.names("/list/places/")) == 2
        # a form that is open while the other device corrects the same place
        b.click(".card:has-text('마당')")
        b.click("#galedit")
        b.fill("#f-memo", "둘째 기기")
        a.click(".card:has-text('마당')")
        a.click("#galedit")
        a.fill("#f-name", "안마당")
        a.click("#f-save")
        toast(a, "이 기기와 온라인에서 고쳤습니다")
        b.click("#f-save")
        until(b, "document.getElementById('f-other-tab').textContent.includes('안마당')")
        b.click("#f-save")
        toast(b, "온라인에서 고쳤습니다")
        assert len(hf.names("/list/places/")) == 2
        # in the very same moment: both stay until somebody chooses
        look(a)
        a.click(".card:has-text('마당')")
        for p, n in ((a, "가"), (b, "나")):
            p.click("#galedit")
            p.fill("#f-name", n)
            if p is a:
                p.check("#f-net")  # not ticked by itself where online has other words than this device. b has this place only online
        hf.delay["/v1/shards"] = 2  # both have looked before either has written
        for p in (a, b):
            p.evaluate("document.getElementById('f-save').click()")
        for p in (a, b):
            until(p, "!document.getElementById('dlg').open", 40)
        hf.delay.clear()
        assert len(hf.names("/list/places/")) == 3
        look(b)
        b.click(".card:has-text('마당'), .card:has-text('가'), .card:has-text('나')")
        b.wait_for_selector("#galclash")
        assert b.locator("#galclash button").count() == 2
        shot(b, "온라인_동시에고침_책상")
        b.click("#galclash button:has-text('가')")
        toast(b, "정했습니다")
        until(b, "document.getElementById('galname').textContent === '가'")
        assert b.locator("#galclash").count() == 0 and len(hf.names("/list/places/")) == 2


def test_the_same_scan_from_two_devices(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        upload(a)
        join(b)
        b.click(".card")
        b.click("#galkeephere")
        toast(b, "이 기기에도 담았습니다")
        for p in (a,):
            p.click("#galdropnet")
            p.click("#f-yes")
            toast(p, "온라인에서 지웠습니다")
        look(b)
        b.click(".card")
        b.wait_for_selector("#galup")
        # both put it up again at once: one is there in the end, whole
        for p in (a, b):
            p.click("#galup")
            p.wait_for_selector("#up-go")
        hf.delay["/v1/shards"] = 1
        for p in (a, b):
            p.evaluate("document.getElementById('up-go').click()")
        for p in (a, b):
            until(p, "!document.getElementById('dlg').open", 40)
        hf.delay.clear()
        for p in (a, b):
            look(p)
            assert p.locator(".card").count() == 1 and "스캔 1개" in p.inner_text(".card")
        b.click(".card")
        b.click("#galdropnet")
        b.click("#f-yes")
        toast(b, "온라인에서 지웠습니다")
        assert not hf.files  # with everything that belongs to it


# ---------------------------------------------------------------- deleting, and what was said about it
def test_the_question_is_looked_at_once_more(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        upload(a)
        a.evaluate("LiveStore.del('r-1')")  # off the list of records: now only the gallery has it
        join(b)
        b.click(".card")
        # a: "stays online" — meanwhile b takes it away there
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-net")
        assert a.locator("#drop-lost").count() == 0
        b.click("[data-more]")
        b.click("#f-dropnet")
        b.wait_for_selector("#drop-last")  # not on this device: maybe the last one
        b.click("#f-yes")
        toast(b, "온라인에서 지웠습니다")
        a.click("#f-yes")
        a.wait_for_selector("#drop-lost")
        assert "그 사이 없어졌습니다" in a.inner_text("#dlg") and a.evaluate(SCANS) == [[True, True, True]]
        a.click("#dlg >> text=그대로 두기")
        # cannot be looked at: not deleted either
        until(a, "!!document.getElementById('galup')")
        upload(a)
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-net")
        hf.refuse = ("/tree", 503)
        a.click("#f-yes")
        a.wait_for_selector("#drop-lost", timeout=40000)
        assert "온라인에 남는지 확인하지 못했습니다" in a.inner_text("#dlg") and a.is_disabled("#f-yes") and a.evaluate(SCANS) == [[True, True, True]]
        hf.refuse = None
        a.click("#dlg >> text=그대로 두기")
        look(a)
        a.click(".card")
        # online: corrected by the other device while the question is open -> asked again
        a.click("[data-more]")
        a.click("#f-dropnet")
        a.wait_for_selector("#drop-here")
        look(b)
        b.click(".card")
        b.click("[data-more]")
        b.fill("#f-scanmemo", "새 메모")
        b.click("#f-save")
        until(b, "!document.getElementById('dlg').open", 20)
        a.click("#f-yes")
        a.wait_for_selector("#dlg >> text=아직 지우지 않았습니다")
        assert len(hf.names("/list/scans/")) == 1
        # and another tab of this device deletes the copy here: "stays on this device" would not be true any more
        a.evaluate("LiveStore.scans().then((s) => LiveStore.dropScans(s))")
        a.check("#f-sure")  # the new note is not on this device: said, and asked for
        a.click("#f-yes")
        a.wait_for_selector("#drop-last")
        assert len(hf.names("/list/scans/")) == 1
        a.click("#dlg >> text=그대로 두기")
        # a correction that comes too late does not bring a deleted scan back
        b.click("[data-more]")
        b.fill("#f-scanmemo", "zu spät")
        old = hf.on_batch

        def gone(ops):
            if any("/list/scans/" in o["path"] and o["type"] == "addFile" for o in ops):
                with hf.lock:
                    hf.files.clear()

        hf.on_batch = gone
        b.click("#f-save")
        toast(b, "이미 지워졌습니다", 40)
        hf.on_batch = old
        assert not hf.names("/list/")


@pytest.mark.parametrize("first", ["record", "scan"])
@pytest.mark.parametrize("deaf", [True, False])
def test_two_tabs_with_both_questions_open(two, first, deaf):  # noqa: F811
    """What was left of the check of F-005: "stays among the records" and "stays in the gallery", both answered with yes, and the 3D was gone."""
    with two(deaf) as (a, b):
        sample(a)
        put(a, "마당")
        rid = a.evaluate("LiveStore.scans().then((s) => s[0].run)")
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-left")
        b.click("nav [data-go=records]")
        b.click(f"[data-r=edit][data-id={rid}]")
        b.click("[data-act=del]")
        b.wait_for_selector("#dlg >> text=에 남습니다")
        x, y = ((b, "[data-act=y]"), (a, "#f-yes")) if first == "record" else ((a, "#f-yes"), (b, "[data-act=y]"))
        x[0].click(x[1])
        x[0].wait_for_function("!document.getElementById('dlg').open")
        y[0].click(y[1])
        y[0].wait_for_selector("#dlg >> text=아직 지우지 않았습니다")
        assert "되돌릴 수 없습니다" in y[0].inner_text("#dlg") and a.evaluate(COUNT)["records"] == 1 and a.evaluate(COUNT)["files"] == 1
        y[0].click(y[1])  # told the truth now
        y[0].wait_for_function("!document.getElementById('dlg').open")
        assert a.evaluate(COUNT) == {"records": 0, "files": 0, "places": 1, "scans": 0}


def test_two_tabs_place_and_record(two):  # noqa: F811
    with two(True) as (a, b):
        sample(a)
        put(a, "마당")
        rid = a.evaluate("LiveStore.scans().then((s) => s[0].run)")
        a.click("#galdrop")
        a.wait_for_selector("#drop-left")
        b.evaluate(f"LiveStore.del('{rid}')")
        a.click("#f-yes")
        a.wait_for_selector("#dlg >> text=아직 지우지 않았습니다")
        assert a.evaluate(SCANS) == [[True, True, True]] and a.locator("#drop-lost").count() == 1


# ---------------------------------------------------------------- what the independent check of 1878f15 found
ADD = "async (names) => { const s = (await LiveStore.scans())[0], f = { ...(await LiveStore.files(s.run)) }; for (const n of names) f[n] = crypto.getRandomValues(new Uint8Array(60000)).buffer; await LiveStore.putFiles(s.run, f); }"


def only_gallery(p, files=("material.pwm",)):
    p.evaluate(ADD, list(files))
    p.evaluate("LiveStore.del('r-1')")
    p.click("nav [data-go=home]")
    p.click("nav [data-go=gallery]")
    p.wait_for_selector("#galup")


def test_what_would_be_lost_is_named(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        only_gallery(a)
        a.click("#galup")
        a.wait_for_selector("#up-go")
        a.check("#up-noroom")
        a.check("#up-nowhere")
        a.click("#up-go")
        toast(a, "온라인에도 저장했습니다")
        # A: not "stays online" when the material and the place would be gone
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-diff")
        t = a.inner_text("#dlg")
        assert "영구히 사라지는" in t and "material.pwm" in t and "55.605000, 13.003800" in t and a.locator("#drop-net").count() == 0 and a.is_disabled("#f-yes")
        tidy(a)
        shot(a, "온라인_사라지는것_책상")
        # another file comes while the question is open: asked again, with its name
        a.evaluate(ADD, ["model.glb"])
        a.check("#f-sure")
        a.click("#f-yes")
        a.wait_for_selector("#drop-diff >> text=model.glb")
        assert "아직 지우지 않았습니다" in a.inner_text("#dlg") and a.evaluate(SCANS) == [[True, True, True]]
        # first made equal, then deleted. The place was left out on purpose: it goes up only if that is ticked
        a.check("#drop-held")
        a.click("#drop-fix")
        a.wait_for_selector("#drop-net", timeout=60000)
        assert a.evaluate(SCANS) == [[True, True, True]] and len(hf.names("material.pwm")) == 1 and "비교했습니다" in a.inner_text("#dlg")
        whole = a.evaluate(SUMS, None)
        a.click("#f-yes")
        until(a, "!document.getElementById('dlg').open")
        # B: the other device takes it without the material; "stays on this device" would not be true
        join(b)
        b.click(".card")
        b.click("#galkeephere")
        b.uncheck("#keep-room")
        b.click("#keep-go")
        toast(b, "이 기기에도 담았습니다")
        b.click("[data-more]")
        b.click("#f-dropnet")
        b.wait_for_selector("#drop-diff >> text=material.pwm")
        assert b.locator("#drop-here").count() == 0 and b.is_disabled("#f-yes") and "영구히" in b.inner_text("#dlg")
        b.click("#drop-fix")
        b.wait_for_selector("#drop-here", timeout=60000)
        assert hf.names("material.pwm") and b.evaluate(SUMS, None) == whole
        b.click("#f-yes")
        toast(b, "온라인에서 지웠습니다")
        assert b.evaluate(SUMS, None) == whole and b.evaluate("LiveStore.scans().then((s) => s[0].where.lat)") == 55.605


def test_same_name_other_contents_and_the_whole_place(hf, pair):
    with pair(n=1) as (a,):
        join(a)
        keep(a, "마당")
        upload(a)
        only = "LiveStore.del('r-1')"
        a.evaluate(only)
        a.evaluate(ADD, ["model_print.stl"])
        a.click("#galdrop")
        a.wait_for_selector("#drop-diff")
        assert "model_print.stl" in a.inner_text("#drop-diff") and "내용이 다름" in a.inner_text("#drop-diff") and a.locator("#drop-fix").count() == 0
        a.click("#dlg >> text=그대로 두기")
        # the words of the place, when all of the place goes
        a.evaluate("LiveStore.places().then((p) => LiveStore.edit(p[0], { ...p[0], memo: '여기에만 적은 글' }, true))")
        a.click("#galdrop")
        a.wait_for_selector("#drop-diff >> text=여기에만 적은 글")
        a.click("#dlg >> text=그대로 두기")


def test_what_cannot_be_looked_at_is_not_promised(hf, pair):
    with pair(n=1) as (a,):
        join(a)
        keep(a, "마당")
        upload(a)
        a.evaluate("LiveStore.del('r-1')")
        a.context.set_offline(True)
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-net")  # as it was seen last; looked at again at the press
        a.click("#f-yes")
        a.wait_for_selector("#drop-lost", timeout=40000)
        assert "남는지 확인하지 못했습니다" in a.inner_text("#dlg") and a.is_disabled("#f-yes") and a.evaluate(SCANS) == [[True, True, True]]
        a.click("#dlg >> text=그대로 두기")
        a.context.set_offline(False)
        look(a)
        unfold(a)
        a.click("#on-part")  # the token is gone, but this device has been online before
        a.click(".card")
        a.click("[data-more]")
        a.click("#f-drop")
        a.wait_for_selector("#drop-lost")
        assert "남는지 확인하지 못했습니다" in a.inner_text("#drop-lost") and a.is_disabled("#f-yes")


def test_what_this_page_cannot_read_is_left_alone(hf, pair):
    """A later format, or a broken entry: its files are nobody's left-overs."""
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        upload(a)
        entry = hf.names("/list/scans/")[0]
        sid, o = entry.split("/")[3], json.loads(hf.files[entry])
        rev = "0mf000000-" + o["upload"].split("-")[1]
        for k in hf.names("/data/"):
            hf.files[k.replace(o["upload"], rev)] = hf.files.pop(k)
        names = sorted({k.rsplit("/", 1)[1] for k in hf.names("/data/")})
        hf.files[f"{ROOT}/pending/{sid}/{rev}.json"] = json.dumps({"schema": "patchwork-online/1", "kind": "pending", "scan_id": sid, "upload": rev, "files": names}).encode()  # even with the note still there
        hf.when.update({k: "2026-12-01T10:00:00.000Z" for k in hf.files})
        o["upload"] = rev
        for f in o["files"]:
            f["upload"] = rev
        join(b)
        for i, text in enumerate((json.dumps({**o, "schema": "patchwork-online/2"}), "{broken " + rev, json.dumps({**o, "more": "x" * 300000}))):
            other = entry.replace(f"/{sid}/", "/elsewhere/") if i == 1 else entry  # an entry of another scan that speaks of these files
            hf.files.pop(entry, None)
            hf.files[other] = text.encode()
            b.reload()
            b.click("nav [data-go=gallery]")
            until(b, "document.getElementById('galonline') && document.getElementById('galonline').dataset.state === 'on'", 20)
            unfold(b)
            assert b.locator("#on-tidy").count() == 0 and "이 화면이 읽지 못하는 항목 1개" in b.inner_text("#on-strange"), i
            n = len(hf.files)
            if b.locator(".card").count():  # and deleting the place does not take them along
                b.click(".card")
                b.click("#galdropnet")
                b.click("#f-yes")
                until(b, "document.getElementById('toast').textContent.includes('지웠습니다') || !!document.getElementById('on-failed')", 30)
                b.evaluate("document.getElementById('dlg').close()")
            assert len(hf.names("/data/")) == len(names) and len(hf.files) >= n - 1
            hf.files.pop(other)
        # files without any note and without an entry: shown, not offered
        hf.files = {k: v for k, v in hf.files.items() if "/data/" in k}
        look(b)
        assert b.locator("#on-tidy").count() == 0 and f"모르는 파일 {len(names)}개" in b.text_content("#on-strange")


def test_entries_without_their_files_can_go(hf, pair):
    with pair(n=1) as (a,):
        join(a)
        keep(a, "마당")
        upload(a)
        files = dict(hf.files)
        a.evaluate("LiveStore.places().then((p) => LiveStore.dropPlace(p[0].id))")
        hf.files = {k: v for k, v in files.items() if "/data/" not in k}
        look(a)
        unfold(a)
        a.click("#on-hollow")
        a.wait_for_selector("#hollow-list")
        assert "마당" in a.inner_text("#hollow-list") and "위치 있음" in a.inner_text("#hollow-list") and "남은 파일이 없습니다" in a.inner_text("#hollow-list")
        tidy(a)
        shot(a, "온라인_자료없는항목_책상")
        hf.files.update({k: v for k, v in files.items() if k.endswith("model.stl") or k.endswith("map.ply")})  # something is there after all
        a.click("#f-yes")
        a.wait_for_selector("#hollow-list >> text=2개가 남아 있습니다")
        assert hf.names("/list/scans/")
        a.click("#f-yes")
        toast(a, "온라인에서 지웠습니다")
        assert not hf.names("/list/scans/") and not hf.names("/data/")
        # with the place: nothing of the scan stays behind
        hf.files = {k: v for k, v in files.items() if "/data/" not in k}
        look(a)
        a.click(".card")
        a.click("#galdropnet")
        a.wait_for_selector("#dlg >> text=자료가 모자란 항목 1개")
        a.click("#f-yes")
        until(a, "!document.getElementById('dlg').open", 20)
        assert not hf.files


def test_nothing_that_names_the_device_goes_up(hf, pair):
    with pair(n=1) as (a,):
        join(a)
        keep(a, "마당")
        a.evaluate("""async () => { const s = (await LiveStore.scans())[0], f = { ...(await LiveStore.files(s.run)) }; f['numbers.json'] = new TextEncoder().encode(JSON.stringify({ schema: 'live-result/0.1', session_id: '20270102_iphone_001', engine: { commit: 'abc' }, deep: [{ user_agent: 'Mozilla/5.0 (iPhone)', token: 'zz-secret', host: 'x.trycloudflare.com' }], cameras: [1.5] })).buffer; await LiveStore.putFiles(s.run, f); }""")
        t = upload(a)
        blob = b"\n".join(hf.files.values())
        assert not [w for w in ("iphone", "iPhone", "zz-secret", "trycloudflare", "Mozilla", *SECRETS, "HeadlessChrome") if w.encode() in blob]
        n = json.loads(hf.files[hf.names("numbers.json")[0]])
        assert n == {"schema": "live-result/0.1", "engine": {"commit": "abc"}, "deep": [{}], "cameras": [1.5]}
        assert "세션 번호는 빼고" in t and "엔진 버전" in t


HTML = '<div id=ovl style="position:fixed;inset:0;z-index:99">토큰 만료</div><a id=ph href="https://evil.example/t">새 토큰</a><meta http-equiv="refresh" content="0;url=https://evil.example/t"><img src=x onerror="window.hacked=1"><form action="https://evil.example/"><input type=password></form>'


def test_words_of_a_server_stay_words(hf, pair):
    asked = []

    def server(host, path):
        asked.append((host, path))
        if path == "/healthz":
            return {"instance": "i1", "v": "0.3", "ready": True, "needs_key": True}
        if path == "/api/server":
            s = {"preset": HTML, "t2": HTML, "accuracy": HTML, "window": HTML, "stride": HTML, HTML: HTML}
            return {"v": "0.3", "instance": "i1", "state": "ready", "stand_in": False, "method": HTML, "settings": s, "left_s": 500, "price_per_h": 1, "spent_usd": 0, "message": HTML, "limits": {"session_s": 300, "frames": 1500, "note": HTML},
                    "choices": {"preset": {HTML: s, "preview": s}, "refine": [True, False], "compare": [True, False], "mesh": ["off", "print", HTML]}}
        return None

    hf.others = server
    with pair(n=1) as (a,):
        join(a)
        # a link that somebody sent: nothing is asked of that server before a yes, and the page says which server it is
        a.goto(hf.url + "?server=https%3A%2F%2Fnot-mine.trycloudflare.com%2F%23t%3Dabcdefghij")
        a.wait_for_selector("#addr")
        a.wait_for_timeout(800)
        t = a.inner_text("#dlg")
        assert "이 링크가 다른 서버에 연결하려 합니다" in t and "not-mine.trycloudflare.com" in t and "직접 켠 서버가 아니면" in t and asked == [] and a.evaluate("LIVE.engine.real") is not True
        shot(a, "링크로연결_책상")
        a.click("#dlg [data-act=no]")
        a.goto(hf.url + "?server=https%3A%2F%2Fnot-mine.trycloudflare.com%2F%23t%3Dabcdefghij")
        a.click("#dlg [data-act=go]")
        until(a, "LIVE.engine.real && LIVE.engine.server.info", 30)
        for where in ("home", "upload", "capture", "result", "records", "gallery", "home"):
            a.click(f"nav [data-go={where}]")
            a.wait_for_timeout(250)
        # a run with such words everywhere, as it could have been kept by the version before
        a.evaluate("""async (x) => { const o = { kind: 'camera', preset: x, refine: true, compare: true, pace: 'real', seconds: 8, mesh: 'print' }, s = LiveFake.simulate({ ...o, preset: 'preview' }), bad = (v, d = 0) => (typeof v === 'string' ? x : !v || typeof v !== 'object' || v instanceof ArrayBuffer || d > 9 ? v : Array.isArray(v) ? v.map((y) => bad(y, d + 1)) : Object.fromEntries(Object.entries(v).map(([k, y]) => [k, k === 'type' ? y : bad(y, d + 1)])));
          const f = LiveMesh.example('print', false); f['mesh.json'] = new TextEncoder().encode(JSON.stringify(bad(JSON.parse(new TextDecoder().decode(f['mesh.json'])))));
          await LiveStore.put({ id: 'r-bad', at: 1798700000000, name: x, kind: 'camera', opts: o, events: s.events.map((e) => (e.msg ? { t: e.t, msg: bad(e.msg) } : { t: e.t, buf: e.buf })), final: bad(s.final), cost: 0.1, why: x, cut: true, memo: x, real: true, note: x, page: { sent: 5 }, server: { stand_in: false, preset: x, window: x, stride: x, method: x, settings: { preset: x, window: x, stride: x } } }); await LiveStore.putFiles('r-bad', f); }""", HTML)
        a.click("nav [data-go=records]")
        a.click("[data-r=open][data-id=r-bad]")
        a.wait_for_selector("#resbody:not([hidden])")
        a.wait_for_timeout(500)
        a.evaluate("document.getElementById('numbers').open = true")
        a.evaluate("LiveMesh && document.querySelectorAll('#downloads button').length")
        put_from_records(a, "r-bad")
        a.fill("#f-name", "마당")
        a.click("#f-go")
        a.wait_for_selector("#galfiles [data-f=map]")
        a.wait_for_timeout(500)
        assert a.url.startswith(hf.url) and len(a.context.pages) == 1 and a.evaluate("window.hacked") is None
        assert a.evaluate("document.querySelectorAll('#ovl, #ph, main meta, main a[href], dialog a[href], main form[action], main input[type=password], img[src=x]').length") == 0
        assert not [x for x in hf.log if x[0] == "evil.example"]


def test_one_door_for_html(hf, pair):
    for f in APP.glob("*.js"):  # the templates of this page go through paint.js, and nothing else makes HTML out of text
        t = f.read_text()
        assert f.name == "paint.js" or not re.search(r"\.(inner|outer)HTML\s*=[^=]|insertAdjacentHTML|document\.write|createContextualFragment|DOMParser|srcdoc", t), f.name
    with pair(n=1) as (a,):
        assert a.evaluate("LivePaint.plain({ a: ['<b>\"x\" & y</b>'], '<i>': 1, constructor: 2 })") == {"a": ["‹b›″x″ ＆ y‹/b›"], "‹i›": 1}
        a.evaluate("LivePaint.paint(document.getElementById('recent'), '<p class=\"note\" onclick=\"x\" style=\"position:fixed\">a</p><script>window.hacked=1</scr' + 'ipt><iframe></iframe><a href=\"https://x\">l</a>')")
        assert a.evaluate("document.getElementById('recent').innerHTML") == '<p class="note">a</p>'
        assert a.evaluate("(() => { try { document.getElementById('recent').innerHTML = '<b>x</b>'; return 'open'; } catch { return 'shut'; } })()") == "shut"  # the browser refuses any other way
        a.context.pages[0].wait_for_timeout(100)


# ---------------------------------------------------------------- nothing from there is believed
def test_what_comes_from_online_is_checked(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "마당")
        upload(a)
        sp, pp = hf.names("/list/scans/")[0], hf.names("/list/places/")[0]
        scan, place, clean = json.loads(hf.files[sp]), json.loads(hf.files[pp]), dict(hf.files)
        rev = scan["rev"]
        evil = '<img src=x onerror="window.hacked=1">\u202e'

        def fresh(change_scan=None, change_place=None, extra=None):
            hf.files.clear()
            hf.files.update(clean)
            for path, o, f in ((sp, scan, change_scan), (pp, place, change_place)):
                if f:
                    x = json.loads(json.dumps(o))
                    hf.files[path] = f(x) or json.dumps(x).replace("Infinity", "1e999").encode()
            hf.files.update(extra or {})
            b.reload()
            b.click("nav [data-go=gallery]")
            until(b, "document.getElementById('galonline') && ['on', 'error'].includes(document.getElementById('galonline').dataset.state)", 30)
            return b.get_attribute("#galonline", "data-state"), b.locator(".card").count(), b.evaluate("document.getElementById('galonline').textContent")

        join(b)
        broken = {
            "other schema": lambda o: o.update(schema="x"), "other rev": lambda o: o.update(rev="000000000-000000000000"), "other id": lambda o: o["scan"].update(id="zz"), "not JSON": lambda o: b"{", "a list": lambda o: b"[]", "not UTF-8": lambda o: b'{"a": "\xff"}', "empty": lambda o: b" ",
            "path upwards": lambda o: o["files"][0].update(name="../../../x"), "other file": lambda o: o["files"][0].update(name="index.html"), "twice": lambda o: o["files"].append(o["files"][0]), "no stream": lambda o: o.update(files=[f for f in o["files"] if f["name"] != "stream.bin"]),
            "too big": lambda o: o["files"][0].update(size=10**12), "no number": lambda o: o["files"][0].update(size="9"), "below zero": lambda o: o["files"][0].update(size=-1), "no sum": lambda o: o["files"][0].update(sha256="x"), "upload upwards": lambda o: o.update(upload="../x"), "place upwards": lambda o: o.update(place_id="../x"),
            "huge entry": lambda o: json.dumps({**o, "more": "x" * 300000}).encode()}
        for what, f in broken.items():
            state, _, t = fresh(f)
            assert state == "on" and "스캔 0개" in t and "읽지 못하는 항목 1개" in t, (what, t)
        # odd names beside it are not looked at, and a thousand entries are no trouble
        state, n, t = fresh(extra={f"{ROOT}/list/scans/../../x/{rev}.json": b"{}", f"{ROOT}/list/scans/a/<img>.json": b"{}", "other/thing": b"1", f"{ROOT}/data/{scan['scan']['id']}/{scan['upload']}/evil.html": b"<script>"})
        assert (state, n) == ("on", 1) and "스캔 1개" in t
        # words with HTML in them, values of another kind
        state, n, _ = fresh(lambda o: (o["scan"].update(note=evil, name=evil, points=1e99, captured_source="toString", input="__proto__", model="constructor", location={"lat": 1e999, "lon": "x"}), o.update(thumb="javascript:alert(1)", place_name=evil), None)[2],
                            lambda o: (o["place"].update(name=evil, note=evil, tags=[evil, 5, None], address=evil, location={"lat": 55, "lon": 13, "source": "constructor", "taken_utc": evil}), None)[1])
        assert (state, n) == ("on", 1) and evil[:-1] in b.inner_text(".card") and b.locator(".card img").count() == 0
        b.click(".card")
        b.wait_for_selector("#galget:not([hidden])")
        b.click("#galget")
        b.wait_for_selector("#galfiles [data-f=map]")
        b.click("#galedit")
        b.click("#dlg >> text=닫기")
        b.click("[data-more]")
        b.click("#f-dropnet")
        b.click("#dlg >> text=그대로 두기")
        assert b.evaluate("window.hacked") is None and b.locator("img[src=x]").count() == 0
        # a 3D stream that asks for endless memory: sizes and sums right, contents not
        k = [p for p in clean if p.endswith("record.json")][0]
        bad = json.loads(clean[k])
        for e in bad["events"]:
            if "at" in e:
                e["len"] = 2**40
        raw = json.dumps(bad).encode()

        def other(o):
            for x in o["files"]:
                if x["name"] == "record.json":
                    x.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())

        fresh(other, extra={k: raw})
        b.click(".card")
        b.click("#galget")
        refused(b, 30)
        assert b.get_attribute("#on-failed", "data-kind") == "broken"


def test_many_entries_in_pages(hf, pair):
    """The list comes in pages (here 7 a page, really 1000), and only the small files are read for it."""
    hf.page = 7
    with pair(n=1) as (a,):
        join(a)
        keep(a, "마당")
        upload(a)
        sp, pp = hf.names("/list/scans/")[0], hf.names("/list/places/")[0]
        scan, place, files = json.loads(hf.files[sp]), json.loads(hf.files[pp]), dict(hf.files)
        for i in range(60):
            s, q = json.loads(json.dumps(scan)), json.loads(json.dumps(place))
            s["scan"]["id"], s["place_id"], q["place"]["id"], q["place"]["name"] = f"s{i}", f"p{i}", f"p{i}", f"곳 {i}"
            hf.files[f"{ROOT}/list/scans/s{i}/{s['rev']}.json"] = json.dumps(s).encode()
            hf.files[f"{ROOT}/list/places/p{i}/{q['rev']}.json"] = json.dumps(q).encode()
            for k, v in files.items():
                if "/data/" in k:
                    hf.files[k.replace(f"/data/{scan['scan']['id']}/", f"/data/s{i}/")] = v
        hf.log.clear()
        look(a)
        until(a, "document.querySelectorAll('.card').length === 61", 60)
        assert not [x for x in hf.log if "/resolve/" in x[2] and "/data/" in x[2]]
        hf.log.clear()
        look(a)
        assert not [x for x in hf.log if "/resolve/" in x[2]]  # files never change: read once
        a.click("#galonline summary")
        shot(a, "온라인_목록_책상")


# ---------------------------------------------------------------- with a server (test model): what a real record looks like
def test_run_of_a_server_goes_up_and_comes_back(hf, pair, world, tmp_path):  # noqa: F811
    e = Engine(tmp_path / "out", world["truth"], **FULL, origins=(f"https://{F.SITE}",), cert=tmp_path / "c.pem", key=tmp_path / "k.pem")
    url = e.url.replace("http:", "https:")
    try:
        build_static.build(hf.site, (url,))
        hf.host(hf.site)
        with pair() as (a, b):
            a.fill("#join", f"APP_URL={url}/app/#t={KEY}")
            a.click("#joinform button")
            until(a, "LIVE.engine.real && LIVE.engine.server.state === 'on' && LIVE.engine.choices", 30)
            join(a)  # connected to both
            a.click("nav [data-go=home]")
            a.click(".choices [data-kind=video]")
            a.set_input_files("#file", str(world["films"] / "마당.mp4"))
            a.wait_for_selector("#picked .facts")
            a.click("#opts [value=max]")
            a.click("#upgo")
            until(a, "LIVE.A.run && !LIVE.A.run.live", 200)
            until(a, "!document.getElementById('resput').hidden && !document.getElementById('resput').disabled", 30)
            put(a, "진짜 전송")
            whole = a.evaluate(SUMS, None)
            upload(a)
            server = a.evaluate("LiveStore.scans().then((s) => LiveStore.get(s[0].run)).then((r) => ({ ...r.server, result: r.final.result.id }))")
            blob = b"\n".join(hf.files.values())
            assert [(k, f.rsplit("/", 1)[1]) for k in ("session_id", "resume", "result") for f, b_ in hf.files.items() if server.get(k) and server[k].encode() in b_] == [] and server["session_id"] and server["result"] and KEY.encode() not in blob and b"127.0.0.1" not in blob
            join(b)
            b.click(".card")
            b.click("#galkeephere")
            toast(b, "이 기기에도 담았습니다")
            back = b.evaluate(SUMS, None)
            assert back.pop("numbers.json") != whole.pop("numbers.json") and back == whole  # without the number of the session
            b.click("[data-more]")
            b.click("#f-dropnet")
            b.wait_for_selector("#drop-here")  # and still known to be the same
            b.click("#dlg >> text=그대로 두기")
            a.click("[data-more]")
            a.click("#f-dropnet")
            a.wait_for_selector("#drop-here")
            a.click("#dlg >> text=그대로 두기")
            b.wait_for_selector("#galfiles [data-f=all]")
            b.click("#galresult")
            b.wait_for_selector("#resbody:not([hidden])")
        for d in (tmp_path / "out").rglob("*"):
            assert not d.is_file() or b"hf_G" not in d.read_bytes()
    finally:
        e.stop()


# ---------------------------------------------------------------- the re-check of c48ec96: what both sides have differently is never written over without a choice

def entries(h, what):
    return [json.loads(h.files[n]) for n in h.names(f"/list/{what}/")]


def newer_online(a, b):
    """a and b have the same scan; b corrects the words online. a keeps the old ones."""
    join(b)
    b.click(".card")
    b.click("#galkeephere")
    if b.locator("#keep-go").count():
        b.click("#keep-go")
    toast(b, "이 기기에도 담았습니다")
    b.click("#galedit")
    b.fill("#f-name", "NEW name")
    b.fill("#f-tags", "new-tag, second")
    b.fill("#f-memo", "NEW place memo")
    b.click("#f-save")
    toast(b, "이 기기와 온라인에서 고쳤습니다")
    b.click("[data-more]")
    b.fill("#f-scanmemo", "NEW note from iPhone")
    b.click("#f-save")
    until(b, "!document.getElementById('dlg').open", 30)
    look(a)
    a.click(".card")
    a.wait_for_selector("#galfiles [data-f=stl]")


def clash(p, name, v):
    p.check(f"[data-clash$=':{name}'] input[value={v}]")


def test_newer_words_online_are_not_written_over(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "OLD name")
        upload(a)
        a.evaluate("LiveStore.del('r-1')")  # only the gallery has it
        newer_online(a, b)
        a.evaluate(ADD, ["material.pwm"])
        place, scan = entries(hf, "places"), entries(hf, "scans")
        a.click("#galdrop")
        a.wait_for_selector("#drop-diff")
        t = a.inner_text("#drop-diff")
        for w in ("OLD name", "NEW name", "장소 메모", "NEW place memo", "NEW note from iPhone", "첫 메모", "material.pwm"):
            assert w in t, (w, t)  # not the tags: this device has none, nothing of them would be lost here
        assert a.locator("#drop-diff input[type=radio]:checked").count() == 0 and a.is_disabled("#f-yes")
        tidy(a)
        shot(a, "지우기_양쪽이다름_책상")
        # nothing chosen: only the file, which online does not have, goes up. Every word online stays as it was
        a.click("#drop-fix")
        a.wait_for_selector("#dlg >> text=고르지 않은 3개는 그대로입니다", timeout=60000)
        assert entries(hf, "places") == place and [e["scan"] for e in entries(hf, "scans")] == [e["scan"] for e in scan] and len(hf.names("material.pwm")) == 1
        assert a.is_disabled("#drop-fix") and "맞출 것을 고르세요" in a.inner_text("#drop-fix")
        # one chosen from each side; the third is left open
        clash(a, "name", "net")
        a.check("[data-clash='place:memo'] input[value=here]")
        a.click("#drop-fix")
        a.wait_for_selector("#dlg >> text=2개를 맞췄습니다. 고르지 않은 1개는 그대로입니다", timeout=60000)
        e = entries(hf, "places")
        assert len(e) == 1 and (e[0]["place"]["name"], e[0]["place"]["note"], sorted(e[0]["place"]["tags"])) == ("NEW name", "장소 메모", ["new-tag", "second"])  # the tags nobody was asked about are still there
        assert entries(hf, "scans")[0]["scan"]["note"] == "NEW note from iPhone" and a.evaluate("LiveStore.places().then((p) => p[0].name)") == "NEW name"
        a.check("#drop-diff input[value=net]")
        a.click("#drop-fix")
        a.wait_for_selector("#drop-net", timeout=60000)  # all the same now
        assert "비교했습니다" in a.inner_text("#dlg") and a.locator("#drop-diff").count() == 0


def test_tags_on_both_sides_and_another_device_in_between(hf, pair):
    with pair() as (a, b):
        join(a)
        keep(a, "OLD name")
        a.evaluate("LiveStore.places().then((p) => LiveStore.edit(p[0], { ...p[0], tags: ['mine'] }, true))")
        upload(a)
        a.evaluate("LiveStore.del('r-1')")
        newer_online(a, b)
        # the form says what would be written over, and does not do it unless asked
        a.click("#galedit")
        a.wait_for_selector("#f-unlike")
        assert all(w in a.inner_text("#f-unlike") for w in ("NEW name", "NEW place memo", "new-tag, second")) and not a.is_checked("#f-net")
        a.click("#dlg >> text=닫기")
        a.click("[data-more]")
        assert "NEW note from iPhone" in a.inner_text("#f-unlike") and not a.is_checked("#f-net")
        a.click("#dlg >> text=닫기")
        a.click("#galdrop")
        a.wait_for_selector("[data-clash='place:tags']")
        assert "mine" in a.inner_text("[data-clash='place:tags']") and "new-tag, second" in a.inner_text("[data-clash='place:tags']")
        a.check("[data-clash='place:tags'] input[value=here]")
        # meanwhile the other device corrects the place once more: the choice was about something else
        b.click("#galedit")
        b.fill("#f-memo", "NEWEST place memo")
        b.click("#f-save")
        until(b, "!document.getElementById('dlg').open", 30)
        a.click("#drop-fix")
        a.wait_for_selector("#dlg >> text=그 사이 달라진 것이 있어", timeout=60000)
        e = entries(hf, "places")[0]["place"]
        assert e["note"] == "NEWEST place memo" and sorted(e["tags"]) == ["new-tag", "second"] and "NEWEST place memo" in a.inner_text("#drop-diff")
        a.check("[data-clash='place:tags'] input[value=here]")
        a.click("#drop-fix")
        a.wait_for_selector("#dlg >> text=1개를 맞췄습니다", timeout=60000)
        e = entries(hf, "places")[0]["place"]
        assert e["tags"] == ["mine"] and e["note"] == "NEWEST place memo" and e["name"] == "NEW name"


def test_receiving_first_says_only_what_it_did(hf, pair):
    with pair(PHONE) as (a, b):
        join(a)
        keep(a, "OLD name")
        upload(a)
        newer_online(a, b)
        a.click("[data-more]")
        a.click("#f-dropnet")
        a.wait_for_selector("[data-clash$=':memo']")
        assert a.is_disabled("#drop-fix") and a.is_disabled("#f-yes") and "첫 메모" in a.inner_text("#drop-diff") and "NEW note from iPhone" in a.inner_text("#drop-diff")
        tidy(a)
        shot(a, "지우기_양쪽이다름_폰")
        clash(a, "memo", "net")
        a.click("#drop-fix")
        a.wait_for_selector("#drop-here", timeout=60000)
        assert "1개를 맞췄습니다" in a.inner_text("#dlg") and a.evaluate("LiveStore.scans().then((s) => s[0].memo)") == "NEW note from iPhone" and entries(hf, "scans")[0]["scan"]["note"] == "NEW note from iPhone"


def test_a_place_left_out_stays_out(hf, pair):
    with pair(n=1) as (a,):
        join(a)
        keep(a, "마당")
        upload(a, nowhere=True)
        a.evaluate("LiveStore.del('r-1')")
        a.evaluate(ADD, ["material.pwm"])
        blob = lambda: b"".join(hf.files[n] for n in hf.names("/list/"))  # noqa: E731
        a.click("#galdrop")
        a.wait_for_selector("#drop-diff")
        t = a.inner_text("#drop-diff")
        assert "55.605000, 13.003800" in t and "온라인에는 일부러 빼고 올린 것" in t and not a.is_checked("#drop-held")
        a.click("#drop-fix")
        a.wait_for_selector("#dlg >> text=빼고 올렸던 위치는 그대로 뺐습니다", timeout=60000)
        assert hf.names("material.pwm") and b"55.605" not in blob() and "시청 앞".encode() not in blob() and all(e["location_left_out"] for w in ("places", "scans") for e in entries(hf, w))
        assert a.is_disabled("#f-yes")  # and it is still said that the place would be gone
        a.check("#drop-held")
        a.click("#drop-fix")
        a.wait_for_selector("#drop-net", timeout=60000)
        assert entries(hf, "scans")[0]["scan"]["location"]["lat"] == 55.605 and entries(hf, "places")[0]["place"]["address"] == "시청 앞 비밀"


def test_the_browser_has_nothing_to_complain_about(hf, pair):
    """Every word of the console on the way through the page, nothing left out: no refusal by the content policy or by Trusted Types, no file of the folder missing."""
    with pair(n=1) as (a,):
        said, answers = [], []
        a.on("console", lambda m: said.append((m.type, m.text, m.location.get("url", ""))) if m.type in ("error", "warning") and "GPU stall due to ReadPixels" not in m.text else None)
        a.on("response", lambda r: answers.append((r.status, r.url)))
        a.goto(hf.url)
        a.wait_for_selector("#app", state="visible")
        join(a)
        keep(a, "마당")
        upload(a)
        for where in ("home", "upload", "capture", "result", "records", "gallery"):
            a.click(f"nav [data-go={where}]")
            a.wait_for_timeout(200)
        a.click("nav [data-go=records]")
        a.click("[data-r=open]")
        a.wait_for_selector("#downloads [data-d=stl]")
        for b_ in a.locator("#modelbar button").all():
            b_.click()
            a.wait_for_timeout(300)
        a.click("#numbers summary")
        a.click("nav [data-go=gallery]")
        a.wait_for_selector("#galfiles [data-f=stl]")
        a.click("#galdrop")
        a.wait_for_selector("#f-yes")
        a.click("#dlg >> text=그대로 두기")
        a.click("nav [data-go=home]")
        a.click("[data-s=tour]")
        a.wait_for_timeout(300)
        new = "https://cas-server-direct.xethub.hf.co/v1/chunks/"  # "is this piece there already?": 404 is the service's way to say no, and the browser writes a line for each
        assert [x for x in answers if x[0] >= 400 and not x[1].startswith(new)] == []
        assert [x for x in said if not (x[1].startswith("Failed to load resource") and x[2].startswith(new))] == []


# ---------------------------------------------------------------- the draft, and the folder for the static host
def test_the_draft_has_a_stand_in(page_file):  # noqa: F811
    for size, name in ((PHONE, "폰"), (DESK, "책상")):
        with opened(page_file.as_uri(), size) as p:
            p.click("nav [data-go=gallery]")
            p.wait_for_selector(".card >> nth=1")
            p.click("#on-join")
            assert "진짜 저장소에 연결하지 않습니다" in p.inner_text("#dlg") and p.locator("#dlg input").count() == 0
            p.click("#on-go")
            p.wait_for_selector(".card:has-text('다른 기기에서 올린')")
            tidy(p)
            shot(p, f"시안_온라인목록_{name}")
            p.click("[data-place=ex-net]")
            p.click("#galget")
            p.wait_for_selector("#galfiles [data-f=stl]")
            p.click("#galkeephere")
            p.wait_for_selector("#galkeep [data-w=both]")
            p.click("#galback")
            p.click("[data-place=ex-yard]")
            p.wait_for_selector("#galup")
            p.click("#galup")
            p.click("#up-go")
            p.wait_for_selector("#galkeep [data-w=both]")
            tidy(p)
            shot(p, f"시안_둘다_{name}")
            p.click("[data-more]")
            p.click("#f-dropnet")
            p.click("#f-yes")
            p.wait_for_selector("#galkeep [data-w=here]")
            for k, word in (("net-token", "만료"), ("net-offline", "인터넷"), ("net-rights", "보기만"), ("net-ok", "연결됨")):
                p.click("#fake")
                p.click(f"[data-k={k}]")
                p.wait_for_function(f"document.getElementById('galonline') && document.getElementById('galonline').textContent.includes('{word}')")


def test_static_folder_has_the_library(tmp_path):
    names = build_static.build(tmp_path / "s")
    b = (tmp_path / "s" / "hf-hub.js").read_bytes()
    assert {"hf-hub.js", "hf-hub.LICENSES.txt", "online.js"} <= set(names) and hashlib.sha256(b).hexdigest() == (APP / "vendor" / "hf-hub.sha256").read_text().split()[0]
    page, h = (tmp_path / "s" / "index.html").read_text(), (tmp_path / "s" / "_headers").read_text()
    assert f'name="live-bucket" content="{F.BUCKET}"' in page and "hf-hub.js" not in page  # only loaded for an upload
    assert "script-src 'self' 'wasm-unsafe-eval';" in h and "'unsafe-eval'" not in h and "amazonaws" not in h and " https: " not in h
    assert not re.search(r"(src|href)=\"https?:", page)
    build_static.build(tmp_path / "t", bucket="")
    h = (tmp_path / "t" / "_headers").read_text()
    assert "huggingface" not in h and "wasm" not in h and not (tmp_path / "t" / "hf-hub.js").exists()
    for bad in ('a/b"><script>', "a", "a/b/c"):
        with pytest.raises(ValueError):
            build_static.build(tmp_path / "u", bucket=bad)
