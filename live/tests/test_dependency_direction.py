"""live/ may import contracts and recon (and the standard library / numpy stack); nothing else may import live."""

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OTHERS = ("contracts", "recon", "tools", "research")
LIVE_ALLOWED = {"contracts", "recon", "live", "numpy", "scipy", "PIL", "pytest"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            out.add(n.module.split(".")[0])
    return out


def test_nothing_imports_live():
    bad = []
    for top in OTHERS:
        for p in (REPO / top).rglob("*.py"):
            if "live" in _imports(p):
                bad.append(str(p.relative_to(REPO)))
    assert not bad, f"these import live (dependency direction is live -> contracts/recon only): {bad}"


def test_live_imports_only_contracts_recon():
    std = set(sys.stdlib_module_names)
    bad = {}
    for p in (REPO / "live").rglob("*.py"):
        extra = {m for m in _imports(p) if m not in std and m not in LIVE_ALLOWED}
        if extra:
            bad[str(p.relative_to(REPO))] = sorted(extra)
    assert not bad, f"live/ imports outside contracts / recon / numpy stack: {bad}"
    for top in ("tools", "research"):
        for p in (REPO / "live").rglob("*.py"):
            assert top not in _imports(p), f"{p} imports {top}"
