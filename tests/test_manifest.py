"""Manifest conformance check for KionProvider.

Uses ``subshim.testkit.plugin.check_manifest`` from ``subshim[testkit]``.
Skipped when the testkit extra is not installed, so this optional check does
not block the default gate.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from subshim_provider_kion.provider import KionProvider


def test_manifest_conformance_passes() -> None:
    """check_manifest raises nothing for KionProvider: manifest.json is a
    valid JSON object with no ``capabilities`` key and an allowed ``stage``
    label (docs/provider-template.md section 2, ADR 0012)."""
    try:
        from subshim.testkit.plugin import check_manifest
    except ImportError:  # pragma: no cover - testkit optional in the default env
        pytest.skip("subshim[testkit] not installed, check_manifest unavailable")

    check_manifest(KionProvider)


def test_manifest_static_metadata() -> None:
    """manifest.json carries the package identity and dependency list."""
    manifest_path = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "subshim_provider_kion"
        / "manifest.json"
    )
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["id"] == "kion"
    assert data["name"] == "KION"
    assert data["version"] == "0.1.0"
    assert data["requirements"] == [
        "httpx>=0.27.0",
        "subshim>=0.4.0",
        "yandex-music[async]>=3.2.3",
    ]
    assert data["stage"] == "beta"
    assert "capabilities" not in data
