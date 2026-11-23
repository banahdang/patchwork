"""QA metric_validation_plan.md section 4 (A1-A10), CPU part. LPIPS parts skip without torch/lpips."""

import numpy as np
import pytest

from recon.eval.metrics import appearance as ap
from recon.eval import splits
from recon.eval.tests import synth_data as sd

needs_lpips = pytest.mark.skipif(not ap.lpips_available(), reason="lpips/torch not installed (GPU server / Mac check)")


def test_A1_identical():
    x = sd.img2()
    assert ap.psnr(x, x) == ap.PSNR_CAP_DB
    assert abs(ap.ssim(x, x) - 1.0) <= 1e-6
    assert np.isfinite(ap.psnr(x, x))


@needs_lpips
def test_A1_lpips_identical():
    x = sd.img2()
    assert ap.LPIPS.get()(x, x) <= 1e-6


def test_A2a_offset():
    x = sd.img1()
    assert abs(ap.psnr(x, x + 0.1) - 20.0) <= 1e-3


def test_A2b_uint8_no_overflow():
    a = np.full((64, 64, 3), 128, np.uint8)
    b = np.full((64, 64, 3), 154, np.uint8)
    assert abs(ap.psnr(a, b, data_range=255) - 19.831) <= 1e-3
    assert abs(ap.psnr(b, a, data_range=255) - 19.831) <= 1e-3  # 128 - 154 must not wrap around


@pytest.mark.parametrize("sigma,expected", [(0.01, 39.998), (0.02, 33.988), (0.05, 26.024)])
def test_A3_noise(sigma, expected):
    r = sd.rng()
    x = sd.img2(r)
    y = np.clip(x + r.normal(0, sigma, x.shape), 0, 1)
    v = ap.psnr(y, x)
    assert abs(v - expected) <= 0.05
    assert abs(v - (-20 * np.log10(sigma))) <= 0.05


def test_A3m_monotone():
    r = sd.rng()
    x = sd.img2(r)
    ps, ss = [], []
    for s in (0.01, 0.02, 0.05, 0.1):
        y = np.clip(x + r.normal(0, s, x.shape), 0, 1)
        ps.append(ap.psnr(y, x))
        ss.append(ap.ssim(y, x))
    assert all(a > b for a, b in zip(ps, ps[1:]))
    assert all(a > b for a, b in zip(ss, ss[1:]))
    np.testing.assert_allclose(ss, [0.998, 0.993, 0.959, 0.856], atol=2e-3)


@needs_lpips
def test_A3m_lpips_monotone():
    r = sd.rng()
    x = sd.img2(r)
    lp = ap.LPIPS.get()
    v = [lp(np.clip(x + r.normal(0, s, x.shape), 0, 1), x) for s in (0.01, 0.02, 0.05, 0.1)]
    assert all(a < b for a, b in zip(v, v[1:]))


def test_A4_range_bug_detected():
    """Same pair as uint8 and float agree; a float image in 0..255 or uint8 without data_range is an error."""
    r = sd.rng()
    a8 = (r.uniform(0.2, 0.8, (64, 64, 3)) * 255).round().astype(np.uint8)
    b8 = np.clip(a8.astype(int) + r.integers(-5, 6, a8.shape), 0, 255).astype(np.uint8)
    v8 = ap.psnr(a8, b8, data_range=255)
    vf = ap.psnr(a8 / 255.0, b8 / 255.0)
    assert abs(v8 - vf) <= 0.01
    with pytest.raises(ap.RangeError):
        ap.psnr(a8, b8)  # integer without data_range
    with pytest.raises(ap.RangeError):
        ap.psnr(a8.astype(float), b8.astype(float))  # 0..255 floats passed as [0, 1]


def test_A5a_constant_ssim():
    a = np.full((64, 64), 0.5)
    b = np.full((64, 64), 0.6)
    assert abs(ap.ssim(a, b) - 0.98361) <= 1e-5


def test_A5b_inverted_negative():
    x = sd.img3()
    v = ap.ssim(x, 1 - x)
    assert v < -0.9
    assert abs(v - (-0.949)) < 5e-3


def test_A5c_against_skimage():
    from skimage.metrics import structural_similarity

    r = sd.rng()
    x = sd.img2(r)
    y = np.clip(x + r.normal(0, 0.05, x.shape), 0, 1)
    ref = structural_similarity(x, y, data_range=1.0, channel_axis=2, gaussian_weights=True, sigma=1.5,
                                use_sample_covariance=False)
    assert abs(ap.ssim(x, y) - ref) <= 0.002
    assert abs(ap.ssim(x, y) - ref) <= 1e-6  # same parameters -> same number


@needs_lpips
def test_A6_lpips_symmetric():
    r = sd.rng()
    x = sd.img2(r)
    y = np.clip(x + r.normal(0, 0.05, x.shape), 0, 1)
    lp = ap.LPIPS.get()
    assert abs(lp(x, y) - lp(y, x)) <= 1e-6


def test_A7_one_pixel_shift():
    x = sd.img3()
    y = np.roll(x, 1, axis=1)
    assert abs(ap.psnr(x[:, 1:], y[:, 1:]) - 13.80) <= 0.05


def test_A8_size_mismatch_errors():
    with pytest.raises(ap.ShapeMismatchError):
        ap.psnr(np.zeros((10, 10, 3)), np.zeros((10, 12, 3)))
    with pytest.raises(ap.ShapeMismatchError):
        ap.ssim(np.zeros((10, 10, 3)), np.zeros((12, 10, 3)))


def test_A9_holdout_selection_100_frames():
    """QA A9 uses start index 0; p0_eval rc3 fixed the phase to k mod 8 == 4. Both checked."""
    k = np.arange(100)
    held0 = k[k % 8 == 0]
    assert len(held0) == 13 and len(set(held0) & set(k[k % 8 != 0])) == 0
    held = [int(i) for i in k if splits.is_heldout(int(i))]
    assert held[:3] == [4, 12, 20] and len(held) == 12
    sp = splits.make_split(list(range(100)), list(np.arange(100) * 0.5), manual=False, duration_s=60)
    assert len(sp.heldout_ids) == 12 and len(sp.input_ids) == 88
    assert not set(sp.heldout_ids) & set(sp.input_ids)


@pytest.mark.parametrize("dur,n_held,n_in", [(15, 4, 26), (30, 7, 53), (60, 15, 105)])
def test_A9_protocol_counts(dur, n_held, n_in):
    # D1-V: 4 fps extraction, 60 s -> 240 frames, candidates are the even frames
    ids = list(range(240))
    t = [0.25 * j for j in ids]
    sp = splits.make_split(ids, t, manual=False, duration_s=dur)
    assert (len(sp.heldout_ids), len(sp.input_ids)) == (n_held, n_in)
    assert all(j % 16 == 8 for j in sp.heldout_ids)
    for h, (a, b) in sp.neighbours.items():
        assert a in sp.input_ids and b in sp.input_ids
    ref = splits.reference_sfm_frames(ids, t, manual=False)
    assert len(ref) == 225 and not set(ref) & set(splits.make_split(ids, t, False, 60).heldout_ids)


def test_A9_manual_capture_by_file_number():
    ids = [7, 3, 5, 1, 9, 11, 13, 15, 17, 19]
    sp = splits.make_split(ids, [0.0] * len(ids), manual=True, duration_s=15)
    assert sp.heldout_ids == [9]  # sorted ids: 1,3,5,7,[9]=k4


def test_A10_leak_canary(tmp_path):
    ids = list(range(240))
    t = [0.25 * j for j in ids]
    sp = splits.make_split(ids, t, manual=False, duration_s=30)
    with pytest.raises(splits.LeakError):
        splits.assert_no_leak(sp.input_ids + [sp.heldout_ids[0]], sp.heldout_ids)
    # same bytes under another name are caught too
    a = tmp_path / "000008.jpg"
    a.write_bytes(b"heldout-bytes")
    b = tmp_path / "000010.jpg"
    b.write_bytes(b"heldout-bytes")
    with pytest.raises(splits.LeakError):
        splits.assert_no_leak([10], [8], [b], [a])


def test_hole_and_color_correction():
    alpha = np.zeros((10, 10))
    alpha[:, :3] = 1
    assert abs(ap.hole_ratio(alpha) - 0.7) < 1e-12
    r = sd.rng()
    x = r.uniform(0.2, 0.8, (32, 32, 3))
    y = np.clip(0.8 * x + 0.1, 0, 1)
    assert ap.psnr(ap.color_corrected(y, x), x) > 60
