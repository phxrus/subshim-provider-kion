"""Unit tests for the KION API helpers (no network, no real credentials)."""

from __future__ import annotations

from typing import Any

import pytest
from yandex_music import DownloadInfo

from subshim.core.models import Quality
from subshim_provider_kion import api


@pytest.fixture(autouse=True)
def _clean_kion_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        api.ENV_OAUTH_TOKEN,
        api.ENV_BASE_URL,
        api.ENV_BASE_URL_ALIAS,
        api.ENV_QUALITY,
        api.ENV_INCLUDE_UNAVAILABLE,
    ):
        monkeypatch.delenv(name, raising=False)


def _download_info(codec: str, bitrate: int, link: str | None) -> DownloadInfo:
    info = DownloadInfo(
        codec=codec,
        bitrate_in_kbps=bitrate,
        gain=False,
        preview=False,
        download_info_url="https://api.example/download-info",
        direct=True,
    )
    info.direct_link = link
    return info


def test_resolve_token_config_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(api.ENV_OAUTH_TOKEN, "env-token")
    assert api.resolve_token({}) == "env-token"
    assert api.resolve_token({"token": "config-token"}) == "config-token"
    monkeypatch.delenv(api.ENV_OAUTH_TOKEN)
    assert api.resolve_token({}) == ""


def test_resolve_base_url_default_and_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert api.resolve_base_url({}) == api.DEFAULT_BASE_URL
    assert api.DEFAULT_BASE_URL == "https://music.mts.ru/ya_proxy_api"

    monkeypatch.setenv(api.ENV_BASE_URL, "https://env.example/ya_proxy_api/")
    assert api.resolve_base_url({}) == "https://env.example/ya_proxy_api"

    monkeypatch.delenv(api.ENV_BASE_URL)
    monkeypatch.setenv(api.ENV_BASE_URL_ALIAS, "https://alias.example/api/")
    assert api.resolve_base_url({}) == "https://alias.example/api"


def test_resolve_base_url_config_precedence() -> None:
    assert api.resolve_base_url({"url": "https://url.example/"}) == (
        "https://url.example"
    )
    assert (
        api.resolve_base_url(
            {"url": "https://url.example/", "base_url": "https://top.example/"}
        )
        == "https://top.example"
    )
    assert (
        api.resolve_base_url(
            {
                "base_url": "https://top.example/",
                "extra": {"base_url": "https://extra.example/"},
            }
        )
        == "https://extra.example"
    )


def test_resolve_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    assert api.resolve_quality({}) == "MP3_320"
    assert api.resolve_quality({"extra": {"quality": "aac_256"}}) == "AAC_256"
    monkeypatch.setenv(api.ENV_QUALITY, "lossless")
    assert api.resolve_quality({}) == "LOSSLESS"
    assert api.resolve_quality({"extra": {"quality": "MP3_192"}}) == "MP3_192"


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, False),
        ({"extra": {"include_unavailable": True}}, True),
        ({"extra": {"include_unavailable": "true"}}, True),
        ({"extra": {"include_unavailable": "1"}}, True),
        ({"extra": {"include_unavailable": "false"}}, False),
        ({"extra": {"include_unavailable": False}}, False),
    ],
)
def test_resolve_include_unavailable(config: dict[str, Any], expected: bool) -> None:
    assert api.resolve_include_unavailable(config) is expected


def test_resolve_include_unavailable_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(api.ENV_INCLUDE_UNAVAILABLE, "TRUE")
    assert api.resolve_include_unavailable({}) is True
    assert (
        api.resolve_include_unavailable({"extra": {"include_unavailable": False}})
        is False
    )


def test_create_client_passes_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, token: str, *, base_url: str) -> None:
            created.append((token, base_url))

    monkeypatch.setattr(api, "ClientAsync", FakeClient)
    client = api.create_client("token", "https://music.mts.ru/ya_proxy_api")
    assert isinstance(client, FakeClient)
    assert created == [("token", "https://music.mts.ru/ya_proxy_api")]


def test_cover_url_variants() -> None:
    assert api.cover_url("avatars.yandex.net/get-music-content/a/b/%%") == (
        "https://avatars.yandex.net/get-music-content/a/b/1000x1000"
    )
    assert api.cover_url("https://cdn.example/cover/%%", size="200x200") == (
        "https://cdn.example/cover/200x200"
    )
    assert api.cover_url("//cdn.example/cover/%%") == (
        "https://cdn.example/cover/1000x1000"
    )
    assert api.cover_url("av/10994716/cover") == (
        "https://avatars.yandex.net/get-music-cover/av/10994716/cover/1000x1000"
    )
    assert api.cover_url("avatars/{size}/cover", size="200x200") == (
        "https://avatars.yandex.net/get-music-cover/avatars/200x200/cover"
    )
    assert api.cover_url("   ") == ""


@pytest.mark.parametrize(
    ("codec", "expected"),
    [
        ("flac", "audio/flac"),
        ("flac-mp4", "audio/flac"),
        ("mp3", "audio/mpeg"),
        ("aac", "audio/aac"),
        ("aac-mp4", "audio/aac"),
        ("he-aac", "audio/aac"),
        ("wav", "audio/wav"),
        ("unknown", "audio/mpeg"),
    ],
)
def test_content_type_for_codec(codec: str, expected: str) -> None:
    assert api.content_type_for_codec(codec) == expected


def test_preference_for_quality_enum() -> None:
    assert api.preference_for_quality(Quality.LOSSLESS, "MP3_320") == (
        api.QualityPreference(lossless=True, target_bitrate_kbps=None)
    )
    assert api.preference_for_quality(Quality.HIGH, "MP3_128") == (
        api.QualityPreference(lossless=False, target_bitrate_kbps=320)
    )
    assert api.preference_for_quality(Quality.MEDIUM, "MP3_320") == (
        api.QualityPreference(lossless=False, target_bitrate_kbps=192)
    )
    assert api.preference_for_quality(Quality.LOW, "MP3_320") == (
        api.QualityPreference(lossless=False, target_bitrate_kbps=96)
    )


def test_preference_for_quality_uses_configured_name() -> None:
    assert api.preference_for_quality(None, "AAC_256") == (
        api.QualityPreference(lossless=False, target_bitrate_kbps=256)
    )
    assert api.preference_for_quality(Quality.UNKNOWN, "LOSSLESS") == (
        api.QualityPreference(lossless=True, target_bitrate_kbps=None)
    )
    with pytest.raises(ValueError, match="Unknown KION quality"):
        api.preference_for_quality(None, "NOT_A_QUALITY")


def test_candidates_from_download_infos() -> None:
    infos = [
        _download_info("MP3", 320, "https://cdn.example/320.mp3"),
        _download_info("flac", 1411, "https://cdn.example/f.flac"),
        _download_info("mp3", 128, None),
    ]
    candidates = api.candidates_from_download_infos(infos)
    assert [c.codec for c in candidates] == ["mp3", "flac"]
    assert candidates[0].content_type == "audio/mpeg"
    assert candidates[1].content_type == "audio/flac"
    assert candidates[1].bitrate_kbps == 1411


def test_choose_stream_lossless_and_fallback() -> None:
    lossless = api.QualityPreference(lossless=True, target_bitrate_kbps=None)
    candidates = [
        api.StreamChoice("https://x/320.mp3", "mp3", 320, "audio/mpeg"),
        api.StreamChoice("https://x/f.flac", "flac", 1411, "audio/flac"),
    ]
    assert api.choose_stream(candidates, lossless) == candidates[1]
    assert api.choose_stream([candidates[0]], lossless) == candidates[0]
    assert api.choose_stream([], lossless) is None


def test_choose_stream_lossy_targets_do_not_exceed_when_possible() -> None:
    candidates = [
        api.StreamChoice("https://x/320.mp3", "mp3", 320, "audio/mpeg"),
        api.StreamChoice("https://x/192.mp3", "mp3", 192, "audio/mpeg"),
        api.StreamChoice("https://x/128.mp3", "mp3", 128, "audio/mpeg"),
    ]
    high = api.QualityPreference(lossless=False, target_bitrate_kbps=320)
    medium = api.QualityPreference(lossless=False, target_bitrate_kbps=192)
    low = api.QualityPreference(lossless=False, target_bitrate_kbps=96)
    assert api.choose_stream(candidates, high) == candidates[0]
    assert api.choose_stream(candidates, medium) == candidates[1]
    assert api.choose_stream(candidates, low) == candidates[2]
    only_high = api.QualityPreference(lossless=False, target_bitrate_kbps=96)
    assert api.choose_stream([candidates[0]], only_high) == candidates[0]


def test_choose_stream_prefers_lossy_for_non_lossless_request() -> None:
    preference = api.QualityPreference(lossless=False, target_bitrate_kbps=320)
    candidates = [
        api.StreamChoice("https://x/f.flac", "flac", 1411, "audio/flac"),
        api.StreamChoice("https://x/256.aac", "aac", 256, "audio/aac"),
    ]
    assert api.choose_stream(candidates, preference) == candidates[1]
    assert api.choose_stream([candidates[0]], preference) == candidates[0]
