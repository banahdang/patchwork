"""Copy the shareable part of a run into a staging folder and upload it to a PRIVATE Hugging Face dataset repo.

    python -m tools.open_data.hf_upload --run /opt/pw/run --repo OWNER/NAME --tag one-20261215T1200 [--dry]

Staged (under runs/<tag>/ in the repo):
  logs/, status.json, timings.csv, cost.json            from <run>/
  reports/  results.csv, report.html, *.json, *.csv, *.png, *.txt, diag_*.jpg, method_out/cameras.npz, status.json,
            splat.spz (<= --spz-max-mb each)              from <run>/reports (eval_reports)
  sessions/ meta.json, frames.csv, intrinsics.json, derived/*/{sfm_meta.json,poses.csv,intrinsics.json}
Never staged: rgb/ frames, gaussians.ply, _stage_*/ folders, *.npy point clouds, anything over --max-file-mb.
The repo is created private if missing; an existing PUBLIC repo is refused (DL3DV terms: no redistribution).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import sys
from pathlib import Path

REPORT_KEEP = ("*.json", "*.csv", "*.html", "*.png", "*.txt", "*.log", "cameras.npz", "*.spz", "diag_*.jpg")  # T-016b: diag pictures
REPORT_DROP = ("*.ply", "*.npy", "*.npz")
SESSION_KEEP = ("meta.json", "frames.csv", "intrinsics.json", "sfm_meta.json", "poses.csv", "fetch.json")


def _match(name: str, pats) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in pats)


def stage(run: Path, out: Path, spz_max_mb: float = 30.0, max_file_mb: float = 200.0, renders: bool = True) -> dict:
    run, out = Path(run), Path(out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    kept, dropped = 0, []

    def put(src: Path, rel: Path):
        nonlocal kept
        mb = src.stat().st_size / 2**20
        if mb > max_file_mb or (src.suffix == ".spz" and mb > spz_max_mb):
            dropped.append(f"{rel} ({mb:.1f} MiB)")
            return
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        kept += 1

    for name in ("status.json", "timings.csv", "cost.json", "plan.txt"):
        if (run / name).is_file():
            put(run / name, Path(name))
    for p in sorted((run / "logs").rglob("*")) if (run / "logs").is_dir() else []:
        if p.is_file():
            put(p, Path("logs") / p.relative_to(run / "logs"))
    rep = run / "reports"
    for p in sorted(rep.rglob("*")) if rep.is_dir() else []:
        if not p.is_file():
            continue
        rel = p.relative_to(rep)
        if any(part.startswith("_stage_") for part in rel.parts) or "rgb" in rel.parts:
            continue
        if p.name == "cameras.npz" or (_match(p.name, REPORT_KEEP) and not _match(p.name, REPORT_DROP)):
            if not renders and "renders" in rel.parts:
                continue
            put(p, Path("reports") / rel)
    ses = run / "sessions"
    for p in sorted(ses.rglob("*")) if ses.is_dir() else []:
        if p.is_file() and p.name in SESSION_KEEP and "rgb" not in p.relative_to(ses).parts:
            put(p, Path("sessions") / p.relative_to(ses))
    data = run / "data"
    for p in sorted(data.glob("*/fetch.json")) if data.is_dir() else []:
        put(p, Path("fetch") / f"{p.parent.name}.json")
    info = {"files": kept, "dropped": dropped}
    (out / "upload_manifest.json").write_text(json.dumps(info, indent=1))
    return info


def require_private(repo: str, token=None) -> None:
    """The repo must exist and be private; it is never created here (L-007: a repo of its own, deleted as a whole after the test)."""
    from huggingface_hub import HfApi
    from huggingface_hub.errors import RepositoryNotFoundError

    try:
        info = HfApi(token=token).repo_info(repo, repo_type="dataset")
    except RepositoryNotFoundError:
        raise SystemExit(f"refused: dataset repo {repo} does not exist or HF_TOKEN cannot see it; it is not created here: "
                         "create it as a PRIVATE dataset first, or correct OUT_REPO") from None
    if getattr(info, "private", None) is not True:
        raise SystemExit(f"refused: {repo} is not a private dataset repo")


def upload(folder: Path, repo: str, tag: str, token=None, create: bool = True) -> str:
    """``create=False``: only into an existing private repo (:func:`require_private`)."""
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    if not create:
        require_private(repo, token)
        c = api.upload_folder(folder_path=str(folder), repo_id=repo, repo_type="dataset", path_in_repo=f"runs/{tag}", commit_message=tag)
        return str(getattr(c, "commit_url", c))
    try:
        info = api.repo_info(repo, repo_type="dataset")
        if not getattr(info, "private", True):
            raise SystemExit(f"refused: {repo} is PUBLIC; results of gated DL3DV data must stay private")
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 - missing repo -> create it private
        api.create_repo(repo, repo_type="dataset", private=True, exist_ok=True)
    c = api.upload_folder(folder_path=str(folder), repo_id=repo, repo_type="dataset", path_in_repo=f"runs/{tag}",
                          commit_message=f"T-013 {tag}")
    return str(getattr(c, "commit_url", c))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.open_data.hf_upload")
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--staging", type=Path)
    ap.add_argument("--spz-max-mb", type=float, default=float(os.environ.get("UPLOAD_SPZ_MAX_MB", 30)))
    ap.add_argument("--no-renders", action="store_true")
    ap.add_argument("--dry", action="store_true", help="stage only, no network")
    a = ap.parse_args(argv)
    st = a.staging or a.run / "_upload"
    info = stage(a.run, st, a.spz_max_mb, renders=not a.no_renders)
    print(f"staged {info['files']} files ({len(info['dropped'])} dropped) in {st}")
    if a.dry:
        return 0
    print("uploaded:", upload(st, a.repo, a.tag))
    return 0


if __name__ == "__main__":
    sys.exit(main())
