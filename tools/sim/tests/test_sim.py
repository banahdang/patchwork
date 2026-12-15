"""T-011 generator: sample plan shape, place separation, memo lines the inbox checker accepts, leak scanner sensitivity."""

import numpy as np

from tools.sim import capture, errors, plan, world


def test_sample_plan_matches_p0_eval_single_region():
    shots = plan.sample_plan(plan.places())
    assert len(shots) == 67
    assert plan.block_counts(shots) == {"pilot": 8, "pilot-4K": 2, "P1": 24, "1N": 4, "1G": 8, "P2": 12, "P3": 9}
    assert all(s.memo["region"] == "se-malmo" for s in shots)
    assert {s.memo["area"] for s in shots if "lund" in s.place.key} == {"lund"}  # HD-31
    assert plan.check_separation() == []


def test_memo_lines_pass_inbox_parser():
    from contracts import inbox as cinbox

    for s in plan.sample_plan(plan.places())[:12]:
        fields, issues = cinbox.parse_memo_line(capture.memo_line(s.memo))
        assert fields["file"] == s.file and not [i for i in issues if str(i).startswith("E")]


def test_render_and_markers():
    pl = world.build_place("t", "S2", 55.6, 13.0, 3)
    sh = capture.Shot("x", "video", pl, "M1", None, 2.0)
    frames, t, T, n = capture.render_frames(sh, 2.0, np.random.default_rng(0))
    assert len(frames) == 4 and frames[0].shape == (320, 180, 3) and n > 0


def test_leak_scanner_sees_texture_not_colour():
    from recon.privacy.blur import Detection, blur_boxes
    from recon.tests import synth
    from tools.sim.rehearsal import _marker_leaks

    img = np.full((100, 100, 3), 120, np.uint8)
    synth.put_face(img, 30, 30, 16)
    assert _marker_leaks(img) == ["face"]
    assert _marker_leaks(blur_boxes(img, [Detection("face", (30, 24, 46, 46))])) == []


def test_error_catalogue_written_before_run():
    assert len(errors.CATALOG) >= 20
    ids = [c[0] for c in errors.CATALOG]
    assert len(set(ids)) == len(ids) and all(len(c) == 5 for c in errors.CATALOG)
