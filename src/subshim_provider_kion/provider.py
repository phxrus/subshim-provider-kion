"""KION Music provider for subshim.

Talks to the KION Music API through the ``yandex-music`` library pointed at
the KION proxy base URL (see :mod:`subshim_provider_kion.api`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import httpx
from subshim.core.models import (
    Album,
    Artist,
    Lyrics,
    LyricsLine,
    Playlist,
    Quality,
    StreamHandle,
    Track,
)
from subshim.core.provider import MusicProvider, ProviderFeature
from subshim.core.quality import quality_rank
from yandex_music.exceptions import (
    BadRequestError,
    NotFoundError,
    UnauthorizedError,
    YandexMusicError,
)

from . import api

__all__ = ["KionProvider"]

_ALL_ARTISTS_LIMIT = 10_000
_ALLOWED_FILE_INFO_CODECS = frozenset(
    {"flac", "flac-mp4", "mp3", "aac", "aac-mp4", "he-aac", "he-aac-mp4"}
)
_LOSSLESS_FILE_INFO_CODECS = frozenset({"flac", "flac-mp4"})
_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_LRC_LINE_RE = re.compile(r"^((?:\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\])+)(.*)$")


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _file_info_satisfies_preference(
    choice: api.StreamChoice, preference: api.QualityPreference
) -> bool:
    """True when a file-info variant honors the resolved quality preference.

    LOSSLESS is a request, not a mandate (ADR-0020): the signed file-info
    response is accepted for lossless (flac when available, otherwise the
    upstream lossy upgrade). For lossy targets the variant must be a lossy codec
    at the target bitrate; otherwise open_stream falls back to the
    preference-aware download-info selection.
    """
    if preference.lossless:
        return True
    if choice.codec in _LOSSLESS_FILE_INFO_CODECS:
        return False
    target = preference.target_bitrate_kbps
    if target is None:
        return False
    return choice.bitrate_kbps == target


class KionProvider(MusicProvider):
    """KION Music provider backed by the ``yandex-music`` async client."""

    id: ClassVar[str] = "kion"
    name: ClassVar[str] = "KION"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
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

    def __init__(
        self,
        config: dict[str, Any],
        *,
        client: Any | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Create the provider.

        token - config ``token`` or ``SUBSHIM_KION_OAUTH_TOKEN``.
        base_url - config ``extra.base_url``/``base_url``/``url`` or
        ``SUBSHIM_KION_BASE_URL`` (default ``https://music.mts.ru/ya_proxy_api``).
        quality - config ``extra.quality`` or ``SUBSHIM_KION_QUALITY``
        (default ``MP3_320``).
        include_unavailable - config ``extra.include_unavailable`` or
        ``SUBSHIM_KION_INCLUDE_UNAVAILABLE``.
        client/http_client - injectable yandex-music client and httpx client for
        tests; core constructs the provider with only ``config``.
        """
        token = api.resolve_token(config)
        self._base_url = api.resolve_base_url(config)
        self._configured_quality = api.resolve_quality(config)
        if quality_rank(self._configured_quality) is None:
            raise ValueError(f"Unknown KION quality: {self._configured_quality!r}")
        self._include_unavailable = api.resolve_include_unavailable(config)
        self._http = http_client or httpx.AsyncClient(timeout=30, follow_redirects=True)
        self._client: Any = (
            client if client is not None else api.create_client(token, self._base_url)
        )

    async def close(self) -> None:
        """Close the HTTP client used for media and cover downloads."""
        await self._http.aclose()

    # --- Mapping helpers -------------------------------------------------

    @staticmethod
    def _is_unavailable(raw: Any) -> bool:
        return getattr(raw, "available", None) is False

    @staticmethod
    def _cover_uri_from(raw: Any) -> str | None:
        for attr in ("cover_uri", "og_image", "op_image"):
            value = getattr(raw, attr, None)
            if isinstance(value, str) and value:
                return value
        for attr in ("cover", "dummy_cover"):
            cover = getattr(raw, attr, None)
            if cover is None:
                continue
            uri = getattr(cover, "uri", None)
            if isinstance(uri, str) and uri:
                return uri
            items = _as_list(getattr(cover, "items_uri", None))
            for item in items:
                if isinstance(item, str) and item:
                    return item
        return None

    @staticmethod
    def _external_id(value: Any) -> str | None:
        if value is None or isinstance(value, bool):
            return None
        if not isinstance(value, (str, int)):
            return None
        text = str(value).strip()
        return text if text else None

    @staticmethod
    def _name_fallback_id(kind: str, name: Any) -> str | None:
        """Deterministic synthetic ID for payloads that omit an entity ID.

        Derived from the trimmed, case-folded name so it is stable across
        fetches and never collides with a numeric upstream ID.
        """
        if not isinstance(name, str):
            return None
        cleaned = name.strip().casefold()
        if not cleaned:
            return None
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
        return f"{kind}-name-{digest}"

    @classmethod
    def _artist_external_id(cls, artist: Any) -> str | None:
        return cls._external_id(getattr(artist, "id", None))

    @classmethod
    def _album_external_id(cls, album: Any) -> str | None:
        return cls._external_id(getattr(album, "id", None))

    @staticmethod
    def _artist_name(artists: list[Any]) -> str:
        names = [str(getattr(a, "name")) for a in artists if getattr(a, "name", None)]
        return ", ".join(names)

    def _cover_ref(self, cover_uri: str | None) -> str | None:
        if not cover_uri:
            return None
        return f"{self.id}:cover:{cover_uri}"

    def _to_track(self, raw: Any, *, album_hint: Any | None = None) -> Track:
        artists = _as_list(getattr(raw, "artists", None))
        albums = _as_list(getattr(raw, "albums", None))
        album = albums[0] if albums else None
        if album is None:
            album = album_hint
        album_artists = (
            _as_list(getattr(album, "artists", None)) if album is not None else []
        )
        if not artists:
            artists = album_artists
        first_artist = (
            artists[0] if artists else (album_artists[0] if album_artists else None)
        )

        raw_id = getattr(raw, "id", "")
        cover_uri = self._cover_uri_from(raw) or (
            self._cover_uri_from(album) if album is not None else None
        )
        album_title = getattr(album, "title", None) if album is not None else None
        if not isinstance(album_title, str) or not album_title:
            hint_title = (
                getattr(album_hint, "title", None) if album_hint is not None else None
            )
            album_title = (
                hint_title if isinstance(hint_title, str) and hint_title else None
            )
        album_id = self._album_external_id(album) if album is not None else None
        if album_id is None and album_hint is not None:
            album_id = self._album_external_id(album_hint)
        if album_id is None and album_hint is not None:
            album_id = self._name_fallback_id(
                "album", getattr(album_hint, "title", None)
            )
        if album_id is None:
            album_id = self._name_fallback_id("album", album_title)
        artist_id = (
            self._artist_external_id(first_artist) if first_artist is not None else None
        )
        if artist_id is None and first_artist is not None:
            artist_id = self._name_fallback_id(
                "artist", getattr(first_artist, "name", None)
            )
        duration_ms = getattr(raw, "duration_ms", None)
        duration_seconds = (
            duration_ms // 1000
            if isinstance(duration_ms, int) and not isinstance(duration_ms, bool)
            else None
        )
        track_number: int | None = None
        if album is not None:
            position = getattr(album, "track_position", None)
            index = getattr(position, "index", None) if position is not None else None
            if isinstance(index, int) and not isinstance(index, bool):
                track_number = index

        explicit_raw = getattr(raw, "explicit", None)
        explicit: bool | None = explicit_raw if isinstance(explicit_raw, bool) else None
        if explicit is None and getattr(raw, "content_warning", None) == "explicit":
            explicit = True

        year = getattr(album, "year", None) if album is not None else None
        genre = getattr(album, "genre", None) if album is not None else None
        isrc = getattr(raw, "isrc", None)

        return Track(
            id=f"{self.id}:{raw_id}",
            provider=self.id,
            title=getattr(raw, "title", None) or "",
            artist=self._artist_name(artists),
            album=album_title,
            album_artist=(
                getattr(first_artist, "name", None)
                if first_artist is not None
                else None
            ),
            album_id=album_id,
            artist_id=artist_id,
            duration_seconds=duration_seconds,
            track_number=track_number,
            year=year if isinstance(year, int) else None,
            genre=genre if isinstance(genre, str) else None,
            cover_url=self._cover_ref(cover_uri),
            explicit=explicit,
            isrc=isrc if isinstance(isrc, str) else None,
            local_path="",
        )

    def _to_artist(self, raw: Any) -> Artist:
        counts = getattr(raw, "counts", None)
        raw_album_count = (
            getattr(counts, "direct_albums", 0) if counts is not None else 0
        )
        raw_track_count = getattr(counts, "tracks", 0) if counts is not None else 0
        genres_raw = getattr(raw, "genres", None)
        genres = (
            [str(g) for g in genres_raw if isinstance(g, str)]
            if isinstance(genres_raw, (list, tuple))
            else None
        )
        artist_name = getattr(raw, "name", None) or ""
        artist_id = self._artist_external_id(raw)
        if artist_id is None:
            artist_id = self._name_fallback_id("artist", artist_name) or ""
        return Artist(
            id=f"{self.id}:{artist_id}",
            provider=self.id,
            name=artist_name,
            genres=genres,
            cover_url=self._cover_ref(self._cover_uri_from(raw)),
            album_count=(raw_album_count if isinstance(raw_album_count, int) else 0),
            track_count=(raw_track_count if isinstance(raw_track_count, int) else 0),
        )

    def _to_album(self, raw: Any) -> Album:
        artists = _as_list(getattr(raw, "artists", None))
        first_artist = artists[0] if artists else None
        artist_id = (
            self._artist_external_id(first_artist) if first_artist is not None else None
        )
        if artist_id is None and first_artist is not None:
            artist_id = self._name_fallback_id(
                "artist", getattr(first_artist, "name", None)
            )
        cover_url = self._cover_ref(self._cover_uri_from(raw))
        album_title = getattr(raw, "title", None) or ""
        album_id = self._album_external_id(raw)
        if album_id is None:
            album_id = self._name_fallback_id("album", album_title)

        tracks: list[Track] = []
        volumes = _as_list(getattr(raw, "volumes", None))
        for disc in volumes:
            for raw_track in _as_list(disc):
                if not self._include_unavailable and self._is_unavailable(raw_track):
                    continue
                track = self._to_track(raw_track, album_hint=raw)
                update: dict[str, Any] = {}
                if track.album is None:
                    update["album"] = album_title or None
                if track.album_id is None and album_id is not None:
                    update["album_id"] = album_id
                if track.cover_url is None:
                    update["cover_url"] = cover_url
                tracks.append(track.model_copy(update=update) if update else track)

        duration_ms = getattr(raw, "duration_ms", None)
        if isinstance(duration_ms, int) and not isinstance(duration_ms, bool):
            duration_seconds = duration_ms // 1000
        else:
            duration_seconds = sum(t.duration_seconds or 0 for t in tracks)
        raw_track_count = getattr(raw, "track_count", None)
        track_count = (
            raw_track_count
            if isinstance(raw_track_count, int)
            and not isinstance(raw_track_count, bool)
            else len(tracks)
        )
        year = getattr(raw, "year", None)
        genre = getattr(raw, "genre", None)
        album_artist = self._artist_name(artists) or None
        if album_artist is None and tracks:
            album_artist = tracks[0].album_artist or tracks[0].artist or None
        if artist_id is None:
            for track in tracks:
                if track.artist_id:
                    artist_id = track.artist_id
                    break

        return Album(
            id=f"{self.id}:{album_id or ''}",
            provider=self.id,
            title=album_title,
            artist=album_artist,
            artist_id=f"{self.id}:{artist_id}" if artist_id else None,
            year=year if isinstance(year, int) else None,
            genre=genre if isinstance(genre, str) else None,
            cover_url=cover_url,
            track_count=track_count,
            duration_seconds=duration_seconds,
            tracks=tracks,
        )

    def _to_playlist(self, raw: Any, entries: list[Track]) -> Playlist:
        owner = getattr(raw, "owner", None)
        owner_uid = getattr(owner, "uid", None) if owner is not None else None
        if owner_uid is None:
            owner_uid = getattr(raw, "uid", None)

        raw_pl_id = getattr(raw, "playlist_id", None)
        kind = getattr(raw, "kind", None)
        if not isinstance(raw_pl_id, str) or not raw_pl_id:
            if owner_uid is not None and kind is not None:
                raw_pl_id = f"{owner_uid}:{kind}"
            elif kind is not None:
                raw_pl_id = str(kind)
            else:
                raw_pl_id = ""

        visibility = getattr(raw, "visibility", None)
        if isinstance(visibility, str):
            public = visibility.strip().lower() == "public"
        else:
            public = bool(getattr(raw, "public", False))

        duration_ms = getattr(raw, "duration_ms", None)
        if isinstance(duration_ms, int) and not isinstance(duration_ms, bool):
            duration_seconds = duration_ms // 1000
        else:
            duration_seconds = sum(t.duration_seconds or 0 for t in entries)

        raw_track_count = getattr(raw, "track_count", None)
        song_count = (
            raw_track_count
            if isinstance(raw_track_count, int)
            and not isinstance(raw_track_count, bool)
            else len(entries)
        )
        description = getattr(raw, "description", None) or getattr(
            raw, "description_formatted", None
        )
        created = getattr(raw, "created", None)
        modified = getattr(raw, "modified", None)

        return Playlist(
            id=f"{self.id}:{raw_pl_id}",
            provider=self.id,
            name=getattr(raw, "title", None) or "",
            comment=description if isinstance(description, str) else None,
            owner=str(owner_uid) if owner_uid is not None else "",
            public=public,
            song_count=song_count,
            duration_seconds=duration_seconds,
            created=created if isinstance(created, str) else None,
            changed=modified if isinstance(modified, str) else None,
            cover_url=self._cover_ref(self._cover_uri_from(raw)),
            entries=entries,
        )

    @staticmethod
    def _search_items(search_obj: Any, attr: str) -> list[Any]:
        block = getattr(search_obj, attr, None)
        results = getattr(block, "results", None)
        return [item for item in _as_list(results) if item is not None]

    @staticmethod
    def _short_track_ids(shorts: list[Any]) -> list[str]:
        ids: list[str] = []
        for short in shorts:
            value = getattr(short, "track_id", None)
            if not isinstance(value, str) or not value:
                value = getattr(short, "id", None)
            if value is not None and str(value):
                ids.append(str(value))
        return ids

    async def _fetch_tracks(self, track_ids: list[str]) -> list[Any]:
        if not track_ids:
            return []
        try:
            raw_tracks = await self._client.tracks(track_ids)
        except (NotFoundError, BadRequestError):
            return []
        return [raw for raw in _as_list(raw_tracks) if raw is not None]

    async def _ensure_account_uid(self) -> int | None:
        existing = getattr(self._client, "account_uid", None)
        if existing is None:
            try:
                await self._client.init()
            except UnauthorizedError:
                return None
            existing = getattr(self._client, "account_uid", None)
        if existing is None or isinstance(existing, bool):
            return None
        try:
            return int(existing)
        except (TypeError, ValueError):
            return None

    # --- Required provider methods --------------------------------------

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        """Search KION Music tracks by query."""
        if limit <= 0 or not query or not query.strip():
            return []
        search_obj = await self._client.search(
            query, type_="track", page=0, nocorrect=False
        )
        tracks: list[Track] = []
        for raw in self._search_items(search_obj, "tracks"):
            if not self._include_unavailable and self._is_unavailable(raw):
                continue
            tracks.append(self._to_track(raw))
            if len(tracks) >= limit:
                break
        return tracks

    async def search_page(
        self,
        query: str,
        *,
        song_count: int = 20,
        song_offset: int = 0,
        artist_count: int = 10,
        artist_offset: int = 0,
        album_count: int = 10,
        album_offset: int = 0,
    ) -> Any:
        """Paginated search with per-type offsets (KION /search via yandex-music).

        KION's ``yandex-music`` ``ClientAsync.search`` supports ``type`` +
        ``page`` but not ``limit``, so each result kind is requested separately
        with its own offset (mapped to ``page``) and trimmed to the requested
        count in Python. Negative offsets are normalized to 0; a count of 0
        yields an empty section. Unavailable tracks are filtered when
        ``include_unavailable`` is false. Blank queries return an empty
        result without hitting the API.
        """
        from subshim.core.provider import SearchResult

        if not query or not query.strip():
            return SearchResult()

        song_offset = max(song_offset, 0)
        artist_offset = max(artist_offset, 0)
        album_offset = max(album_offset, 0)

        tracks: list[Track] = []
        if song_count > 0:
            search_obj = await self._client.search(
                query,
                type_="track",
                page=song_offset,
                nocorrect=False,
            )
            for raw in self._search_items(search_obj, "tracks"):
                if not self._include_unavailable and self._is_unavailable(raw):
                    continue
                tracks.append(self._to_track(raw))
            tracks = tracks[:song_count]

        artists: list[Artist] = []
        if artist_count > 0:
            search_obj = await self._client.search(
                query,
                type_="artist",
                page=artist_offset,
                nocorrect=False,
            )
            seen_artists: set[str] = set()
            for raw in self._search_items(search_obj, "artists"):
                artist = self._to_artist(raw)
                key = artist.id
                if key in seen_artists or len(artists) >= artist_count:
                    continue
                seen_artists.add(key)
                artists.append(artist)

        albums: list[Album] = []
        if album_count > 0:
            search_obj = await self._client.search(
                query,
                type_="album",
                page=album_offset,
                nocorrect=False,
            )
            seen_albums: set[str] = set()
            for raw in self._search_items(search_obj, "albums"):
                album = self._to_album(raw)
                if album.id in seen_albums or len(albums) >= album_count:
                    continue
                seen_albums.add(album.id)
                albums.append(album)

        return SearchResult(tracks=tracks, artists=artists, albums=albums)

    async def get_track(self, track_id: str) -> Track | None:
        """Get a single track by external ID (``kion:`` prefix optional)."""
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None
        try:
            raw_tracks = await self._client.tracks([raw_id])
        except (NotFoundError, BadRequestError):
            return None
        raw_items = [raw for raw in _as_list(raw_tracks) if raw is not None]
        if not raw_items:
            return None
        return self._to_track(raw_items[0])

    async def get_album(self, album_id: str) -> Album | None:
        """Get an album with its tracks by external ID (prefix optional)."""
        raw_id = album_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None
        try:
            raw = await self._client.albums_with_tracks(raw_id)
        except (NotFoundError, BadRequestError):
            return None
        if raw is None:
            return None
        return self._to_album(raw)

    async def get_artist(self, artist_id: str) -> Artist | None:
        """Get an artist by numeric ID or legacy name lookup."""
        raw_id = artist_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None

        if raw_id.isdigit():
            try:
                artists = await self._client.artists([raw_id])
            except (NotFoundError, BadRequestError):
                return None
            raw_items = [raw for raw in _as_list(artists) if raw is not None]
            for raw in raw_items:
                if self._artist_external_id(raw) == raw_id:
                    artist = self._to_artist(raw)
                    albums = await self._artist_albums_choice(raw_id)
                    if albums:
                        artist = artist.model_copy(update={"albums": albums})
                    return artist
            return None

        try:
            search_obj = await self._client.search(
                raw_id, type_="artist", page=0, nocorrect=False
            )
        except (NotFoundError, BadRequestError):
            return None
        wanted = raw_id.casefold().strip()
        for raw in self._search_items(search_obj, "artists"):
            name = getattr(raw, "name", None)
            if isinstance(name, str) and name.casefold().strip() == wanted:
                return self._to_artist(raw)
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Open a KION stream, honouring ``quality`` as a fallback-safe hint."""
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            raise ValueError("Empty track id")
        preference = api.preference_for_quality(quality, self._configured_quality)

        choice: api.StreamChoice | None = None
        choice = await self._file_info_choice(raw_id, preference)
        if choice is None and preference.lossless:
            choice = await self._lossless_choice(raw_id)
        if choice is None:
            try:
                download_infos = await self._client.tracks_download_info(
                    raw_id, get_direct_links=True
                )
            except NotFoundError:
                download_infos = []
            candidates = api.candidates_from_download_infos(_as_list(download_infos))
            choice = api.choose_stream(candidates, preference)
        if choice is None:
            raise ValueError(f"No download info for track: {track_id}")

        response = await self._http.get(choice.url, follow_redirects=True)
        if response.status_code != 200:
            raise ValueError(
                f"Direct link fetch failed {response.status_code} for track: {track_id}"
            )
        data = response.content

        async def _iterator() -> AsyncIterator[bytes]:
            yield data

        return StreamHandle(
            iterator=_iterator(),
            content_type=choice.content_type,
            content_length=len(data) or None,
        )

    async def _lossless_choice(self, track_id: str) -> api.StreamChoice | None:
        """Try KION's signed ``get-file-info`` for a lossless stream."""
        try:
            file_info = await self._client.tracks_file_info(
                track_id,
                quality="lossless",
                codecs=["flac", "flac-mp4"],
                transport="raw",
            )
        except YandexMusicError:
            return None
        if file_info is None:
            return None
        download = getattr(file_info, "download_info", None)
        if download is None:
            return None
        url = getattr(download, "url", None)
        codec = getattr(download, "codec", None)
        if not isinstance(url, str) or not url:
            return None
        if not isinstance(codec, str):
            return None
        lowered = codec.strip().lower()
        if lowered not in _LOSSLESS_FILE_INFO_CODECS:
            return None
        raw_bitrate = getattr(download, "bitrate", 0)
        bitrate = (
            raw_bitrate
            if isinstance(raw_bitrate, int) and not isinstance(raw_bitrate, bool)
            else 0
        )
        return api.StreamChoice(
            url=url,
            codec=lowered,
            bitrate_kbps=bitrate,
            content_type=api.content_type_for_codec(lowered),
        )

    async def _file_info_choice(
        self, track_id: str, preference: api.QualityPreference
    ) -> api.StreamChoice | None:
        """Direct URL from /tracks/{id}/file-info when it matches ``preference``."""
        try:
            file_info = await self._client.tracks_file_info(
                track_id,
                quality="lossless",
                codecs=["flac", "mp3"],
                transport="raw",
            )
        except (YandexMusicError, NotFoundError, BadRequestError):
            return None
        if file_info is None:
            return None
        download = getattr(file_info, "download_info", None)
        if download is None:
            return None
        url = getattr(download, "url", None)
        codec = getattr(download, "codec", None)
        if not isinstance(url, str) or not url or not isinstance(codec, str):
            return None
        lowered = codec.strip().lower()
        if lowered not in _ALLOWED_FILE_INFO_CODECS:
            return None
        raw_bitrate = getattr(download, "bitrate", 0)
        bitrate = (
            raw_bitrate
            if isinstance(raw_bitrate, int) and not isinstance(raw_bitrate, bool)
            else 0
        )
        choice = api.StreamChoice(
            url=url,
            codec=lowered,
            bitrate_kbps=bitrate,
            content_type=api.content_type_for_codec(lowered),
        )
        if not _file_info_satisfies_preference(choice, preference):
            return None
        return choice

    async def _artist_albums_choice(self, artist_id: str) -> list[Album]:
        """Direct albums of the artist for get_artist (Subsonic artist albums)."""
        try:
            raw = await self._client.artists_direct_albums(
                artist_id, page=0, page_size=20
            )
        except (YandexMusicError, NotFoundError, BadRequestError):
            return []
        items = getattr(raw, "albums", None)
        if items is None and isinstance(raw, (list, tuple)):
            items = raw
        out: list[Album] = []
        for item in _as_list(items):
            if item is None:
                continue
            out.append(self._to_album(item))
            if len(out) >= 20:
                break
        return out

    async def get_cover(self, cover_id: str) -> bytes | None:
        """Fetch cover art bytes for a KION cover URI/ID."""
        raw_id = cover_id.strip()
        while raw_id.startswith(f"{self.id}:"):
            raw_id = raw_id.removeprefix(f"{self.id}:")
        if raw_id.startswith("cover:"):
            raw_id = raw_id.removeprefix("cover:")
        raw_id = raw_id.strip()
        if not raw_id:
            return None
        url = api.cover_url(raw_id)
        response = await self._http.get(url, follow_redirects=True)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ValueError(
                f"Cover fetch failed {response.status_code} for cover: {cover_id}"
            )
        return bytes(response.content)

    # --- Optional capabilities ------------------------------------------

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> Any:
        """Search tracks, artists and albums in a single request."""
        from subshim.core.provider import SearchResult

        search_obj = await self._client.search(
            query, type_="all", page=0, nocorrect=False
        )
        tracks: list[Track] = []
        seen_artists: set[str] = set()
        artists: list[Artist] = []
        seen_albums: set[str] = set()
        albums: list[Album] = []

        for raw in self._search_items(search_obj, "tracks"):
            if len(tracks) >= limit:
                break
            if not self._include_unavailable and self._is_unavailable(raw):
                continue
            tracks.append(self._to_track(raw))
            for raw_artist in _as_list(getattr(raw, "artists", None))[:1]:
                artist = self._to_artist(raw_artist)
                key = artist.id
                if key not in seen_artists and len(artists) < artist_count:
                    seen_artists.add(key)
                    artists.append(artist)
            for raw_album in _as_list(getattr(raw, "albums", None))[:1]:
                album = self._to_album(raw_album)
                if album.id not in seen_albums and len(albums) < album_count:
                    seen_albums.add(album.id)
                    albums.append(album)

        for raw_artist in self._search_items(search_obj, "artists"):
            if len(artists) >= artist_count:
                break
            artist = self._to_artist(raw_artist)
            if artist.id not in seen_artists:
                seen_artists.add(artist.id)
                artists.append(artist)
        for raw_album in self._search_items(search_obj, "albums"):
            if len(albums) >= album_count:
                break
            album = self._to_album(raw_album)
            if album.id not in seen_albums:
                seen_albums.add(album.id)
                albums.append(album)

        return SearchResult(tracks=tracks, artists=artists, albums=albums)

    async def get_all_artists(self) -> list[Artist]:
        """Artists for getIndexes from KION's trending track search."""
        try:
            search_obj = await self._client.search(
                "", type_="track", page=0, nocorrect=False
            )
            raw_tracks = self._search_items(search_obj, "tracks")
        except BadRequestError:
            raw_tracks = []
            try:
                chart = await self._client.chart()
            except YandexMusicError:
                chart = None
            shorts = _as_list(getattr(getattr(chart, "chart", None), "tracks", None))
            ids = self._short_track_ids(shorts)
            if ids:
                raw_tracks = await self._fetch_tracks(ids)
        seen: set[str] = set()
        artists: list[Artist] = []
        for raw in raw_tracks:
            if not self._include_unavailable and self._is_unavailable(raw):
                continue
            raw_artists = _as_list(getattr(raw, "artists", None))
            if not raw_artists:
                continue
            first = raw_artists[0]
            artist_id = self._artist_external_id(first)
            if artist_id is None or not artist_id.isdigit():
                continue
            artist = self._to_artist(first)
            key = artist.name.casefold().strip()
            if not key or key in seen:
                continue
            seen.add(key)
            artists.append(artist)
            if len(artists) >= _ALL_ARTISTS_LIMIT:
                break
        return artists

    async def get_similar_songs(self, item_id: str, *, count: int = 50) -> list[Track]:
        """Return similar tracks for a track, album or artist id.

        ``kion:track:ID`` (or ``kion:ID``) calls ``/tracks/{id}/similar``;
        ``kion:artist:ID`` lists the artist's tracks; ``kion:album:ID`` uses
        the first track of the album. Unknown kinds are treated as tracks.
        The provider prefix is stripped before calling the API. Missing or
        empty source data returns an empty list.
        """
        if count <= 0:
            return []
        raw_id = item_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return []
        kind, sep, rest = raw_id.rpartition(":")
        if not sep:
            kind, raw_id = "track", raw_id
        else:
            raw_id = rest
        if not raw_id:
            return []
        raw_tracks: list[Any] = []
        try:
            if kind == "artist":
                page = await self._client.artists_tracks(raw_id, page=0)
                raw_tracks = _as_list(getattr(page, "tracks", None))
            else:
                if kind == "album":
                    album = await self.get_album(raw_id)
                    ids = [
                        t.id.split(":", 1)[-1]
                        for t in (album.tracks if album else [])
                        if t.id
                    ]
                    if not ids:
                        return []
                    raw_id = ids[0]
                similar = await self._client.tracks_similar(raw_id)
                similar_tracks = getattr(similar, "similar_tracks", None)
                raw_tracks = _as_list(
                    similar_tracks if similar_tracks is not None else similar
                )
        except (NotFoundError, BadRequestError, YandexMusicError):
            return []
        tracks: list[Track] = []
        for raw in raw_tracks:
            if raw is None:
                continue
            if not self._include_unavailable and self._is_unavailable(raw):
                continue
            tracks.append(self._to_track(raw))
            if len(tracks) >= count:
                break
        return tracks

    async def get_playlists(self) -> list[Playlist]:
        """List the authenticated user's playlists (without entries)."""
        uid = await self._ensure_account_uid()
        if uid is None:
            return []
        try:
            raw_list = await self._client.users_playlists_list(user_id=uid)
        except (NotFoundError, BadRequestError):
            return []
        return [
            self._to_playlist(raw, entries=[])
            for raw in _as_list(raw_list)
            if raw is not None
        ]

    @staticmethod
    def _parse_playlist_id(
        raw_id: str, default_uid: int | None
    ) -> tuple[int | str | None, str]:
        if ":" in raw_id:
            owner_raw, kind_raw = raw_id.split(":", 1)
            owner: int | str | None = (
                int(owner_raw) if owner_raw.isdigit() else owner_raw or None
            )
            return owner, kind_raw
        return default_uid, raw_id

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        """Get one playlist with its tracks (``owner:kind`` or bare kind)."""
        raw_id = playlist_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None
        uid = await self._ensure_account_uid()
        owner, kind_raw = self._parse_playlist_id(raw_id, uid)
        if not kind_raw or owner is None:
            return None
        kind: int | str = int(kind_raw) if kind_raw.isdigit() else kind_raw
        try:
            raw = await self._client.users_playlists(kind=kind, user_id=owner)
        except (NotFoundError, BadRequestError):
            return None
        if isinstance(raw, list):
            raw = raw[0] if raw else None
        if raw is None:
            return None

        shorts = [
            item for item in _as_list(getattr(raw, "tracks", None)) if item is not None
        ]
        raw_track_count = getattr(raw, "track_count", None)
        if (
            not shorts
            and isinstance(raw_track_count, int)
            and not isinstance(raw_track_count, bool)
            and raw_track_count > 0
            and getattr(raw, "client", None) is not None
        ):
            fetch = getattr(raw, "fetch_tracks_async", None)
            if callable(fetch):
                try:
                    shorts = _as_list(await fetch())
                except YandexMusicError:
                    shorts = []
        entries = await self._tracks_from_shorts(shorts)
        return self._to_playlist(raw, entries=entries)

    async def _tracks_from_shorts(self, shorts: list[Any]) -> list[Track]:
        ids = self._short_track_ids(shorts)
        raw_tracks = await self._fetch_tracks(ids)
        tracks: list[Track] = []
        for raw in raw_tracks:
            if not self._include_unavailable and self._is_unavailable(raw):
                continue
            tracks.append(self._to_track(raw))
        return tracks

    async def get_starred(self) -> list[Track]:
        """Return the user's liked tracks."""
        uid = await self._ensure_account_uid()
        if uid is None:
            return []
        try:
            liked = await self._client.users_likes_tracks(user_id=uid)
        except (NotFoundError, BadRequestError):
            return []
        shorts = _as_list(getattr(liked, "tracks", None))
        if not shorts:
            shorts = _as_list(liked)
        return await self._tracks_from_shorts(shorts)

    async def star(self, track_id: str) -> None:
        """Add a track to the user's liked tracks (idempotent)."""
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return
        uid = await self._ensure_account_uid()
        if uid is None:
            return
        await self._client.users_likes_tracks_add(raw_id, user_id=uid)

    async def unstar(self, track_id: str) -> None:
        """Remove a track from the user's liked tracks (idempotent)."""
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return
        uid = await self._ensure_account_uid()
        if uid is None:
            return
        await self._client.users_likes_tracks_remove(raw_id, user_id=uid)

    async def get_lyrics(self, track_id: str) -> Lyrics | None:
        """Get track lyrics, preferring timed LRC and falling back to plain text."""
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None
        text = await self._fetch_lyrics_text(raw_id, "LRC")
        if not text:
            text = await self._fetch_lyrics_text(raw_id, "TEXT")
        if not text or not text.strip():
            return None
        timed_lines = self._parse_lrc(text)
        if timed_lines:
            return Lyrics(synced=True, lines=timed_lines)
        return Lyrics(synced=False, lines=[LyricsLine(text=text)])

    async def _fetch_lyrics_text(self, track_id: str, fmt: str) -> str | None:
        try:
            raw = await self._client.tracks_lyrics(track_id, format_=fmt)
        except (NotFoundError, BadRequestError, UnauthorizedError):
            return None
        if raw is None:
            return None
        inline = getattr(raw, "text", None)
        if isinstance(inline, str) and inline:
            return inline
        fetch = getattr(raw, "fetch_lyrics_async", None)
        if callable(fetch):
            try:
                data = await fetch()
            except (YandexMusicError, OSError, UnicodeDecodeError):
                return None
            if isinstance(data, bytes):
                try:
                    data = data.decode("utf-8")
                except UnicodeDecodeError:
                    return None
            if isinstance(data, str) and data:
                return data
        return None

    @staticmethod
    def _parse_lrc(text: str) -> list[LyricsLine]:
        lines: list[LyricsLine] = []
        for raw_line in text.splitlines():
            match = _LRC_LINE_RE.match(raw_line.strip())
            if match is None:
                continue
            lyric = match.group(2).strip()
            if not lyric:
                continue
            for minutes, seconds, fraction in _LRC_TAG_RE.findall(match.group(1)):
                frac_ms = int(fraction.ljust(3, "0")[:3]) if fraction else 0
                start_ms = (int(minutes) * 60 + int(seconds)) * 1000 + frac_ms
                lines.append(LyricsLine(text=lyric, start=start_ms))
        return lines
