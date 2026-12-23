"""L-008: where the server's time goes, and the switches that shorten it. Everything with the synthetic stand-in on the CPU: the
wrapper's speed switches themselves are tested in ``recon/eval/tests/test_l008_accel.py``."""

from __future__ import annotations

import json

import numpy as np
import pytest

from live import breakdown, lat_grid, lat_page
from live.controls import from_preset, settings
from live.net import protocol as P
from live.net.replay import replay, settings_from_dict
from live.net.timing import ClockSync, LatencyLog
from live.preview import PREVIEW_INDEX, SLACK_S
from live.publish import Publisher, map_snapshot
from live.run import run
from live.telemetry import coverage_cells
from live.tests.test_gpu_stage import STUBS, SYN_HASH, SYN_HASH2, _entry, _state, _steps
from live.tests.test_net_e2e import run_phone


def go(synth, out, **kw):
    kw = {"runner": "inproc", "batch": False, "page": False, "warm_start": 3, **kw}
    return run(synth["session"], "SYN-PTS", out, "preview", truth=synth["truth"], **kw)


@pytest.fixture(scope="module")
def plain(synth, tmp_path_factory):
    return go(synth, tmp_path_factory.mktemp("l008") / "plain", kf_interval_s=0.5)


# ------------------------------------------------------------------ settings
def test_defaults_are_off_and_old_records_still_load():
    w = from_preset("preview").window
    assert (w.preview, w.accel, w.window, w.stride) == (0, "", 10, 5)
    d = json.loads(json.dumps(from_preset("preview", warm_start=3).as_dict()))
    for k in ("preview", "preview_anchors", "preview_every", "accel"):
        d["window"].pop(k)  # a session recorded before L-008
    assert settings_from_dict(d) == from_preset("preview", warm_start=3)
    assert from_preset("preview", accel="direct+prep").window.accel == "prep+direct"
    k = from_preset("preview", kf_interval_s=0.5).keyframes
    assert k.min_dt_s == k.max_dt_s == 0.45 and k.img_diff == from_preset("preview").keyframes.img_diff
    for bad in ({"preview": 2}, {"preview": 11}, {"preview": 4, "preview_anchors": 0}, {"accel": "turbo"}, {"kf_interval_s": 60}):
        with pytest.raises(ValueError):
            settings(window=10, stride=5, **bad)


def test_coverage_count_is_unchanged():
    rng = np.random.default_rng(0)
    for P_, c in ((rng.normal(0, 5, (5000, 3)), 0.3), (rng.normal(0, 1e6, (500, 3)), 1e-3), (np.zeros((3, 3)), 1.0)):
        assert coverage_cells(P_, c) == len(np.unique(np.floor(P_ / c).astype(np.int64), axis=0))


# ------------------------------------------------------------------ breakdown
def test_parts_add_up_to_the_latency(plain):
    r, st = plain["result"], plain["state"]
    b = r["server_breakdown"]
    assert b["left_out"] == 1 and st.windows[-1]["flush"] and not any("flush" in w for w in st.windows[:-1])
    for w in st.windows[:-1]:
        t = w["telemetry"]
        assert abs(t["queue_wait_s"] + sum(breakdown.compute_parts(t["stages_s"]).values()) - t["latency_s"]) < 1e-9
        assert len(w["fill_wait_s"]) == len(w["new_frames"]) and w["fill_wait_s"][-1] == 0 and w["publish"]["bytes"] > 0 and w["book_s"] > 0
    assert st.windows[1]["fill_wait_s"] == [2.0, 1.5, 1.0, 0.5, 0.0]
    n = b["newest_frame"]
    assert abs(sum(n[k]["mean"] for k in breakdown.PARTS) - n["server"]["mean"]) < 1e-9
    assert n["server"]["mean"] > np.mean([w["telemetry"]["latency_s"] for w in st.windows[:-1]])  # + bookkeeping and publish
    assert abs(b["all_keyframes"]["fill_wait"]["mean"] - np.mean([f for w in st.windows[:-1] for f in w["fill_wait_s"]])) < 1e-9
    assert b["first_points"]["newest_frame"]["median"] == pytest.approx(n["server"]["median"]) and b["previews"] is None


def test_infer_split_reaches_the_result(synth, tmp_path, monkeypatch):
    from recon.eval.methods.synthetic import SyntheticMethod

    real, seen = SyntheticMethod.run, []

    def fake(self, *a, **k):
        import os

        seen.append(os.environ.get("PW_MA_ACCEL"))
        assert os.environ["PW_INFER_SPLIT"] == "1"
        o = real(self, *a, **k)
        o.extra["infer_split_s"] = {"forward": 0.001, "mask": 0.002}
        return o

    monkeypatch.setattr(SyntheticMethod, "run", fake)
    r = go(synth, tmp_path, accel="fast", batch=True)["result"]
    assert seen[:-1] == ["prep+mask_gpu+direct"] * (len(seen) - 1) and seen[-1] == ""  # the batch call is always the plain model
    s = r["server_breakdown"]["infer_split"]
    assert s["forward"]["median"] == 0.001 and s["mask"]["median"] == 0.002 and s["rest"]["median"] > 0
    import os

    assert "PW_MA_ACCEL" not in os.environ and "PW_INFER_SPLIT" not in os.environ


def test_network_log_splits_the_server_legs():
    log = LatencyLog(ClockSync())
    log.clock.add(0, 0, 0, 0)
    for seq, t in ((0, 100), (1, 600), (2, 1100)):
        log.frame(seq, t - 20, t - 10, t, 1000)
    parts = breakdown.compute_parts({"stage": 0.01, "preprocess": 0.09, "infer": 1.0, "postprocess": 0.05, "overhead": 0.05, "align": 0.02, "map": 0.18, "keyframe": 9}, keyframe=False)
    log.update(0, [0, 1], 700, 2200, parts, build_s=0.01)  # call starts 100 ms after frame 1, ends after 1.5 s: 0.1 s of it is bookkeeping
    log.sent(1, 0, 2260, 10, 200, encode_s=0.02)
    log.shown(1, 2300, 2310)
    log.update(1, [2], 5000, 6000, parts, due=4000)  # end of the stream: complete at 4000 only
    a, b, c = log.rows()
    want = {"fill_wait": 500, "queue_wait": 100, "preprocess": 100, "infer": 1000, "postprocess": 100, "map": 200, "other": 100, "publish": 30, "send_wait": 30}
    assert a["server_parts_ms"] == pytest.approx(want) and b["server_parts_ms"] == pytest.approx({**want, "fill_wait": 0})
    for r in (a, b):
        assert sum(r["server_parts_ms"].values()) == pytest.approx(sum(r["legs_ms"][k] for k in ("server_wait", "server_process", "server_send_wait")))
    assert c["server_parts_ms"]["fill_wait"] == 2900 and c["server_parts_ms"]["queue_wait"] == 1000
    r = log.result()
    assert r["server_breakdown"]["newest_frame"]["server"]["median"] == pytest.approx(1.66) and "first_seen_ms" not in r


# ------------------------------------------------------------------ preview
def test_preview_changes_no_confirmed_result(synth, plain, tmp_path):
    for k, (extra, model) in enumerate((({"preview": 4}, 1.0), ({"preview": 3, "preview_anchors": 1, "preview_every": 2}, 0.6), ({"preview": 4, "align": "points"}, 1.0))):
        base = plain if "align" not in extra else go(synth, tmp_path / "b", kf_interval_s=0.5, align="points")
        r = go(synth, tmp_path / str(k), kf_interval_s=0.5, t1_model_s=model, **extra)
        st = r["state"]
        assert r["result"]["determinism"]["digest"] == base["result"]["determinism"]["digest"]
        ok = [p for p in st.previews if p["status"] == "OK"]
        assert ok == st.previews and len(ok) >= 3 and all(p["n_points"] > 50 for p in ok) and st.provisional == {}
        for p in ok:
            assert len(p["frame_ids"]) == len(p["new_frames"]) + st.settings.window.preview_anchors <= extra["preview"]
            assert p["publish"]["bytes"] > 0 and p["queue_wait_s"] >= -1e-9 and p["latency_s"] >= p["compute_s"] - 1e-9
        b = r["result"]["server_breakdown"]
        assert b["first_points"]["all_keyframes"]["mean"] < b["all_keyframes"]["server"]["mean"] and b["previews"]
        q = r["result"]["preview_quality"]
        assert q["n_failed"] == 0 and 0 < q["centre_jump_median_pct_scene"] < 3 and q["trajectory_first_shown"]["ate_pct"] < 1.0


def test_preview_does_not_starve_the_windows(synth, tmp_path):
    """0.5 s keyframes, a window every 2.5 s. At 2.0 s per window there is hardly room; at 1.0 s there is."""
    late = lambda r: max(u["t2_delay_s"] for u in r["state"].telemetry.updates)  # noqa: E731
    slow = go(synth, tmp_path / "s", kf_interval_s=0.5, preview=4, t1_model_s=2.0)
    fast = go(synth, tmp_path / "f", kf_interval_s=0.5, preview=4, t1_model_s=1.0)
    assert len(slow["state"].previews) < len(fast["state"].previews) and late(slow) <= SLACK_S + 1e-9 and late(fast) <= SLACK_S + 1e-9
    none = go(synth, tmp_path / "n", kf_interval_s=0.5, preview=4, t1_model_s=2.5)  # no idle time at all
    assert late(none) <= SLACK_S + 1e-9
    # no preview while a window is due, none overlaps a window on the lane
    for r in (slow, fast):
        spans = sorted([(u["start_v"], u["ready_v"]) for u in r["state"].telemetry.updates] + [(p["start_v"], p["ready_v"]) for p in r["state"].previews])
        assert all(b[0] >= a[1] - 1e-9 for a, b in zip(spans, spans[1:]))


def test_failed_preview_and_failed_window(synth, plain, tmp_path, monkeypatch):
    from live.window import WindowCaller

    real, n = WindowCaller.call, [0]

    def call(self, frames, index):
        if PREVIEW_INDEX <= index < 200_000:
            n[0] += 1
            if n[0] == 2:
                return self._failed(index, "OOM", "made up")
        return real(self, frames, index)

    monkeypatch.setattr(WindowCaller, "call", call)
    r = go(synth, tmp_path, kf_interval_s=0.5, preview=4, t1_model_s=1.0)
    st = r["state"]
    assert [p["status"] for p in st.previews].count("OOM") == 1 and r["result"]["failures"] == 0
    assert r["result"]["determinism"]["digest"] == plain["result"]["determinism"]["digest"]
    assert st.previews[1]["new_frames"][-1] in st.glob_c2w  # its window still took the keyframe


def test_preview_beside_t2_and_with_drop(synth, tmp_path):
    from live.schedule import SegmentSettings

    a = go(synth, tmp_path / "a", kf_interval_s=0.5, t1_model_s=1.0, segments=SegmentSettings(keyframes=8), t2_backend="stub")
    b = go(synth, tmp_path / "b", kf_interval_s=0.5, t1_model_s=1.0, segments=SegmentSettings(keyframes=8), t2_backend="stub", preview=4)
    assert a["result"]["determinism"]["digest"] == b["result"]["determinism"]["digest"] and b["state"].previews
    assert all(s.ready is not None for s in b["state"].scheduler.segments)
    c = go(synth, tmp_path / "c", stride=2, window=10, kf_interval_s=0.5, t1_model_s=2.0, late_policy="drop", preview=4)["state"]
    assert c.late["n_keyframes_dropped"] > 0 and max(u["queue_wait_s"] for u in c.telemetry.updates[:-1]) <= 2.0


# ------------------------------------------------------------------ messages
def test_only_changes_are_sent_and_compact_is_smaller(plain):
    st = plain["state"]
    pubs = [w["publish"] for w in st.windows]
    assert pubs[-1]["points"] < 0.7 * pubs[-1]["points_shown"]  # a difference, not the whole map
    snap = map_snapshot(st, len(st.windows) - 1)
    for cap in (40_000, 700):
        size = {}
        for fmt in ("full", "compact"):
            e, m = P.DeltaEncoder(cap, fmt), P.MapMirror()
            done, size[fmt] = False, 0
            while not done:
                h, payload, done = e.encode(snap)
                m.apply(h, payload)
                size[fmt] += len(payload)
            assert sorted(m.pts) == list(range(len(snap.keys)))
            got = np.array([m.pts[i][0] for i in range(len(snap.keys))])
            assert np.abs(got - snap.points).max() < np.ptp(snap.points, 0).max() / 60_000  # half a step of 65,535
        assert size["compact"] == 9 * len(snap.keys) and size["full"] == 14 * len(snap.keys)


def test_compact_changes_removals_and_colours():
    rng = np.random.default_rng(0)
    full, small, a, b = P.DeltaEncoder(50, "full"), P.DeltaEncoder(50, "compact"), P.MapMirror(), P.MapMirror()
    keys = np.arange(60)
    pts, col, conf = rng.random((60, 3)), rng.integers(0, 256, (60, 3)).astype(np.uint8), rng.random(60)
    for k in range(4):
        sel = np.sort(rng.choice(60, 40 + 5 * k, replace=False))
        pts = pts + (rng.random((60, 1)) < 0.3) * 0.2
        s = P.MapSnapshot(k, keys[sel], pts[sel], col[sel], conf[sel], 0.1, {}, {"newest_frame": k}, 0.0)
        for e, m in ((full, a), (small, b)):
            done = False
            while not done:
                h, payload, done = e.encode(s)
                m.apply(h, payload)
        assert a.pts.keys() == b.pts.keys() and len(b.pts) == len(sel)
        assert all(np.allclose(a.pts[i][0], b.pts[i][0]) and np.abs(a.pts[i][1].astype(int) - b.pts[i][1]).max() <= 8 for i in a.pts)
    with pytest.raises(P.ProtocolError):
        P.decode_points(h, payload + b"x")


def test_preview_message_round_trip_and_replacement():
    rng = np.random.default_rng(0)
    T = np.eye(4)
    layer = {f: {"points": rng.random((n, 3)), "colors": rng.integers(0, 256, (n, 3)).astype(np.uint8), "conf": rng.random(n), "c2w": T} for f, n in ((7, 30), (9, 11))}
    h, payload = P.encode_preview(layer)
    d = P.decode_preview(json.loads(json.dumps(h)), payload)
    assert h["state"] == "provisional" and [len(d[f]["points"]) for f in (7, 9)] == [30, 11] and len(payload) == 410
    assert np.abs(d[7]["points"] - layer[7]["points"]).max() < 1e-4 and (d[9]["colors"] == layer[9]["colors"]).all()
    assert P.encode_preview(layer, 20)[0]["n"] <= 21 and P.encode_preview({})[0]["n"] == 0
    m = P.MapMirror()
    m.apply_preview(h, payload)
    empty = P.encode_points(np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0), np.zeros(0), np.zeros(0))
    msg = lambda newest, more: ({**empty[0], "reset": False, "more": more, "cams": [], "tracking": {"newest_frame": newest}}, empty[1])  # noqa: E731
    m.apply(*msg(8, True))
    assert set(m.provisional) == {7, 9}
    m.apply(*msg(8, False))
    assert set(m.provisional) == {9}  # frame 7 is confirmed, frame 9 still waits
    p = Publisher(fmt="compact")
    assert p.preview(layer)["points"] == 41
    with pytest.raises(P.ProtocolError):
        P.decode_preview(h, payload[:-1])


# ------------------------------------------------------------------ network
def test_phone_gets_previews_before_the_window(synth, tmp_path):
    cfg = from_preset("preview", warm_start=3, preview=4, kf_interval_s=0.5)
    res, ph, rep, _ = run_phone(synth, tmp_path, server_kw={"settings": cfg, "send_format": "compact"}, draw_ms=5)
    lat = res["latency"]
    assert res["error"] is None and len(rep["previews"]) >= 3 and lat["previews"]["n_shown"] >= 3 and not ph.map.provisional
    assert lat["first_seen_ms"]["all_keyframes"]["median"] < lat["total_ms"]["median"]
    assert rep["final"]["first_seen_ms"]["newest_frame"]["n"] >= 3
    rows = [r for r in lat["frames"] if r["total_ms"] is not None]
    assert all(abs(sum(r["server_parts_ms"].values()) - sum(r["legs_ms"][k] for k in ("server_wait", "server_process", "server_send_wait"))) < 1e-6 for r in rows)
    assert all(v > -1.0 for r in rows for v in r["server_parts_ms"].values()), [r["server_parts_ms"] for r in rows]
    n = lat["server_breakdown"]["newest_frame"]
    assert set(n) == {*breakdown.PARTS, "server"} == set(res_replay_keys(synth, tmp_path))
    assert res["preview_quality"]["n_failed"] == 0 and not [e for e in res["events"] if e["event"] == "preview_failed"]
    r = replay(res["session_dir"])
    assert r["same"]
    json.dumps(res)


def res_replay_keys(synth, tmp_path):
    return go(synth, tmp_path / "r", max_frames=24)["result"]["server_breakdown"]["newest_frame"]


def test_drop_policy_starts_in_a_pause(synth, tmp_path):
    """Keyframes that piled up during a call start the next one at once, not when another frame arrives."""
    from live.window import WindowCaller

    real = WindowCaller.call

    def slow(self, frames, index):
        import time

        time.sleep(0.8)
        return real(self, frames, index)

    mp = pytest.MonkeyPatch()
    mp.setattr(WindowCaller, "call", slow)
    try:
        cfg = from_preset("preview", warm_start=3, window=6, stride=1, kf_interval_s=0.5, late_policy="drop")
        res, _, rep, _ = run_phone(synth, tmp_path, server_kw={"settings": cfg}, limit=30)
    finally:
        mp.undo()
    q = res["latency"]["server_breakdown"]["newest_frame"]["queue_wait"]
    assert res["error"] is None and len(res["windows"]) >= 5 and q["median"] < 0.65, q


# ------------------------------------------------------------------ comparison
def test_grid_points():
    p = lat_grid.parse_points("10:5,8:4:420+fast+pv4.1+drop+compact+cap5000")
    assert p[0]["kw"] == {"window": 10, "stride": 5, "input_long_side": 0} and p[1]["folder"] == "8_4_420_fast_pv4_1_drop_compact_cap5000"
    assert p[1]["kw"] == {"window": 8, "stride": 4, "input_long_side": 420, "preview": 4, "preview_anchors": 1, "late_policy": "drop", "send_format": "compact",
                          "send_max_points": 5000, "accel": "prep+mask_gpu+direct"}
    for bad in ("", "10", "10:10", "10:5+turbo", "10:5,10:5", "10:5+pv12", "10:5+cap0", "10:5+fast+mask_threads"):
        with pytest.raises(ValueError):
            lat_grid.parse_points(bad)


def _scene(name, server, ratio, state="yes", **kw):
    r = {"point": name, "server_newest_s": server, "first_points_newest_s": server, "ate_ratio_base": ratio, "keep_up_state": state, "parts": {}, "failures": 0, **kw}
    return r


def test_targets_are_judged_on_the_mean_of_all_scenes():
    mk = lambda *rows: {"points_asked": [r["point"] for r in rows], "rows": list(rows)}  # noqa: E731
    good = [r for r in lat_page.combine([mk(_scene("a", 1.0, 1.1), _scene("b", 1.0, 1.0), _scene("c", 1.0, 1.0, "behind"), _scene("c+drop", 1.0, 1.0, "behind"), _scene("d", 1.0, 1.0)),
                                         mk(_scene("a", 1.3, 1.25), _scene("b", 1.6, 1.0), _scene("c", 1.0, 1.0), _scene("c+drop", 1.0, 1.0), {"point": "d", "error": "x"})]) if r["meets_both"]]
    assert [r["point"] for r in good] == ["a", "c+drop"]  # b: 1.3 s on average, c: a growing queue, d: one scene failed


def test_live_stage_with_the_latency_grid(tmp_path):
    env = {"STAGE": "live", "SCENES": f"{SYN_HASH},{SYN_HASH2}", "LIVE_RUNS": "main", "LIVE_RUNS_MORE": "", "LIVE_GRID": "", "LIVE_PREVIEW": "4", "LIVE_ACCEL": "safe",
           "LIVE_LAT_GRID": "10:5,8:2+fast+pv3", "LIVE_LAT_FIRST": "6:3+drop+compact", "LIVE_LAT_CURVE": "3,4"}
    p = _entry(tmp_path, env, stubs=STUBS + 'do_upload() { write_status "$1"; echo "$1" >> "$PW_HOME/uploads.txt"; }\n')
    assert p.returncode == 0, (p.stdout[-4000:], p.stderr[-2000:])
    st = _steps(tmp_path)
    assert [s for s in st if s.startswith("live_")] == ["live_weights", "live_probe", "live_ffffffff_main", "live_lat_ffffffff", "live_lat_aaaaaaaa", "live_summary"]
    assert (tmp_path / "home" / "uploads.txt").read_text().split() == ["running:after_live_ffffffff_main", "running:after_live_lat_ffffffff", "running:after_live_lat_aaaaaaaa", "ok"]
    run_, live = tmp_path / "home" / "run", tmp_path / "home" / "run" / "reports" / "live"
    main = json.loads((live / "ffffffff" / "main" / "live_run.json").read_text())
    assert main["settings"]["window"]["preview"] == 4 and main["settings"]["window"]["accel"] == "prep+mask_threads" and main["resident"]["accel_warmup"]["total_s"] > 0
    assert "서버 구간 분해" in (live / "ffffffff" / "main" / "timeline.html").read_text(encoding="utf-8")
    d = json.loads((live / "lat_compare.json").read_text(encoding="utf-8"))
    assert [(r["point"], r["n_scenes"]) for r in d["settings"]] == [("10:5", "2/2"), ("8:2+fast+pv3", "2/2"), ("6:3+drop+compact", "1/1")]
    first = d["scenes"][0]
    assert first["scene"] == "ffffffff" and [c["n"] for c in first["curve"]] == [3, 4] * 5 and all(c["infer_s"] > 0 and not c["error"] for c in first["curve"])
    assert first["rows"][0]["ate_ratio_base"] == 1.0 and first["rows"][0]["keyframe_interval_s"] == pytest.approx(0.5, abs=0.05) and first["rows"][1]["ate_batch_pct"] > 0
    page = (live / "lat_compare.html").read_text(encoding="utf-8")
    assert "예시(합성)" in page and "http" not in page and page.count("<h2>장면:") == 2 and "입력 장수와 추론 시간" in page
    assert (run_ / "logs" / "lat_compare.md").is_file() and not list(live.rglob("*.pid")) and not list(live.rglob("map_final.npz"))[1:] and _state(tmp_path)["state"] == "ok"


@pytest.mark.parametrize("env,msg", [
    ({"LIVE_LAT_GRID": "10-5"}, "LIVE_LAT_GRID must be"),
    ({"LIVE_LAT_FIRST": "10:5+fast"}, "LIVE_LAT_FIRST needs"),
    ({"LIVE_LAT_GRID": "10:5", "LIVE_LAT_CURVE": "3;4"}, "LIVE_LAT_CURVE must be"),
    ({"LIVE_LAT_TIMEOUT_S": "1"}, "LIVE_LAT_TIMEOUT_S must be"),
    ({"LIVE_ACCEL": "fast,direct"}, "LIVE_ACCEL must be"),
    ({"LIVE_PREVIEW": "x"}, "LIVE_PREVIEW must be"),
    ({"LIVE_KF_S": "0,5"}, "LIVE_KF_S must be"),
    ({"LIVE_LATE_POLICY": "skip"}, "LIVE_LATE_POLICY must be"),
    ({"LIVE_SEND_FORMAT": "zip"}, "LIVE_SEND_FORMAT must be"),
])
def test_latency_settings_are_checked(tmp_path, env, msg):
    p = _entry(tmp_path, {"STAGE": "dry", "DRY_LIVE": "1", "OUT_REPO": "x/y", "HF_TOKEN": "t", **env}, stubs=None)
    assert p.returncode == 2 and msg in p.stderr, (p.stdout, p.stderr)


def test_server_options_reach_the_settings():
    from live.net.serve import parse_args as serve_args
    from live.net.server import parse_args as server_args

    for f, a in ((serve_args, ["--mode", "gpu", "--run", "x", "--tag", "t"]), (server_args, ["--out", "x"])):
        o = f([*a, "--accel", "fast", "--preview", "4", "--window", "8", "--stride", "4", "--late-policy", "drop", "--send-format", "compact"])
        assert (o.accel, o.preview, o.window, o.stride, o.late_policy, o.send_format, o.send_max_points) == ("fast", 4, 8, 4, "drop", "compact", 40_000)
        assert (f(a).accel, f(a).preview, f(a).window, f(a).late_policy, f(a).send_format) == ("", 0, None, "wait", "full")
