"""live/ may import contracts and recon (and the standard library / numpy stack); nothing else may import live.

L-002 (QA L-001 L1): every top-level package of the repository is checked (client, online, qa, xr, ... included, found
by listing the repository, not by a fixed list), and dynamic imports (``importlib.import_module("live...")``,
``__import__("live")``) count too. The GPU job entry (``tools/open_data/hf_job_entry.sh``) starts ``python -m live.run``
as a separate process: that is a shell call, not a Python import, and is allowed.
"""

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OTHERS = ("contracts", "recon", "tools", "research")  # L-001 list; L-002 checks every top-level package (top_level_packages)
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache"}
LIVE_ALLOWED = {"contracts", "recon", "live", "numpy", "scipy", "PIL", "pytest"}
# optional imports inside try/except, only where the module runs in a method environment (L-002 resident server:
# seeding and cache release of torch when the wrapper uses it)
LIVE_OPTIONAL = {"live/resident.py": {"torch"},
                 "live/app/tests/test_app.py": {"playwright"},  # F-001, comes with the front end branch
                 "live/tests/test_net_browser.py": {"playwright"}}  # L-006: headless check of the phone page, skipped without it


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            out.add(n.module.split(".")[0])
        elif isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if name in ("import_module", "__import__"):
                out.add(n.args[0].value.split(".")[0])
    return out


def _unguarded(path: Path, names: set) -> set:
    """Of ``names``, the modules imported anywhere outside a ``try`` body (L-003, QA L-002 L5)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    safe = {id(n) for t in ast.walk(tree) if isinstance(t, ast.Try) and t.handlers for b in t.body for n in ast.walk(b)}
    out = set()
    for n in ast.walk(tree):
        if id(n) in safe:
            continue
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            out.add(n.module.split(".")[0])
    return out & set(names)


def top_level_packages() -> list[str]:
    """Every top-level folder of the repository that holds Python files (except live itself)."""
    out = []
    for d in sorted(REPO.iterdir()):
        if d.is_dir() and d.name not in SKIP_DIRS and d.name != "live" and not d.name.startswith("."):
            if any(p for p in d.rglob("*.py") if not SKIP_DIRS.intersection(p.parts)):
                out.append(d.name)
    return out


def _py_files(top: str):
    for p in (REPO / top).rglob("*.py"):
        if not SKIP_DIRS.intersection(p.relative_to(REPO).parts):
            yield p


def test_nothing_imports_live():
    bad = []
    tops = top_level_packages()
    assert set(OTHERS) <= set(tops)
    for want in ("client", "online", "qa", "xr"):  # QA L-001 L1: must be covered whenever they exist
        if (REPO / want).is_dir() and any(_py_files(want)):
            assert want in tops, f"{want} holds Python files but is not checked"
    for top in tops:
        for p in _py_files(top):
            if "live" in _imports(p):
                bad.append(str(p.relative_to(REPO)))
    for p in REPO.glob("*.py"):  # loose modules at the root
        if "live" in _imports(p):
            bad.append(p.name)
    assert not bad, f"these import live (dependency direction is live -> contracts/recon only): {bad}"


def test_import_scan_sees_dynamic_imports(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("import importlib\nimportlib.import_module('live.run')\nx = __import__('live')\nfrom live import map\n")
    assert "live" in _imports(f)
    g = tmp_path / "n.py"
    g.write_text("import importlib\nimportlib.import_module('recon.eval')\ns = 'live'\n")
    assert "live" not in _imports(g)


def test_optional_imports_are_guarded(tmp_path):
    for rel, names in LIVE_OPTIONAL.items():
        if not (REPO / rel).is_file():
            continue
        assert not _unguarded(REPO / rel, names), f"{rel}: optional imports outside try/except"
    f = tmp_path / "m.py"
    f.write_text("import torch\ntry:\n    import torch\nexcept ImportError:\n    pass\n")
    assert _unguarded(f, {"torch"}) == {"torch"}


def test_live_imports_only_contracts_recon():
    std = set(sys.stdlib_module_names)
    bad = {}
    for p in (REPO / "live").rglob("*.py"):
        rel = str(p.relative_to(REPO))
        extra = {m for m in _imports(p) if m not in std and m not in LIVE_ALLOWED and m not in LIVE_OPTIONAL.get(rel, set())}
        if extra:
            bad[rel] = sorted(extra)
    assert not bad, f"live/ imports outside contracts / recon / numpy stack: {bad}"
    for top in ("tools", "research"):
        for p in (REPO / "live").rglob("*.py"):
            assert top not in _imports(p), f"{p} imports {top}"
