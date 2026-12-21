"""KION Music API helpers built on top of the ``yandex-music`` library.

The library's ``ClientAsync`` accepts a ``base_url`` argument, so KION needs
no subclass or monkey-patch: it is the same client with the base URL pointed
at the KION proxy endpoint instead of ``https://api.music.yandex.net``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from subshim.core.models import Quality
from subshim.core.quality import LOSSLESS_CODECS, quality_rank
from yandex_music import ClientAsync

DEFAULT_BASE_URL = "https://music.mts.ru/ya_proxy_api"
DEFAULT_QUALITY = "MP3_320"

ENV_OAUTH_TOKEN = "SUBSHIM_KION_OAUTH_TOKEN"  # noqa: S105 - env var name, not a secret
ENV_BASE_URL = "SUBSHIM_KION_BASE_URL"
# Optional alias requested in the task; the config keys above are the
# yandex-provider-consistent way to configure it.
ENV_BASE_URL_ALIAS = "SUBSHIM_PROVIDER_KION__URL"
ENV_QUALITY = "SUBSHIM_KION_QUALITY"
ENV_INCLUDE_UNAVAILABLE = "SUBSHIM_KION_INCLUDE_UNAVAILABLE"

_AVATARS_COVER_TEMPLATE = "https://avatars.yandex.net/get-music-cover/{uri}/{size}"


def _first_string(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extra(config: dict[str, Any]) -> dict[str, Any]:
    raw = config.get("extra")
    return raw if isinstance(raw, dict) else {}


def resolve_token(config: dict[str, Any]) -> str:
    """OAuth token from config ``token`` or ``SUBSHIM_KION_OAUTH_TOKEN``."""
    return _first_string(config.get("token"), os.environ.get(ENV_OAUTH_TOKEN)) or ""


def resolve_base_url(config: dict[str, Any]) -> str:
    """API base URL from provider config, environment, or the KION default.

    Precedence: ``extra.base_url``, ``base_url``, ``url`` (the common upstream
    field), ``SUBSHIM_KION_BASE_URL``, ``SUBSHIM_PROVIDER_KION__URL``, then
    :data:`DEFAULT_BASE_URL`.
    """
    extra = _extra(config)
    value = _first_string(
        extra.get("base_url"),
        config.get("base_url"),
        config.get("url"),
        os.environ.get(ENV_BASE_URL),
        os.environ.get(ENV_BASE_URL_ALIAS),
    )
    return (value or DEFAULT_BASE_URL).rstrip("/")


def resolve_quality(config: dict[str, Any]) -> str:
    """Configured default quality name from ``extra.quality`` or env."""
    extra = _extra(config)
    value = _first_string(extra.get("quality"), os.environ.get(ENV_QUALITY))
    return (value or DEFAULT_QUALITY).upper()


def resolve_include_unavailable(config: dict[str, Any]) -> bool:
    """Whether unavailable tracks are included in listings."""
    extra = _extra(config)
    value = extra.get("include_unavailable")
    if value is None:
        value = os.environ.get(ENV_INCLUDE_UNAVAILABLE)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return False


def create_client(token: str, base_url: str) -> Any:
    """Create a ``yandex_music.ClientAsync`` pointed at ``base_url``."""
    return ClientAsync(token, base_url=base_url)


def cover_url(cover_uri: str, *, size: str = "1000x1000") -> str:
    """Build a fetchable cover URL from a KION/Yandex cover URI.

    The yandex-music library returns host/path URIs with a ``%%`` size
    placeholder (for example ``avatars.yandex.net/get-music-content/.../%%``).
    Older fixtures and the reference provider use a bare ``av/...`` path
    served by ``avatars.yandex.net/get-music-cover``. Both forms are handled.
    """
    raw = cover_uri.strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        return raw.replace("%%", size).replace("{size}", size)
    if raw.startswith("//"):
        return "https:" + raw.replace("%%", size).replace("{size}", size)

    host, sep, _path = raw.partition("/")
    expanded = raw.replace("%%", size).replace("{size}", size)
    if sep and "." in host:
        return f"https://{expanded}"
    if "{size}" in raw:
        return f"https://avatars.yandex.net/get-music-cover/{expanded}"
    return _AVATARS_COVER_TEMPLATE.format(uri=expanded, size=size)


def _is_lossless_codec(codec: str) -> bool:
    lower = codec.lower()
    return (
        lower in LOSSLESS_CODECS or lower.startswith("flac") or lower.startswith("alac")
    )


def content_type_for_codec(codec: str) -> str:
    """Map a KION/Yandex codec name to a media type for ``StreamHandle``."""
    lower = codec.strip().lower()
    if lower.startswith("flac"):
        return "audio/flac"
    if lower.startswith("alac"):
        return "audio/alac"
    if lower in {"mp3", "mpeg"}:
        return "audio/mpeg"
    if lower in {"aac", "aac-mp4", "he-aac", "he-aac-mp4"}:
        return "audio/aac"
    if lower == "wav":
        return "audio/wav"
    if lower in {"m4a", "mp4"}:
        return "audio/mp4"
    return "audio/mpeg"


@dataclass(frozen=True)
class QualityPreference:
    """What kind of stream the caller asked for."""

    lossless: bool
    target_bitrate_kbps: int | None


def preference_for_quality(
    quality: Quality | None, configured: str
) -> QualityPreference:
    """Resolve the requested ``Quality`` (or configured name) to a preference."""
    if quality is Quality.LOSSLESS:
        return QualityPreference(lossless=True, target_bitrate_kbps=None)
    if quality is Quality.HIGH:
        return QualityPreference(lossless=False, target_bitrate_kbps=320)
    if quality is Quality.MEDIUM:
        return QualityPreference(lossless=False, target_bitrate_kbps=192)
    if quality is Quality.LOW:
        return QualityPreference(lossless=False, target_bitrate_kbps=96)

    rank = quality_rank(configured)
    if rank is None:
        raise ValueError(f"Unknown KION quality: {configured!r}")
    lossless, bits = rank
    if lossless:
        return QualityPreference(lossless=True, target_bitrate_kbps=None)
    return QualityPreference(lossless=False, target_bitrate_kbps=max(1, bits // 1000))


@dataclass(frozen=True)
class StreamChoice:
    """A resolved stream URL plus the metadata we can honestly report."""

    url: str
    codec: str
    bitrate_kbps: int
    content_type: str


def candidates_from_download_infos(
    download_infos: Sequence[Any],
) -> list[StreamChoice]:
    """Turn ``yandex_music.DownloadInfo`` objects into stream candidates."""
    candidates: list[StreamChoice] = []
    for info in download_infos:
        url = getattr(info, "direct_link", None)
        codec = getattr(info, "codec", None)
        if not isinstance(url, str) or not url:
            continue
        if not isinstance(codec, str) or not codec:
            continue
        raw_bitrate = getattr(info, "bitrate_in_kbps", 0)
        bitrate = (
            raw_bitrate
            if isinstance(raw_bitrate, int) and not isinstance(raw_bitrate, bool)
            else 0
        )
        lowered = codec.strip().lower()
        candidates.append(
            StreamChoice(
                url=url,
                codec=lowered,
                bitrate_kbps=bitrate,
                content_type=content_type_for_codec(lowered),
            )
        )
    return candidates


def choose_stream(
    candidates: Sequence[StreamChoice], preference: QualityPreference
) -> StreamChoice | None:
    """Pick the best candidate for ``preference``; never fails, returns None
    only when there are no candidates at all."""
    if not candidates:
        return None
    if preference.lossless:
        lossless = [c for c in candidates if _is_lossless_codec(c.codec)]
        if lossless:
            return max(lossless, key=lambda c: c.bitrate_kbps)
        return max(candidates, key=lambda c: c.bitrate_kbps)

    lossy = [c for c in candidates if not _is_lossless_codec(c.codec)]
    pool = lossy or list(candidates)
    target = preference.target_bitrate_kbps or 320
    below = [c for c in pool if 0 < c.bitrate_kbps <= target]
    if below:
        return max(below, key=lambda c: c.bitrate_kbps)
    return min(pool, key=lambda c: c.bitrate_kbps)
