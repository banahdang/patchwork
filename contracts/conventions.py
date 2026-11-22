"""Pose and camera conventions for the PATCHWORK session contract v1.

Canonical convention ("patchwork-gl-c2w-v1"), used by poses.csv:

* World: session-local tracking frame, right-handed, +Y up (opposite to
  gravity), origin and heading chosen by the tracker at session start
  (ARKit ``.gravity`` / WebXR ``local-floor`` or ``local``). Metres.
* Camera: +X right in the stored image, +Y up in the stored image, the camera
  looks along -Z (OpenGL / ARKit / WebXR convention).
* Pose: camera-to-world transform T_wc (maps camera coordinates to world).
  Position = camera centre in world. Rotation as a unit Hamilton quaternion,
  stored scalar-last (qx, qy, qz, qw), canonicalised to qw >= 0.
* Time: t_device in seconds on the device clock named in meta.clock_sync.

Every conversion between this convention and ARKit / NeRFCapture / WebXR /
OpenCV / COLMAP lives here so that loaders (recon/), the WebXR spike export
(xr/) and evaluation code share one tested implementation. The ADR
docs/adr/0001-session-format.md has the same table in prose.

Only numpy is required.
"""

from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np

CONVENTION_ID = "patchwork-gl-c2w-v1"

#: Exact value that meta.json "pose_convention" must have in contract v1.
POSE_CONVENTION = {
    "id": CONVENTION_ID,
    "handedness": "right",
    "world_up": "+y",
    "camera_right": "+x",
    "camera_up": "+y",
    "camera_forward": "-z",
    "transform": "camera_to_world",
    "quaternion_order": "xyzw",
    "quaternion_type": "hamilton",
    "position_unit": "m",
    "time_unit": "s",
}

#: Right-multiplying a camera-to-world matrix by this flips the camera Y and Z
#: axes: OpenGL camera (x right, y up, -z forward) <-> OpenCV/COLMAP camera
#: (x right, y down, +z forward). It is its own inverse.
FLIP_YZ = np.diag([1.0, -1.0, -1.0, 1.0])

#: Left-multiplying a y-up world pose by this gives a z-up world pose
#: (x, y, z)_yup -> (x, -z, y)_zup. Heading stays arbitrary; aligning to
#: east/north (ENU) is done by georegistration in the bubble contract.
YUP_TO_ZUP = np.array(
    [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
)


# --------------------------------------------------------------------------
# Quaternion / matrix helpers (Hamilton, scalar-last)
# --------------------------------------------------------------------------


def quat_xyzw_to_matrix(q: Sequence[float]) -> np.ndarray:
    """Unit Hamilton quaternion (x, y, z, w) -> 3x3 rotation matrix."""
    x, y, z, w = (float(v) for v in q)
    n = x * x + y * y + z * z + w * w
    if n < 1e-12:
        raise ValueError("zero quaternion")
    s = 2.0 / n
    return np.array(
        [
            [1 - s * (y * y + z * z), s * (x * y - z * w), s * (x * z + y * w)],
            [s * (x * y + z * w), 1 - s * (x * x + z * z), s * (y * z - x * w)],
            [s * (x * z - y * w), s * (y * z + x * w), 1 - s * (x * x + y * y)],
        ]
    )


def matrix_to_quat_xyzw(r: np.ndarray) -> np.ndarray:
    """3x3 rotation matrix -> unit Hamilton quaternion (x, y, z, w), qw >= 0."""
    r = np.asarray(r, dtype=float)
    if r.shape != (3, 3):
        raise ValueError("expected 3x3 matrix")
    tr = np.trace(r)
    if tr > 0:
        s = np.sqrt(tr + 1.0) * 2
        w = 0.25 * s
        x = (r[2, 1] - r[1, 2]) / s
        y = (r[0, 2] - r[2, 0]) / s
        z = (r[1, 0] - r[0, 1]) / s
    elif r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
        s = np.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2]) * 2
        w = (r[2, 1] - r[1, 2]) / s
        x = 0.25 * s
        y = (r[0, 1] + r[1, 0]) / s
        z = (r[0, 2] + r[2, 0]) / s
    elif r[1, 1] > r[2, 2]:
        s = np.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2]) * 2
        w = (r[0, 2] - r[2, 0]) / s
        x = (r[0, 1] + r[1, 0]) / s
        y = 0.25 * s
        z = (r[1, 2] + r[2, 1]) / s
    else:
        s = np.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1]) * 2
        w = (r[1, 0] - r[0, 1]) / s
        x = (r[0, 2] + r[2, 0]) / s
        y = (r[1, 2] + r[2, 1]) / s
        z = 0.25 * s
    q = np.array([x, y, z, w])
    q /= np.linalg.norm(q)
    if q[3] < 0:
        q = -q
    return q


def pose_to_matrix(t: Sequence[float], q_xyzw: Sequence[float]) -> np.ndarray:
    """(position, quaternion xyzw) -> 4x4 homogeneous transform."""
    m = np.eye(4)
    m[:3, :3] = quat_xyzw_to_matrix(q_xyzw)
    m[:3, 3] = np.asarray(t, dtype=float)
    return m


def matrix_to_pose(m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """4x4 rigid transform -> (position[3], quaternion xyzw[4])."""
    m = np.asarray(m, dtype=float)
    check_rigid(m)
    return m[:3, 3].copy(), matrix_to_quat_xyzw(m[:3, :3])


def check_rigid(m: np.ndarray, tol: float = 1e-4) -> None:
    """Raise ValueError unless m is a proper rigid transform (det +1, no shear)."""
    m = np.asarray(m, dtype=float)
    if m.shape != (4, 4):
        raise ValueError(f"expected 4x4 matrix, got {m.shape}")
    if not np.allclose(m[3], [0, 0, 0, 1], atol=tol):
        raise ValueError(f"bottom row must be [0,0,0,1], got {m[3]}")
    r = m[:3, :3]
    if not np.allclose(r.T @ r, np.eye(3), atol=tol):
        raise ValueError("rotation part is not orthonormal")
    det = np.linalg.det(r)
    if abs(det - 1.0) > tol:
        raise ValueError(f"rotation determinant is {det:.6f}; a reflection/handedness flip is not a valid pose")


# --------------------------------------------------------------------------
# Source formats -> canonical
# --------------------------------------------------------------------------


def nerfcapture_matrix_to_c2w(transform_matrix_rows: Sequence[Sequence[float]]) -> np.ndarray:
    """NeRFCapture transforms.json ``transform_matrix`` -> canonical T_wc.

    NeRFCapture writes ``frame.camera.transform`` (ARKit, camera-to-world,
    OpenGL camera axes) row by row (Utils.swift ``arrayFromTransform``:
    row i = [col0[i], col1[i], col2[i], col3[i]]). So the nested list *is* the
    canonical matrix; no axis change is needed.
    """
    m = np.asarray(transform_matrix_rows, dtype=float)
    check_rigid(m)
    return m


def arkit_columns_to_c2w(columns: Sequence[Sequence[float]]) -> np.ndarray:
    """ARKit simd_float4x4 given as its 4 columns (as in Swift ``t.columns.N``) -> T_wc."""
    m = np.asarray(columns, dtype=float).T
    check_rigid(m)
    return m


def webxr_matrix_to_c2w(matrix16: Sequence[float]) -> np.ndarray:
    """WebXR ``XRRigidTransform.matrix`` (16 floats, column-major) -> T_wc.

    Prefer writing ``transform.position`` and ``transform.orientation``
    (already x, y, z, w) directly; this helper exists for code that only has
    the matrix.
    """
    m = np.asarray(matrix16, dtype=float).reshape(4, 4).T
    check_rigid(m)
    return m


def webxr_projection_to_intrinsics(p16: Sequence[float], width: int, height: int) -> dict:
    """WebXR ``XRView.projectionMatrix`` (column-major) + image size -> pinhole intrinsics.

    For an OpenGL perspective matrix P (column-major array p):
      fx = p[0] * W / 2        cx = (1 - p[8]) * W / 2
      fy = p[5] * H / 2        cy = (1 + p[9]) * H / 2
    with pixel rows counted top-down (image files), which is why the sign of
    the p[9] term differs from the p[8] term.
    """
    p = np.asarray(p16, dtype=float)
    if p.shape != (16,):
        raise ValueError("projection matrix must have 16 elements")
    if abs(p[11] + 1.0) > 1e-6 or abs(p[15]) > 1e-6:
        raise ValueError("not a perspective projection matrix (p[11] must be -1, p[15] 0)")
    return {
        "fx": p[0] * width / 2.0,
        "fy": p[5] * height / 2.0,
        "cx": (1.0 - p[8]) * width / 2.0,
        "cy": (1.0 + p[9]) * height / 2.0,
    }


def intrinsics_to_webxr_projection(
    fx: float, fy: float, cx: float, cy: float, width: int, height: int, near: float = 0.1, far: float = 1000.0
) -> list[float]:
    """Inverse of :func:`webxr_projection_to_intrinsics` (column-major list). Used for tests and examples."""
    p = np.zeros(16)
    p[0] = 2.0 * fx / width
    p[5] = 2.0 * fy / height
    p[8] = 1.0 - 2.0 * cx / width
    p[9] = 2.0 * cy / height - 1.0
    p[10] = -(far + near) / (far - near)
    p[11] = -1.0
    p[14] = -2.0 * far * near / (far - near)
    return p.tolist()


# --------------------------------------------------------------------------
# Canonical -> consumer formats
# --------------------------------------------------------------------------


def gl_c2w_to_cv_c2w(t_wc: np.ndarray) -> np.ndarray:
    """Canonical (OpenGL camera) T_wc -> OpenCV-camera T_wc (x right, y down, z forward)."""
    return np.asarray(t_wc, dtype=float) @ FLIP_YZ


def cv_c2w_to_gl_c2w(t_wc_cv: np.ndarray) -> np.ndarray:
    """OpenCV-camera T_wc -> canonical T_wc."""
    return np.asarray(t_wc_cv, dtype=float) @ FLIP_YZ


def gl_c2w_to_colmap(t_wc: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Canonical T_wc -> COLMAP images.txt (q_wxyz, t) = world-to-camera, OpenCV camera, Hamilton, scalar FIRST."""
    t_cw = np.linalg.inv(gl_c2w_to_cv_c2w(t_wc))
    qx, qy, qz, qw = matrix_to_quat_xyzw(t_cw[:3, :3])
    return np.array([qw, qx, qy, qz]), t_cw[:3, 3].copy()


def colmap_to_gl_c2w(q_wxyz: Sequence[float], t: Sequence[float]) -> np.ndarray:
    """COLMAP (QW QX QY QZ, TX TY TZ) world-to-camera -> canonical T_wc."""
    qw, qx, qy, qz = (float(v) for v in q_wxyz)
    t_cw = pose_to_matrix(t, [qx, qy, qz, qw])
    return cv_c2w_to_gl_c2w(np.linalg.inv(t_cw))


def cv_intrinsics_matrix(fx: float, fy: float, cx: float, cy: float) -> np.ndarray:
    """3x3 K for OpenCV/COLMAP projection (pixel-corner origin as in COLMAP)."""
    return np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]])


def project_points_canonical(
    t_wc: np.ndarray, fx: float, fy: float, cx: float, cy: float, points_world: Iterable[Sequence[float]]
) -> np.ndarray:
    """Project world points with a canonical pose and pinhole intrinsics -> Nx2 pixels (u right, v down)."""
    pts = np.asarray(list(points_world), dtype=float)
    t_cw_cv = np.linalg.inv(gl_c2w_to_cv_c2w(t_wc))
    pc = (t_cw_cv[:3, :3] @ pts.T + t_cw_cv[:3, 3:4]).T
    k = cv_intrinsics_matrix(fx, fy, cx, cy)
    uvw = (k @ pc.T).T
    return uvw[:, :2] / uvw[:, 2:3]


# --------------------------------------------------------------------------
# Time: device clock <-> UTC
# --------------------------------------------------------------------------


def fit_file_mtime_offset(
    t_device: Sequence[float], entry_utc: Sequence[float], resolution_s: float = 2.0
) -> tuple[float, float]:
    """Clock offset (utc = t_device + offset) from per-frame archive file times.

    NeRFCapture writes each frame's PNG right after capture; the zip library
    stores every entry's modification time as a DOS time (local calendar,
    seconds floored to an even number). ``entry_utc`` are those times already
    converted to UTC epoch seconds with meta.time.timezone. Flooring biases the
    mean by -resolution/2, which is added back. Returns (offset, rms residual).
    The clock rate is fixed to 1 (a 2 s grid cannot resolve drift over a short
    session). The PNG write delay (typically < 0.5 s) is not removed and belongs
    in clock_sync.uncertainty_s.
    """
    t = np.asarray(t_device, dtype=float)
    u = np.asarray(entry_utc, dtype=float)
    if t.shape != u.shape or t.size == 0:
        raise ValueError("need one file time per frame")
    d = u - t
    offset = float(d.mean() + resolution_s / 2.0)
    rms = float(np.sqrt(np.mean((d + resolution_s / 2.0 - offset) ** 2)))
    return offset, rms
