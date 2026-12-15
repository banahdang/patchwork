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


def test_t014b_expectations_for_e04_e08_e10():
    cat = {c[0]: c for c in errors.CATALOG}
    assert "UNREFERENCED" in cat["E04"][4] and "convert" in cat["E04"][3]
    assert cat["E08"][3] == "convert" and "R_AREA_FAR" in cat["E08"][4] and "R_GPX_CLOCK_SUSPECT" in cat["E08"][4]
    assert cat["E10"][3] == "convert" and "R_ROTATION_CONTENT" in cat["E10"][4]


def test_sim_places_are_inside_their_registry_rows_and_the_e08_shift_is_outside():
    """The 67-capture rehearsal must not stop itself on R_AREA_FAR, and the 1 h GPX shift of E08 must be farther than the radius."""
    from recon.io import areas

    reg = areas.load_registry()
    checked = 0
    for key, _, la, lo, area in plan.PLACES:
        row = reg.get(("se-malmo", area))
        if row:
            checked += 1
            assert areas.haversine_m(la, lo, row.lat, row.lon) <= row.radius_m, (key, area)
    assert checked >= 15
    a = next((la, lo) for k, _, la, lo, _ in plan.PLACES if k == "p1-alley-a")  # E08b (street-b, 1 h later) sees the shifted points of E08a
    row = reg[("se-malmo", plan.area_of("p1-street-b"))]
    assert areas.haversine_m(a[0], a[1], row.lat, row.lon) > row.radius_m


def test_sim_e10_flipped_frames_vote_upside_down():
    """The E10 sim defect (pixels turned 180 deg against the metadata) is seen by the converter's content check."""
    from recon.io.video_loader import content_orientation

    pl = plan.places()["p1-facade-a"]
    Ts = capture.trajectory(pl, "M3", np.linspace(0, 16, 33), np.random.default_rng(3))
    frames = [world.render(pl, Ts[i], 180, 320, 200, 200, 90, 160) for i in (3, 9, 16, 22, 28)]
    assert content_orientation(frames)["stored_upside_down"] is False
    assert content_orientation([f[::-1, ::-1] for f in frames])["stored_upside_down"] is True
