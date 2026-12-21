"""End to end on the synthetic scene (CPU): worker path, result JSON, real-time loss, timeline page, determinism."""

import json

import numpy as np

from live import SCHEMA
from live.run import main, run
from live.window import plan_windows


def _run(synth, out, **kw):
    kw.setdefault("window", 6)
    kw.setdefault("stride", 3)
    kw.setdefault("sensitivity", 0.5)  # the keyframes these tests were written for (balanced is 0.3 since L-004)
    return run(synth["session"], "SYN-PTS", out, truth=synth["truth"], **kw)


def test_end_to_end_worker(synth, tmp_path):
    r = _run(synth, tmp_path / "a")
    res, st = r["result"], r["state"]
    assert res["schema"] == SCHEMA and res["failures"] == 0
    assert res["method"]["runner"] == "worker"
    assert res["telemetry"]["n_updates"] == len(res["windows"]) >= 2
    # schedule == plan_windows
    n = res["keyframes"]["n_keyframes"]
    assert [w["frame_ids"] for w in res["windows"]] == [res["keyframes"]["ids"][a:b] for a, b in plan_windows(n, 6, 3)]
    # every keyframe integrated exactly once, all windows after the first aligned on shared frames
    assert sorted(st.glob_c2w) == sorted(res["keyframes"]["ids"])
    assert all(w["alignment"]["n_shared"] == 3 for w in res["windows"][1:])
    # telemetry: load and inference kept apart, both clocks
    t = res["telemetry"]
    assert t["first_map_s"]["virtual"] > 0 and t["first_map_s"]["wall"] > 0
    assert set(t["stages_s"]) >= {"load", "infer", "align", "map", "keyframe"}
    assert res["windows"][0]["timing_s"]["load"] >= 0 and res["windows"][0]["timing_s"]["infer"] > 0
    # settings recorded in full
    assert res["settings"]["map"]["conf_min"] > 0 and "placeholders" in res["settings"]
    # real-time loss numbers present (trajectory + points vs synthetic truth)
    L = res["realtime_loss"]
    assert L["ate_pct_live"] is not None and L["ate_pct_batch"] is not None
    assert "completeness_0.10m_pct_filtered_delta_pp" in L
    # synthetic stand-in, depth-ratio alignment: live trajectory within 3x of the one-call batch (measured ~1.2x)
    assert L["ate_ratio_live_over_batch"] < 3.0
    json.dumps(res)  # plain JSON
    page = (tmp_path / "a" / "timeline.html").read_text(encoding="utf-8")
    assert (tmp_path / "a" / "timeline.html").stat().st_size <= 2 ** 20
    assert "<script src" not in page and "https://" not in page and "http://" not in page
    assert "지도가 자라는 과정" in page and "감도" in page and 'name="viewport"' in page
    assert (tmp_path / "a" / "map_final.npz").is_file()


def test_determinism_and_inproc_equivalence(synth, tmp_path):
    a = _run(synth, tmp_path / "a", page=False, batch=False, drop=0.1, seed=3)["result"]
    b = _run(synth, tmp_path / "b", page=False, batch=False, drop=0.1, seed=3)["result"]
    c = _run(synth, tmp_path / "c", page=False, batch=False, drop=0.1, seed=3, runner="inproc")["result"]
    d = _run(synth, tmp_path / "d", page=False, batch=False, drop=0.1, seed=4, runner="inproc")["result"]
    assert a["determinism"]["digest"] == b["determinism"]["digest"] == c["determinism"]["digest"]
    assert d["determinism"]["digest"] != a["determinism"]["digest"]


def test_cli(synth, tmp_path):
    rc = main(["--session", str(synth["session"]), "--method", "SYN-PTS", "--truth", str(synth["truth"]), "--window", "6", "--stride", "3",
               "--preset", "preview", "--out", str(tmp_path / "cli"), "--runner", "inproc", "--drop", "0.2", "--seed", "1"])
    assert rc == 0
    res = json.loads((tmp_path / "cli" / "live_run.json").read_text())
    assert res["settings"]["preset"] == "preview" and res["session"]["n_dropped"] > 0
    assert np.isfinite(res["realtime_loss"]["ate_pct_live"])
