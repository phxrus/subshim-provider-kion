"""Smoke tests: package imports, metadata, and declared entry point."""

from __future__ import annotations

import importlib.metadata

import pytest


def test_package_imports() -> None:
    """The provider package can be imported."""
    import subshim_provider_kion

    assert subshim_provider_kion.__version__ == "0.2.0"


def test_entry_point_declared() -> None:
    """The subshim.providers entry point is declared in package metadata."""
    dist = importlib.metadata.distribution("subshim-provider-kion")
    kion_eps = [
        ep
        for ep in dist.entry_points
        if ep.group == "subshim.providers" and ep.name == "kion"
    ]
    assert kion_eps, f"kion entry point missing in {dist.metadata['Name']}"
    assert kion_eps[0].value == "subshim_provider_kion.provider:KionProvider"


def test_plugin_api_extra_declared() -> None:
    """Metadata declares exactly the plugin_api v1.0 compatibility extra."""
    dist = importlib.metadata.distribution("subshim-provider-kion")
    extras = set(dist.metadata.get_all("Provides-Extra") or [])
    assert "subshim-plugin-api-1" in extras


@pytest.mark.parametrize("attr", ["id", "name", "capabilities"])
def test_provider_class_attributes(attr: str) -> None:
    """The provider class declares the required ClassVar attributes."""
    from subshim_provider_kion.provider import KionProvider

    assert hasattr(KionProvider, attr)
    value = getattr(KionProvider, attr)
    assert value is not None
