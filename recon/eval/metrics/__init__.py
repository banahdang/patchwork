"""P0 evaluation metrics (T-003). Pure numpy/scipy except LPIPS (lazy torch) and NVML (optional)."""

from recon.eval.metrics.appearance import APPEARANCE_PARAMS  # noqa: F401
from recon.eval.metrics.geometry import GEOMETRY_PARAMS  # noqa: F401
from recon.eval.metrics.pose import POSE_PARAMS  # noqa: F401
