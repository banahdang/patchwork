"""PATCHWORK-LIVE: incremental ("live") 3D reconstruction from a frame stream.

L0 (card L-001): a recorded contract session is replayed frame by frame at real-time
speed on a virtual clock, keyframes are picked, an existing ``recon.eval`` method
wrapper is called on sliding windows through the unchanged worker / staging path,
and the window results are aligned into one growing map.

Dependency direction is fixed: ``live`` imports ``contracts`` and ``recon`` only;
nothing in ``contracts``, ``recon``, ``tools`` or ``research`` imports ``live``
(enforced by ``live/tests/test_dependency_direction.py``).
"""

SCHEMA = "live-run/0.2-draft"
__all__ = ["SCHEMA"]
