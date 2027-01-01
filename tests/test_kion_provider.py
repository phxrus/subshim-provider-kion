"""Behavioural tests for KionProvider with a mocked yandex-music client."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from subshim.core.models import Lyrics, LyricsLine, Quality
from subshim.core.provider import MusicProvider, ProviderFeature
from yandex_music import (
    Album as YAlbum,
    Artist as YArtist,
    Counts,
    Cover as YCover,
    DownloadInfo as YDownloadInfo,
    FileDownloadInfo,
    FileInfo,
    Playlist as YPlaylist,
    Search as YSearch,
    SearchResult as YSearchResult,
    Track as YTrack,
    TrackPosition,
    TrackShort,
    TracksList,
    User as YUser,
)
from yandex_music.exceptions import (
    BadRequestError,
    NotFoundError,
    UnauthorizedError,
    YandexMusicError,
)

from subshim_provider_kion import api
from subshim_provider_kion.provider import KionProvider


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


def _artist(artist_id: int = 10, name: str = "Artist One", **kwargs: Any) -> YArtist:
    return YArtist(id=artist_id, name=name, **kwargs)


def _album(album_id: int = 20, title: str = "Album One", **kwargs: Any) -> YAlbum:
    return YAlbum(id=album_id, title=title, **kwargs)


def _track(track_id: int = 1, **kwargs: Any) -> YTrack:
    defaults: dict[str, Any] = {
        "title": f"Track {track_id}",
        "artists": [_artist()],
        "albums": [_album()],
        "duration_ms": 240000,
        "available": True,
        "explicit": False,
    }
    defaults.update(kwargs)
    return YTrack(id=track_id, **defaults)


def _search(
    *,
    tracks: list[YTrack] | None = None,
    artists: list[YArtist] | None = None,
    albums: list[YAlbum] | None = None,
) -> YSearch:
    def block(type_: str, items: list[Any] | None) -> YSearchResult[Any] | None:
        if items is None:
            return None
        return YSearchResult(
            type=type_,
            total=len(items),
            per_page=20,
            order=0,
            results=items,
        )

    return YSearch(
        search_request_id="req",
        text="query",
        tracks=block("track", tracks),
        artists=block("artist", artists),
        albums=block("album", albums),
    )


def _download_info(codec: str, bitrate: int, link: str | None) -> YDownloadInfo:
    info = YDownloadInfo(
        codec=codec,
        bitrate_in_kbps=bitrate,
        gain=False,
        preview=False,
        download_info_url="https://api.example/download-info",
        direct=True,
    )
    info.direct_link = link
    return info


def _file_info(codec: str, url: str | None, bitrate: int = 0) -> FileInfo:
    if url is None:
        return FileInfo(download_info=None)
    return FileInfo(
        download_info=FileDownloadInfo(
            track_id="1",
            quality="lossless",
            codec=codec,
            bitrate=bitrate,
            transport="raw",
            url=url,
            urls=[],
        )
    )


def _make_provider(
    client: Any,
    *,
    config: dict[str, Any] | None = None,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> KionProvider:
    def default_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"audio-bytes", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler or default_handler))
    return KionProvider(config or {"token": "t"}, client=client, http_client=http)


def _mock_client(**attrs: Any) -> Any:
    client = MagicMock()
    for name, value in attrs.items():
        setattr(client, name, value)
    return client


def test_capabilities_mirror_yandex_reference() -> None:
    expected = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.SEARCH_OFFSETS,
            ProviderFeature.GET_TRACK,
            ProviderFeature.GET_ALBUM,
            ProviderFeature.GET_ARTIST,
            ProviderFeature.STREAM,
            ProviderFeature.COVER_ART,
            ProviderFeature.LIBRARY_TRACKS,
            ProviderFeature.PLAYLISTS,
            ProviderFeature.STARRED,
            ProviderFeature.LYRICS,
            ProviderFeature.SIMILAR_SONGS,
        }
    )
    assert KionProvider.capabilities == expected
    assert type(KionProvider.capabilities) is frozenset
    assert KionProvider.get_similar_songs is not MusicProvider.get_similar_songs
    assert KionProvider.id == "kion"
    assert KionProvider.name == "KION"


def test_capabilities_pass_testkit() -> None:
    try:
        from subshim.testkit.plugin import check_capabilities
    except ImportError:  # pragma: no cover - testkit optional
        pytest.skip("subshim[testkit] not installed, check_capabilities unavailable")
    check_capabilities(KionProvider)


@pytest.mark.asyncio
async def test_constructor_passes_token_and_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, token: str, *, base_url: str) -> None:
            created.append((token, base_url))

    monkeypatch.setattr(api, "ClientAsync", FakeClient)
    provider = KionProvider(
        {"token": "tok", "extra": {"base_url": "https://proxy.example/api/"}}
    )
    try:
        assert created == [("tok", "https://proxy.example/api")]
        assert provider._base_url == "https://proxy.example/api"
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_constructor_uses_env_token_and_url_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, token: str, *, base_url: str) -> None:
            created.append((token, base_url))

    monkeypatch.setattr(api, "ClientAsync", FakeClient)
    monkeypatch.setenv(api.ENV_OAUTH_TOKEN, "env-token")
    monkeypatch.setenv(api.ENV_BASE_URL_ALIAS, "https://alias.example/proxy/")
    provider = KionProvider({})
    try:
        assert created == [("env-token", "https://alias.example/proxy")]
    finally:
        await provider.close()


def test_constructor_rejects_unknown_quality() -> None:
    with pytest.raises(ValueError, match="Unknown KION quality"):
        KionProvider({"token": "t", "extra": {"quality": "SUPER_HQ"}})


@pytest.mark.asyncio
async def test_search_maps_tracks_and_filters_unavailable() -> None:
    first = _track(
        1,
        title="Track One",
        artists=[_artist(10, "Artist One"), _artist(11, "Artist Two")],
        albums=[
            _album(
                20,
                "Album One",
                year=2020,
                genre="Rock",
                cover_uri="avatars.yandex.net/get-music-content/a/b/%%",
                track_position=TrackPosition(volume=1, index=3),
            )
        ],
        isrc="US-ABC-12-34567",
    )
    unavailable = _track(2, title="Hidden", available=False)
    client = _mock_client(
        search=AsyncMock(return_value=_search(tracks=[first, unavailable]))
    )
    provider = _make_provider(
        client, config={"token": "t", "extra": {"include_unavailable": False}}
    )
    try:
        tracks = await provider.search("Queen", limit=20)
    finally:
        await provider.close()

    client.search.assert_awaited_once_with(
        "Queen", type_="track", page=0, nocorrect=False
    )
    assert len(tracks) == 1
    track = tracks[0]
    assert track.id == "kion:1"
    assert track.provider == "kion"
    assert track.title == "Track One"
    assert track.artist == "Artist One, Artist Two"
    assert track.album == "Album One"
    assert track.album_artist == "Artist One"
    assert track.duration_seconds == 240
    assert track.track_number == 3
    assert track.year == 2020
    assert track.genre == "Rock"
    assert track.cover_url == ("kion:cover:avatars.yandex.net/get-music-content/a/b/%%")
    assert track.explicit is False
    assert track.isrc == "US-ABC-12-34567"


@pytest.mark.asyncio
async def test_search_include_unavailable_and_limit() -> None:
    tracks = [_track(i, available=(i != 2)) for i in (1, 2, 3)]
    client = _mock_client(search=AsyncMock(return_value=_search(tracks=tracks)))
    provider = _make_provider(
        client, config={"token": "t", "extra": {"include_unavailable": True}}
    )
    try:
        all_tracks = await provider.search("q", limit=10)
        limited = await provider.search("q", limit=1)
        none = await provider.search("q", limit=0)
    finally:
        await provider.close()
    assert [t.id for t in all_tracks] == ["kion:1", "kion:2", "kion:3"]
    assert [t.id for t in limited] == ["kion:1"]
    assert none == []


@pytest.mark.asyncio
async def test_search_all_returns_tracks_artists_albums() -> None:
    raw_track = _track(1, artists=[_artist(10, "Artist One")])
    search = _search(
        tracks=[raw_track],
        artists=[_artist(11, "Artist Two")],
        albums=[_album(21, "Album Two")],
    )
    client = _mock_client(search=AsyncMock(return_value=search))
    provider = _make_provider(client)
    try:
        result = await provider.search_all("q", limit=5)
    finally:
        await provider.close()
    assert [t.id for t in result.tracks] == ["kion:1"]
    assert {a.id for a in result.artists} == {"kion:10", "kion:11"}
    assert {a.id for a in result.albums} == {"kion:20", "kion:21"}


@pytest.mark.asyncio
async def test_search_page_offsets_forward_to_type_search() -> None:
    captured: list[tuple[str, int]] = []

    async def fake_search(
        query: str, *, type_: str, page: int, nocorrect: bool
    ) -> YSearch:
        captured.append((type_, page))
        items = [_track(1, title="Track One")] if type_ == "track" else []
        return _search(tracks=items if type_ == "track" else None)

    client = _mock_client(search=fake_search)
    provider = _make_provider(client)
    try:
        result = await provider.search_page(
            "Queen",
            song_count=5,
            song_offset=10,
            artist_count=10,
            artist_offset=3,
            album_count=10,
            album_offset=7,
        )
    finally:
        await provider.close()

    assert ("track", 10) in captured
    assert ("artist", 3) in captured
    assert ("album", 7) in captured
    assert [t.id for t in result.tracks] == ["kion:1"]
    assert result.artists == []
    assert result.albums == []


@pytest.mark.asyncio
async def test_search_page_negative_offset_normalized() -> None:
    captured: list[int] = []

    async def fake_search(
        query: str, *, type_: str, page: int, nocorrect: bool
    ) -> YSearch:
        captured.append(page)
        return _search(tracks=[])

    client = _mock_client(search=fake_search)
    provider = _make_provider(client)
    try:
        await provider.search_page(
            "Q", song_count=5, song_offset=-3, artist_count=0, album_count=0
        )
    finally:
        await provider.close()

    assert captured == [0]


@pytest.mark.asyncio
async def test_search_page_count_zero_returns_empty_section() -> None:
    async def fake_search(
        query: str, *, type_: str, page: int, nocorrect: bool
    ) -> YSearch:
        return _search(tracks=[_track(1), _track(2)])

    client = _mock_client(search=fake_search)
    provider = _make_provider(client)
    try:
        result = await provider.search_page("Q", song_count=0)
    finally:
        await provider.close()

    assert result.tracks == []
    assert result.artists == []
    assert result.albums == []


@pytest.mark.asyncio
async def test_search_page_accepts_real_search_signature_and_trims_counts() -> None:
    """Regression: yandex-music 3.3.1 ClientAsync.search has no limit kwarg."""
    calls: list[tuple[str, int]] = []

    async def yandex_like_search(
        text: str,
        nocorrect: bool = False,
        type_: str = "all",
        page: int = 0,
        playlist_in_best: bool = True,
    ) -> YSearch:
        calls.append((type_, page))
        if type_ == "track":
            return _search(tracks=[_track(1), _track(2), _track(3)])
        if type_ == "artist":
            return _search(artists=[_artist(10, "Artist One"), _artist(11, "Two")])
        return _search(albums=[_album(20, "Album One"), _album(21, "Album Two")])

    client = _mock_client(search=yandex_like_search)
    provider = _make_provider(client)
    try:
        result = await provider.search_page(
            "Queen",
            song_count=2,
            song_offset=1,
            artist_count=1,
            artist_offset=2,
            album_count=1,
            album_offset=3,
        )
    finally:
        await provider.close()

    assert calls == [("track", 1), ("artist", 2), ("album", 3)]
    assert len(result.tracks) == 2
    assert len(result.artists) == 1
    assert len(result.albums) == 1


@pytest.mark.asyncio
async def test_blank_query_returns_empty_without_api_call() -> None:
    client = _mock_client(search=AsyncMock(return_value=_search(tracks=[])))
    provider = _make_provider(client)
    try:
        assert await provider.search("") == []
        assert await provider.search("   ") == []
        page = await provider.search_page("")
        blank_page = await provider.search_page("  ")
    finally:
        await provider.close()

    client.search.assert_not_awaited()
    assert page.tracks == [] and page.artists == [] and page.albums == []
    assert blank_page.tracks == [] and blank_page.artists == []
    assert blank_page.albums == []


@pytest.mark.asyncio
async def test_get_track_known_and_missing() -> None:
    raw = _track(1, title="Track One")
    client = _mock_client(tracks=AsyncMock(return_value=[raw]))
    provider = _make_provider(client)
    try:
        track = await provider.get_track("1")
        prefixed = await provider.get_track("kion:1")
    finally:
        await provider.close()
    assert track is not None and track.id == "kion:1"
    assert prefixed is not None and prefixed.id == "kion:1"
    assert client.tracks.await_args_list == [
        ((["1"],),),
        ((["1"],),),
    ]


@pytest.mark.asyncio
async def test_get_track_populates_album_and_primary_artist_ids() -> None:
    raw = _track(
        2192826,
        title="Track One",
        artists=[_artist(10, "Artist One"), _artist(11, "Artist Two")],
        albums=[_album(20, "Best 20-20")],
    )
    client = _mock_client(tracks=AsyncMock(return_value=[raw]))
    provider = _make_provider(client)
    try:
        track = await provider.get_track("2192826")
    finally:
        await provider.close()
    assert track is not None
    assert track.album == "Best 20-20"
    assert track.album_id == "20"
    assert track.artist_id == "10"
    assert track.artist == "Artist One, Artist Two"


@pytest.mark.asyncio
async def test_get_track_missing_ids_use_stable_name_fallbacks() -> None:
    raw = _track(
        2192826,
        title="Track One",
        artists=[YArtist(id=None, name="Artist One")],
        albums=[YAlbum(id=None, title="Best 20-20")],
    )
    client = _mock_client(tracks=AsyncMock(return_value=[raw]))
    provider = _make_provider(client)
    try:
        first = await provider.get_track("2192826")
        second = await provider.get_track("kion:2192826")
    finally:
        await provider.close()
    assert first is not None and second is not None
    assert first.album_id is not None
    assert first.album_id.startswith("album-name-")
    assert first.artist_id is not None
    assert first.artist_id.startswith("artist-name-")
    assert first.album_id == second.album_id
    assert first.artist_id == second.artist_id


@pytest.mark.asyncio
async def test_get_track_unknown_returns_none() -> None:
    not_found = AsyncMock(side_effect=NotFoundError("not found"))
    client = _mock_client(tracks=not_found)
    provider = _make_provider(client)
    try:
        assert await provider.get_track("404") is None
        assert await provider.get_track("") is None
    finally:
        await provider.close()
    assert not_found.await_count == 1


@pytest.mark.asyncio
async def test_get_album_maps_tracks_and_filters_unavailable() -> None:
    available = _track(1, title="Track One", albums=[])
    unavailable = _track(2, title="Hidden", available=False, albums=[])
    raw_album = _album(
        20,
        "Album One",
        artists=[_artist(10, "Artist One")],
        year=2020,
        genre="Rock",
        cover_uri="avatars.yandex.net/get-music-content/a/b/%%",
        track_count=2,
        duration_ms=420000,
        volumes=[[available, unavailable]],
    )
    client = _mock_client(albums_with_tracks=AsyncMock(return_value=raw_album))
    provider = _make_provider(
        client, config={"token": "t", "extra": {"include_unavailable": False}}
    )
    try:
        album = await provider.get_album("kion:20")
    finally:
        await provider.close()
    client.albums_with_tracks.assert_awaited_once_with("20")
    assert album is not None
    assert album.id == "kion:20"
    assert album.provider == "kion"
    assert album.title == "Album One"
    assert album.artist == "Artist One"
    assert album.artist_id == "kion:10"
    assert album.year == 2020
    assert album.genre == "Rock"
    assert album.cover_url == ("kion:cover:avatars.yandex.net/get-music-content/a/b/%%")
    assert album.track_count == 2
    assert album.duration_seconds == 420
    assert len(album.tracks) == 1
    track = album.tracks[0]
    assert track.id == "kion:1"
    assert track.album == "Album One"
    assert track.album_id == "20"
    assert track.artist_id == "10"
    assert track.cover_url == album.cover_url


@pytest.mark.asyncio
async def test_get_album_missing_ids_use_stable_name_fallbacks() -> None:
    raw_track = _track(
        1,
        title="Track One",
        artists=[YArtist(id=None, name="Artist One")],
        albums=[],
    )
    raw_album = YAlbum(
        id=None,
        title="Best 20-20",
        artists=[YArtist(id=None, name="Artist One")],
        volumes=[[raw_track]],
    )
    client = _mock_client(
        albums_with_tracks=AsyncMock(return_value=raw_album),
    )
    provider = _make_provider(client)
    try:
        album = await provider.get_album("2192826")
    finally:
        await provider.close()
    assert album is not None
    assert album.id.startswith("kion:album-name-")
    assert album.artist == "Artist One"
    assert album.artist_id is not None
    assert album.artist_id.startswith("kion:artist-name-")
    assert len(album.tracks) == 1
    track = album.tracks[0]
    assert track.album == "Best 20-20"
    assert track.album_id == album.id.removeprefix("kion:")
    assert track.artist_id == album.artist_id.removeprefix("kion:")


@pytest.mark.asyncio
async def test_get_album_unknown_returns_none() -> None:
    not_found = AsyncMock(side_effect=NotFoundError("not found"))
    client = _mock_client(albums_with_tracks=not_found)
    provider = _make_provider(client)
    try:
        assert await provider.get_album("missing") is None
        assert await provider.get_album("") is None
    finally:
        await provider.close()
    assert not_found.await_count == 1


@pytest.mark.asyncio
async def test_get_artist_numeric_and_missing() -> None:
    raw = _artist(
        10,
        "Artist One",
        genres=["Rock"],
        counts=Counts(tracks=5, direct_albums=2, also_albums=1, also_tracks=0),
        cover=YCover(uri="avatars.yandex.net/get-music-content/a/b/%%"),
    )
    client = _mock_client(
        artists=AsyncMock(return_value=[raw]),
        artists_direct_albums=AsyncMock(return_value=SimpleNamespace(albums=[])),
    )
    provider = _make_provider(client)
    try:
        artist = await provider.get_artist("kion:10")
    finally:
        await provider.close()
    assert artist is not None
    assert artist.id == "kion:10"
    assert artist.provider == "kion"
    assert artist.name == "Artist One"
    assert artist.genres == ["Rock"]
    assert artist.album_count == 2
    assert artist.track_count == 5
    assert artist.cover_url == (
        "kion:cover:avatars.yandex.net/get-music-content/a/b/%%"
    )

    missing_client = _mock_client(
        artists=AsyncMock(side_effect=NotFoundError("not found")),
        artists_direct_albums=AsyncMock(),
    )
    missing_provider = _make_provider(missing_client)
    try:
        assert await missing_provider.get_artist("999") is None
        assert await missing_provider.get_artist("") is None
    finally:
        await missing_provider.close()


@pytest.mark.asyncio
async def test_get_artist_legacy_name_lookup() -> None:
    search = _search(artists=[_artist(10, "Artist One")])
    client = _mock_client(search=AsyncMock(return_value=search))
    provider = _make_provider(client)
    try:
        artist = await provider.get_artist("artist one")
        missing = await provider.get_artist("Nobody")
    finally:
        await provider.close()
    assert artist is not None
    assert artist.id == "kion:10"
    assert missing is None


@pytest.mark.asyncio
async def test_get_artist_missing_id_uses_stable_name_fallback() -> None:
    search = _search(artists=[YArtist(id=None, name="Artist One")])
    client = _mock_client(search=AsyncMock(return_value=search))
    provider = _make_provider(client)
    try:
        artist = await provider.get_artist("artist one")
    finally:
        await provider.close()
    assert artist is not None
    assert artist.id.startswith("kion:artist-name-")


@pytest.mark.asyncio
async def test_get_artist_attaches_direct_albums() -> None:
    raw = _artist(10, "Artist One")
    albums = [
        _album(20, "Album One", artists=[_artist(10, "Artist One")]),
        _album(21, "Album Two", artists=[_artist(10, "Artist One")]),
    ]
    client = _mock_client(
        artists=AsyncMock(return_value=[raw]),
        artists_direct_albums=AsyncMock(return_value=SimpleNamespace(albums=albums)),
    )
    provider = _make_provider(client)
    try:
        artist = await provider.get_artist("kion:10")
    finally:
        await provider.close()
    client.artists_direct_albums.assert_awaited_once_with("10", page=0, page_size=20)
    assert artist is not None
    assert [album.id for album in artist.albums] == ["kion:20", "kion:21"]
    assert artist.albums[0].title == "Album One"
    assert artist.albums[0].artist_id == "kion:10"


@pytest.mark.asyncio
async def test_get_artist_albums_error_still_returns_artist() -> None:
    raw = _artist(10, "Artist One")
    client = _mock_client(
        artists=AsyncMock(return_value=[raw]),
        artists_direct_albums=AsyncMock(side_effect=NotFoundError("no albums")),
    )
    provider = _make_provider(client)
    try:
        artist = await provider.get_artist("10")
    finally:
        await provider.close()
    assert artist is not None
    assert artist.name == "Artist One"
    assert artist.albums == []


@pytest.mark.asyncio
async def test_get_artist_albums_accepts_bare_list() -> None:
    raw = _artist(10, "Artist One")
    client = _mock_client(
        artists=AsyncMock(return_value=[raw]),
        artists_direct_albums=AsyncMock(
            return_value=[_album(20, "Album One", artists=[raw])]
        ),
    )
    provider = _make_provider(client)
    try:
        artist = await provider.get_artist("10")
    finally:
        await provider.close()
    assert artist is not None
    assert [album.id for album in artist.albums] == ["kion:20"]


@pytest.mark.asyncio
async def test_get_all_artists_unique_and_numeric_only() -> None:
    raw_tracks = [
        _track(1, artists=[_artist(100, "Artist One")]),
        _track(2, artists=[_artist(100, "artist one ")]),
        _track(3, artists=[YArtist(name="No Id")]),
        _track(4, artists=[_artist(101, "Artist Two")], available=False),
    ]
    client = _mock_client(search=AsyncMock(return_value=_search(tracks=raw_tracks)))
    provider = _make_provider(client)
    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()
    client.search.assert_awaited_once_with("", type_="track", page=0, nocorrect=False)
    assert [a.id for a in artists] == ["kion:100"]
    assert artists[0].name == "Artist One"


@pytest.mark.asyncio
async def test_get_all_artists_falls_back_to_chart_on_bad_request() -> None:
    chart = SimpleNamespace(
        chart=SimpleNamespace(
            tracks=[
                TrackShort(
                    id="1", timestamp="2020-01-01T00:00:00+00:00", album_id="20"
                ),
                TrackShort(
                    id="2", timestamp="2020-01-01T00:00:00+00:00", album_id="20"
                ),
            ]
        )
    )
    chart_tracks = [
        _track(1, artists=[_artist(100, "Artist One")]),
        _track(2, artists=[_artist(101, "Artist Two")]),
    ]
    client = _mock_client(
        search=AsyncMock(side_effect=BadRequestError("text is empty")),
        chart=AsyncMock(return_value=chart),
        tracks=AsyncMock(return_value=chart_tracks),
    )
    provider = _make_provider(client)
    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    client.search.assert_awaited_once_with("", type_="track", page=0, nocorrect=False)
    client.chart.assert_awaited_once_with()
    client.tracks.assert_awaited_once_with(["1:20", "2:20"])
    assert [a.id for a in artists] == ["kion:100", "kion:101"]
    assert [a.name for a in artists] == ["Artist One", "Artist Two"]


@pytest.mark.asyncio
async def test_get_all_artists_empty_when_chart_unavailable() -> None:
    client = _mock_client(
        search=AsyncMock(side_effect=BadRequestError("text is empty")),
        chart=AsyncMock(side_effect=YandexMusicError("chart unavailable")),
        tracks=AsyncMock(),
    )
    provider = _make_provider(client)
    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    client.search.assert_awaited_once_with("", type_="track", page=0, nocorrect=False)
    client.chart.assert_awaited_once_with()
    client.tracks.assert_not_awaited()
    assert artists == []


@pytest.mark.asyncio
async def test_open_stream_high_quality_picks_best_lossy() -> None:
    infos = [
        _download_info("mp3", 320, "https://cdn.example/320.mp3"),
        _download_info("mp3", 128, "https://cdn.example/128.mp3"),
    ]
    client = _mock_client(
        tracks_file_info=AsyncMock(return_value=None),
        tracks_download_info=AsyncMock(return_value=infos),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://cdn.example/320.mp3"
        return httpx.Response(200, content=b"mp3-bytes", request=request)

    provider = _make_provider(client, handler=handler)
    try:
        handle = await provider.open_stream("1", quality=Quality.HIGH)
        chunks = [chunk async for chunk in handle]
    finally:
        await provider.close()
    client.tracks_file_info.assert_awaited_once_with(
        "1",
        quality="lossless",
        codecs=["flac", "mp3"],
        transport="raw",
    )
    client.tracks_download_info.assert_awaited_once_with("1", get_direct_links=True)
    assert b"".join(chunks) == b"mp3-bytes"
    assert handle.content_type == "audio/mpeg"
    assert handle.content_length == 9


@pytest.mark.asyncio
async def test_open_stream_lossless_via_file_info() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(
            return_value=_file_info("flac", "https://cdn.example/f.flac")
        ),
        tracks_download_info=AsyncMock(),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://cdn.example/f.flac"
        return httpx.Response(200, content=b"flac-bytes", request=request)

    provider = _make_provider(client, handler=handler)
    try:
        handle = await provider.open_stream("kion:1", quality=Quality.LOSSLESS)
        chunks = [chunk async for chunk in handle]
    finally:
        await provider.close()
    client.tracks_file_info.assert_awaited_once_with(
        "1",
        quality="lossless",
        codecs=["flac", "mp3"],
        transport="raw",
    )
    client.tracks_download_info.assert_not_awaited()
    assert b"".join(chunks) == b"flac-bytes"
    assert handle.content_type == "audio/flac"


@pytest.mark.asyncio
async def test_open_stream_lossless_falls_back_when_file_info_denied() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(side_effect=UnauthorizedError("plus only")),
        tracks_download_info=AsyncMock(
            return_value=[_download_info("mp3", 320, "https://cdn.example/320.mp3")]
        ),
    )
    provider = _make_provider(client)
    try:
        handle = await provider.open_stream("1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()
    assert handle.content_type == "audio/mpeg"


@pytest.mark.asyncio
async def test_open_stream_lossless_download_info_flac_mp4() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(return_value=_file_info("aac", None)),
        tracks_download_info=AsyncMock(
            return_value=[
                _download_info("flac-mp4", 0, "https://cdn.example/f.m4a"),
                _download_info("mp3", 320, "https://cdn.example/320.mp3"),
            ]
        ),
    )
    provider = _make_provider(client)
    try:
        handle = await provider.open_stream("1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()
    assert handle.content_type == "audio/flac"


@pytest.mark.asyncio
async def test_open_stream_uses_configured_quality_when_unset() -> None:
    infos = [
        _download_info("mp3", 320, "https://cdn.example/320.mp3"),
        _download_info("aac", 256, "https://cdn.example/256.aac"),
    ]
    client = _mock_client(
        tracks_file_info=AsyncMock(return_value=None),
        tracks_download_info=AsyncMock(return_value=infos),
    )
    provider = _make_provider(
        client, config={"token": "t", "extra": {"quality": "AAC_256"}}
    )
    try:
        handle = await provider.open_stream("1")
    finally:
        await provider.close()
    assert handle.content_type == "audio/aac"


@pytest.mark.asyncio
async def test_open_stream_no_download_info_raises() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(return_value=None),
        tracks_download_info=AsyncMock(return_value=[]),
    )
    provider = _make_provider(client)
    try:
        with pytest.raises(ValueError, match="No download info"):
            await provider.open_stream("1")
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_open_stream_direct_link_failure_raises() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(return_value=None),
        tracks_download_info=AsyncMock(
            return_value=[_download_info("mp3", 320, "https://cdn.example/broken.mp3")]
        ),
    )
    provider = _make_provider(
        client,
        handler=lambda request: httpx.Response(500, request=request),
    )
    try:
        with pytest.raises(ValueError, match="Direct link fetch failed 500"):
            await provider.open_stream("1")
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_open_stream_prefers_signed_file_info_for_lossy() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(
            return_value=_file_info(
                "mp3", "https://strm-m9.example/track.mp3", bitrate=320
            )
        ),
        tracks_download_info=AsyncMock(),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://strm-m9.example/track.mp3"
        return httpx.Response(200, content=b"signed-mp3", request=request)

    provider = _make_provider(client, handler=handler)
    try:
        handle = await provider.open_stream("kion:1", quality=Quality.HIGH)
        chunks = [chunk async for chunk in handle]
    finally:
        await provider.close()
    client.tracks_file_info.assert_awaited_once_with(
        "1",
        quality="lossless",
        codecs=["flac", "mp3"],
        transport="raw",
    )
    client.tracks_download_info.assert_not_awaited()
    assert b"".join(chunks) == b"signed-mp3"
    assert handle.content_type == "audio/mpeg"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "quality",
        "configured",
        "file_codec",
        "file_bitrate",
        "expected_url",
        "uses_download_info",
    ),
    [
        pytest.param(
            None,
            "MP3_128",
            "mp3",
            320,
            "https://cdn.example/128.mp3",
            True,
            id="mp3-128-rejects-320",
        ),
        pytest.param(
            None,
            "MP3_320",
            "mp3",
            320,
            "https://strm-m9.example/track.mp3",
            False,
            id="mp3-320-accepts-file-info",
        ),
        pytest.param(
            Quality.HIGH,
            "MP3_128",
            "flac",
            1411,
            "https://cdn.example/320.mp3",
            True,
            id="high-rejects-flac",
        ),
        pytest.param(
            Quality.MEDIUM,
            "MP3_320",
            "mp3",
            320,
            "https://cdn.example/192.mp3",
            True,
            id="request-precedes-configured",
        ),
    ],
)
async def test_open_stream_file_info_honors_quality_preference(
    quality: Quality | None,
    configured: str,
    file_codec: str,
    file_bitrate: int,
    expected_url: str,
    uses_download_info: bool,
) -> None:
    """Item 417 regression: file-info variants must match the preference."""
    client = _mock_client(
        tracks_file_info=AsyncMock(
            return_value=_file_info(
                file_codec,
                f"https://strm-m9.example/track.{file_codec}",
                bitrate=file_bitrate,
            )
        ),
        tracks_download_info=AsyncMock(
            return_value=[
                _download_info("mp3", 128, "https://cdn.example/128.mp3"),
                _download_info("mp3", 192, "https://cdn.example/192.mp3"),
                _download_info("mp3", 320, "https://cdn.example/320.mp3"),
            ]
        ),
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=b"audio", request=request)

    provider = _make_provider(
        client,
        config={"token": "t", "extra": {"quality": configured}},
        handler=handler,
    )
    try:
        handle = await provider.open_stream("kion:1", quality=quality)
        chunks = [chunk async for chunk in handle]
    finally:
        await provider.close()

    assert b"".join(chunks) == b"audio"
    assert requested == [expected_url]
    client.tracks_file_info.assert_awaited_once_with(
        "1",
        quality="lossless",
        codecs=["flac", "mp3"],
        transport="raw",
    )
    if uses_download_info:
        client.tracks_download_info.assert_awaited_once_with("1", get_direct_links=True)
    else:
        client.tracks_download_info.assert_not_awaited()


@pytest.mark.parametrize(
    ("name", "lossless", "target"),
    [
        ("AAC_64", False, 64),
        ("AAC_192", False, 192),
        ("AAC_256", False, 256),
        ("MP3_128", False, 128),
        ("MP3_192", False, 192),
        ("MP3_256", False, 256),
        ("MP3_320", False, 320),
        ("FLAC", True, None),
        ("LOSSLESS", True, None),
    ],
)
def test_quality_name_maps_to_preference(
    name: str, lossless: bool, target: int | None
) -> None:
    preference = api.preference_for_quality(None, name)
    assert preference.lossless is lossless
    assert preference.target_bitrate_kbps == target


@pytest.mark.asyncio
async def test_open_stream_file_info_rejects_unknown_codec_and_falls_back() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(
            return_value=_file_info("wav", "https://strm-m9.example/track.wav")
        ),
        tracks_download_info=AsyncMock(
            return_value=[_download_info("mp3", 320, "https://cdn.example/320.mp3")]
        ),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://cdn.example/320.mp3"
        return httpx.Response(200, content=b"fallback-mp3", request=request)

    provider = _make_provider(client, handler=handler)
    try:
        handle = await provider.open_stream("1", quality=Quality.HIGH)
    finally:
        await provider.close()
    assert handle.content_type == "audio/mpeg"


@pytest.mark.asyncio
async def test_file_info_choice_normalizes_codec_and_rejects_bool_bitrate() -> None:
    client = _mock_client(
        tracks_file_info=AsyncMock(
            return_value=_file_info("FLAC", "https://strm-m9.example/track.flac", True)
        )
    )
    provider = _make_provider(client)
    try:
        choice = await provider._file_info_choice(
            "1", api.QualityPreference(lossless=True, target_bitrate_kbps=None)
        )
    finally:
        await provider.close()
    assert choice is not None
    assert choice.url == "https://strm-m9.example/track.flac"
    assert choice.codec == "flac"
    assert choice.bitrate_kbps == 0
    assert choice.content_type == "audio/flac"


@pytest.mark.asyncio
async def test_get_cover_builds_url_and_strips_prefixes() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=b"cover-bytes", request=request)

    provider = _make_provider(_mock_client(), handler=handler)
    try:
        data = await provider.get_cover(
            "kion:cover:avatars.yandex.net/get-music-content/a/b/%%"
        )
        legacy = await provider.get_cover("cover:av/10994716/cover")
        empty = await provider.get_cover("kion:cover:")
    finally:
        await provider.close()
    assert data == b"cover-bytes"
    assert legacy == b"cover-bytes"
    assert empty is None
    assert requested == [
        "https://avatars.yandex.net/get-music-content/a/b/1000x1000",
        "https://avatars.yandex.net/get-music-cover/av/10994716/cover/1000x1000",
    ]


@pytest.mark.asyncio
async def test_get_cover_404_and_error() -> None:
    provider = _make_provider(
        _mock_client(),
        handler=lambda request: httpx.Response(404, request=request),
    )
    try:
        assert await provider.get_cover("av/1") is None
    finally:
        await provider.close()

    failing = _make_provider(
        _mock_client(),
        handler=lambda request: httpx.Response(500, request=request),
    )
    try:
        with pytest.raises(ValueError, match="Cover fetch failed 500"):
            await failing.get_cover("av/1")
    finally:
        await failing.close()


def _playlist(
    *,
    kind: int = 7,
    uid: int = 123,
    tracks: list[Any] | None = None,
    track_count: int = 2,
) -> YPlaylist:
    return YPlaylist(
        uid=uid,
        kind=kind,
        title="My Playlist",
        description="My description",
        owner=YUser(uid=uid),
        visibility="public",
        track_count=track_count,
        duration_ms=120000,
        cover=YCover(uri="avatars.yandex.net/get-music-content/a/b/%%"),
        tracks=tracks or [],
    )


@pytest.mark.asyncio
async def test_get_playlists_maps_list() -> None:
    client = _mock_client(
        account_uid=123,
        users_playlists_list=AsyncMock(return_value=[_playlist()]),
    )
    provider = _make_provider(client)
    try:
        playlists = await provider.get_playlists()
    finally:
        await provider.close()
    client.users_playlists_list.assert_awaited_once_with(user_id=123)
    assert len(playlists) == 1
    playlist = playlists[0]
    assert playlist.id == "kion:123:7"
    assert playlist.provider == "kion"
    assert playlist.name == "My Playlist"
    assert playlist.comment == "My description"
    assert playlist.owner == "123"
    assert playlist.public is True
    assert playlist.song_count == 2
    assert playlist.duration_seconds == 120
    assert playlist.cover_url == (
        "kion:cover:avatars.yandex.net/get-music-content/a/b/%%"
    )
    assert playlist.entries == []


@pytest.mark.asyncio
async def test_get_playlists_without_uid_returns_empty() -> None:
    init = AsyncMock(return_value=None)
    client = _mock_client(account_uid=None, init=init, users_playlists_list=AsyncMock())
    provider = _make_provider(client)
    try:
        assert await provider.get_playlists() == []
        assert await provider.get_starred() == []
        assert await provider.get_playlist("7") is None
    finally:
        await provider.close()
    init.assert_awaited()
    client.users_playlists_list.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_playlist_fetches_and_maps_entries() -> None:
    shorts = [
        TrackShort(id="1", timestamp="2020-01-01T00:00:00+00:00", album_id="20"),
        TrackShort(id="2", timestamp="2020-01-01T00:00:00+00:00", album_id="20"),
    ]
    full_tracks = [
        _track(1, title="Track One"),
        _track(2, title="Hidden", available=False),
    ]
    client = _mock_client(
        account_uid=123,
        users_playlists=AsyncMock(return_value=_playlist(tracks=shorts)),
        tracks=AsyncMock(return_value=full_tracks),
    )
    provider = _make_provider(client)
    try:
        playlist = await provider.get_playlist("kion:123:7")
    finally:
        await provider.close()
    client.users_playlists.assert_awaited_once_with(kind=7, user_id=123)
    client.tracks.assert_awaited_once_with(["1:20", "2:20"])
    assert playlist is not None
    assert playlist.id == "kion:123:7"
    assert len(playlist.entries) == 1
    assert playlist.entries[0].id == "kion:1"
    assert playlist.entries[0].album_id == "20"
    assert playlist.entries[0].artist_id == "10"


@pytest.mark.asyncio
async def test_get_playlist_entries_missing_ids_use_stable_name_fallbacks() -> None:
    shorts = [
        TrackShort(id="1", timestamp="2020-01-01T00:00:00+00:00", album_id="20"),
    ]
    full_tracks = [
        _track(
            1,
            title="Track One",
            artists=[YArtist(id=None, name="Artist One")],
            albums=[YAlbum(id=None, title="Best 20-20")],
        ),
    ]
    client = _mock_client(
        account_uid=123,
        users_playlists=AsyncMock(return_value=_playlist(tracks=shorts)),
        tracks=AsyncMock(return_value=full_tracks),
    )
    provider = _make_provider(client)
    try:
        playlist = await provider.get_playlist("kion:123:7")
    finally:
        await provider.close()
    assert playlist is not None
    assert len(playlist.entries) == 1
    entry = playlist.entries[0]
    assert entry.album == "Best 20-20"
    assert entry.album_id is not None
    assert entry.album_id.startswith("album-name-")
    assert entry.artist_id is not None
    assert entry.artist_id.startswith("artist-name-")


@pytest.mark.asyncio
async def test_get_playlist_owner_kind_and_bare_kind() -> None:
    client = _mock_client(
        account_uid=123,
        users_playlists=AsyncMock(
            return_value=_playlist(kind=8, uid=555, track_count=0)
        ),
        tracks=AsyncMock(return_value=[]),
    )
    provider = _make_provider(client)
    try:
        by_owner = await provider.get_playlist("kion:555:8")
        by_kind = await provider.get_playlist("8")
        missing = await provider.get_playlist("kion:")
    finally:
        await provider.close()
    assert by_owner is not None
    assert by_kind is not None
    assert missing is None
    assert client.users_playlists.await_args_list[0].kwargs == {
        "kind": 8,
        "user_id": 555,
    }
    assert client.users_playlists.await_args_list[1].kwargs == {
        "kind": 8,
        "user_id": 123,
    }


@pytest.mark.asyncio
async def test_get_playlist_not_found_returns_none() -> None:
    client = _mock_client(
        account_uid=123,
        users_playlists=AsyncMock(side_effect=NotFoundError("not found")),
    )
    provider = _make_provider(client)
    try:
        assert await provider.get_playlist("123:404") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_starred_maps_liked_tracks() -> None:
    liked = TracksList(
        uid=123,
        revision=1,
        tracks=[
            TrackShort(id="1", timestamp="2020-01-01T00:00:00+00:00", album_id="20"),
            TrackShort(id="2", timestamp="2020-01-01T00:00:00+00:00", album_id="20"),
        ],
    )
    client = _mock_client(
        account_uid=123,
        users_likes_tracks=AsyncMock(return_value=liked),
        tracks=AsyncMock(
            return_value=[
                _track(1),
                _track(2, available=False),
            ]
        ),
    )
    provider = _make_provider(client)
    try:
        starred = await provider.get_starred()
    finally:
        await provider.close()
    client.users_likes_tracks.assert_awaited_once_with(user_id=123)
    client.tracks.assert_awaited_once_with(["1:20", "2:20"])
    assert [t.id for t in starred] == ["kion:1"]


@pytest.mark.asyncio
async def test_star_and_unstar_are_idempotent() -> None:
    add = AsyncMock(return_value=True)
    remove = AsyncMock(return_value=True)
    client = _mock_client(
        account_uid=123,
        users_likes_tracks_add=add,
        users_likes_tracks_remove=remove,
    )
    provider = _make_provider(client)
    try:
        await provider.star("kion:1")
        await provider.star("kion:1")
        await provider.unstar("kion:1")
        await provider.unstar("kion:1")
        await provider.star("")
    finally:
        await provider.close()
    assert add.await_args_list == [
        (("1",), {"user_id": 123}),
        (("1",), {"user_id": 123}),
    ]
    assert remove.await_args_list == [
        (("1",), {"user_id": 123}),
        (("1",), {"user_id": 123}),
    ]


@pytest.mark.asyncio
async def test_star_without_uid_noops() -> None:
    add = AsyncMock()
    init = AsyncMock(return_value=None)
    client = _mock_client(
        account_uid=None,
        init=init,
        users_likes_tracks_add=add,
    )
    provider = _make_provider(client)
    try:
        await provider.star("1")
    finally:
        await provider.close()
    add.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_lyrics_lrc_synced() -> None:
    lrc = "[ar:Artist]\n[00:01.50] Hello\n[00:02.000] World\n"
    raw = SimpleNamespace(fetch_lyrics_async=AsyncMock(return_value=lrc))
    client = _mock_client(tracks_lyrics=AsyncMock(return_value=raw))
    provider = _make_provider(client)
    try:
        lyrics = await provider.get_lyrics("kion:1")
    finally:
        await provider.close()
    client.tracks_lyrics.assert_awaited_once_with("1", format_="LRC")
    assert lyrics == Lyrics(
        synced=True,
        lines=[
            LyricsLine(text="Hello", start=1500),
            LyricsLine(text="World", start=2000),
        ],
    )


@pytest.mark.asyncio
async def test_get_lyrics_plain_fallback() -> None:
    plain = SimpleNamespace(fetch_lyrics_async=AsyncMock(return_value="Hello world"))
    raw = AsyncMock(side_effect=[None, plain])
    client = _mock_client(tracks_lyrics=raw)
    provider = _make_provider(client)
    try:
        lyrics = await provider.get_lyrics("1")
    finally:
        await provider.close()
    assert raw.await_args_list[0].kwargs == {"format_": "LRC"}
    assert raw.await_args_list[1].kwargs == {"format_": "TEXT"}
    assert lyrics == Lyrics(synced=False, lines=[LyricsLine(text="Hello world")])


@pytest.mark.asyncio
async def test_get_lyrics_missing_or_empty_returns_none() -> None:
    client = _mock_client(tracks_lyrics=AsyncMock(side_effect=NotFoundError("missing")))
    provider = _make_provider(client)
    try:
        assert await provider.get_lyrics("1") is None
        assert await provider.get_lyrics("") is None
    finally:
        await provider.close()

    empty = _mock_client(
        tracks_lyrics=AsyncMock(
            return_value=SimpleNamespace(fetch_lyrics_async=AsyncMock(return_value=""))
        )
    )
    empty_provider = _make_provider(empty)
    try:
        assert await empty_provider.get_lyrics("1") is None
    finally:
        await empty_provider.close()


@pytest.mark.asyncio
async def test_get_similar_songs_for_track_filters_unavailable_and_honors_count() -> (
    None
):
    raw_tracks = [
        _track(2, title="Similar One"),
        _track(3, title="Hidden", available=False),
        _track(4, title="Similar Two"),
        _track(5, title="Similar Three"),
    ]
    client = _mock_client(
        tracks_similar=AsyncMock(
            return_value=SimpleNamespace(similar_tracks=raw_tracks)
        )
    )
    provider = _make_provider(client)
    try:
        tracks = await provider.get_similar_songs("kion:1", count=2)
        prefixed = await provider.get_similar_songs("kion:track:1", count=2)
        unknown_kind = await provider.get_similar_songs("kion:weird:1", count=2)
    finally:
        await provider.close()
    assert [t.id for t in tracks] == ["kion:2", "kion:4"]
    assert [t.id for t in prefixed] == ["kion:2", "kion:4"]
    assert [t.id for t in unknown_kind] == ["kion:2", "kion:4"]
    assert [c.args for c in client.tracks_similar.await_args_list] == [
        ("1",),
        ("1",),
        ("1",),
    ]


@pytest.mark.asyncio
async def test_get_similar_songs_include_unavailable_and_bare_list() -> None:
    raw_tracks = [
        _track(2, title="Similar One"),
        _track(3, title="Hidden", available=False),
    ]
    client = _mock_client(tracks_similar=AsyncMock(return_value=raw_tracks))
    provider = _make_provider(
        client, config={"token": "t", "extra": {"include_unavailable": True}}
    )
    try:
        tracks = await provider.get_similar_songs("track:1")
    finally:
        await provider.close()
    assert [t.id for t in tracks] == ["kion:2", "kion:3"]


@pytest.mark.asyncio
async def test_get_similar_songs_for_artist() -> None:
    raw_tracks = [
        _track(7, title="Artist Track"),
        _track(8, title="Unavailable", available=False),
    ]
    client = _mock_client(
        artists_tracks=AsyncMock(return_value=SimpleNamespace(tracks=raw_tracks)),
        tracks_similar=AsyncMock(),
    )
    provider = _make_provider(client)
    try:
        tracks = await provider.get_similar_songs("kion:artist:10")
    finally:
        await provider.close()
    client.artists_tracks.assert_awaited_once_with("10", page=0)
    client.tracks_similar.assert_not_awaited()
    assert [t.id for t in tracks] == ["kion:7"]


@pytest.mark.asyncio
async def test_get_similar_songs_for_album_uses_first_track() -> None:
    raw_album = _album(
        20,
        "Album One",
        artists=[_artist(10, "Artist One")],
        volumes=[[_track(1, albums=[]), _track(2, albums=[])]],
    )
    client = _mock_client(
        albums_with_tracks=AsyncMock(return_value=raw_album),
        tracks_similar=AsyncMock(
            return_value=SimpleNamespace(
                similar_tracks=[_track(9, title="Album Similar")]
            )
        ),
    )
    provider = _make_provider(client)
    try:
        tracks = await provider.get_similar_songs("kion:album:20")
    finally:
        await provider.close()
    client.albums_with_tracks.assert_awaited_once_with("20")
    client.tracks_similar.assert_awaited_once_with("1")
    assert [t.id for t in tracks] == ["kion:9"]


@pytest.mark.asyncio
async def test_get_similar_songs_empty_and_error_paths() -> None:
    client = _mock_client(
        tracks_similar=AsyncMock(side_effect=NotFoundError("missing")),
        artists_tracks=AsyncMock(side_effect=BadRequestError("bad")),
    )
    provider = _make_provider(client)
    try:
        assert await provider.get_similar_songs("kion:1") == []
        assert await provider.get_similar_songs("kion:artist:10") == []
        assert await provider.get_similar_songs("kion:1", count=0) == []
        assert await provider.get_similar_songs("") == []
        assert await provider.get_similar_songs("kion:album:") == []
    finally:
        await provider.close()
    assert client.tracks_similar.await_count == 1
    assert client.artists_tracks.await_count == 1

    unavailable = _mock_client(
        tracks_similar=AsyncMock(side_effect=YandexMusicError("upstream")),
    )
    unavailable_provider = _make_provider(unavailable)
    try:
        assert await unavailable_provider.get_similar_songs("1") == []
    finally:
        await unavailable_provider.close()


@pytest.mark.asyncio
async def test_get_similar_songs_missing_album_or_empty_album_returns_empty() -> None:
    missing = _mock_client(
        albums_with_tracks=AsyncMock(side_effect=NotFoundError("missing")),
        tracks_similar=AsyncMock(),
    )
    missing_provider = _make_provider(missing)
    try:
        assert await missing_provider.get_similar_songs("kion:album:404") == []
    finally:
        await missing_provider.close()

    empty = _mock_client(
        albums_with_tracks=AsyncMock(
            return_value=_album(20, "Empty", artists=[], volumes=[])
        ),
        tracks_similar=AsyncMock(),
    )
    empty_provider = _make_provider(empty)
    try:
        assert await empty_provider.get_similar_songs("kion:album:20") == []
    finally:
        await empty_provider.close()
    missing.tracks_similar.assert_not_awaited()
    empty.tracks_similar.assert_not_awaited()
