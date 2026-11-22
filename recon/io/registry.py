"""Device tokens and the contributor/consent registry used by the converter.

The memo line carries only the pseudonymous id (``who=p-...``). Tier and
consent come from a registry file kept on the Mac next to the signed forms
(default ``PATCHWORK_data/admin/contributors.json``; T-009 4.3-2). The file
holds pseudonymous ids only - never names or e-mail addresses. Example:
``recon/io/contributors.example.json``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from recon.io.common import ConversionError, parse_utc

DEVICES = {
    "iph13mini": {"model": "iPhone 13 mini", "platform": "ios", "has_lidar": False},
    "s23": {"model": "Samsung Galaxy S23", "platform": "android", "has_lidar": False},
}
_CONSENT_KEYS = ("status", "basis", "form_version", "recorded_utc", "research_use", "public_release")


def device_info(token: str) -> dict:
    """Known device for an _inbox token; 'iph13mini-b' style suffixes map to the same model."""
    base = token if token in DEVICES else re.sub(r"-[a-z0-9]+$", "", token)
    if base not in DEVICES:
        raise ConversionError("E_DEVICE", f"unknown device token {token!r}; known: {', '.join(DEVICES)} (HUB assigns new tokens)")
    return dict(DEVICES[base], id=token)


def load_contributors(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise ConversionError(
            "E_CONTRIBUTORS",
            f"contributor registry {p} not found. Copy recon/io/contributors.example.json there and fill in the "
            f"pseudonymous ids and consent records (README step 1).",
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConversionError("E_CONTRIBUTORS", f"{p}: not valid JSON ({exc})") from exc
    entries = data.get("contributors")
    if not isinstance(entries, dict):
        raise ConversionError("E_CONTRIBUTORS", f"{p}: missing object 'contributors'")
    return entries


def consent_for(contributors: dict, who: str, scene: str) -> tuple[dict, dict]:
    """(contributor, consent) blocks for meta.json. Raises unless consent is granted."""
    e = contributors.get(who)
    if e is None:
        raise ConversionError("E_CONSENT", f"who={who} is not in the contributor registry (consent unknown): the line stays in _inbox")
    tier = e.get("tier")
    if tier not in ("team", "participant"):
        raise ConversionError("E_CONTRIBUTORS", f"{who}: tier must be team or participant")
    c = e.get("consent") or {}
    missing = [k for k in _CONSENT_KEYS if k not in c]
    if missing:
        raise ConversionError("E_CONTRIBUTORS", f"{who}: consent record lacks {', '.join(missing)}")
    if c["status"] != "granted":
        raise ConversionError("E_CONSENT", f"{who}: consent status is {c['status']!r}; only granted sessions are converted")
    try:
        parse_utc(c["recorded_utc"])
    except ValueError as exc:
        raise ConversionError("E_CONTRIBUTORS", f"{who}: recorded_utc {exc}") from exc
    consent = {k: c[k] for k in _CONSENT_KEYS}
    home = scene == "S9"  # S9 = small room at home -> home zone, never public (06 doc 5.3)
    consent["home_zone"] = home
    if home:
        consent["public_release"] = False
    return {"pseudonym_id": who, "tier": tier}, consent
