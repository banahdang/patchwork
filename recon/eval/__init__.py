"""P0 evaluation harness (T-003, S2 RECON).

Session (contract 1.2.x) -> per-method reconstruction -> metrics -> JSON + CSV -> HTML report.
Run ``python -m recon.eval --help``.
"""

HARNESS_VERSION = "0.1.0"
RESULT_SCHEMA = "p0-eval-result/1.1-draft"
# T-019: 1.1 = the primary held-out appearance values (appearance.psnr_db ...) use the ref_sim3 placement
# (appearance.heldout_pose_primary); the neighbour-midpoint values are appearance.interp_*. Older results (1.0-draft)
# were scored with interp as primary: readers map them with results.upgrade_view (marked heldout_pose_primary = interp).
RESULT_SCHEMAS_READ = ("p0-eval-result/1.0-draft", RESULT_SCHEMA)
