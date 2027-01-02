# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.4] - 2027-01-02

### Fixed
- KION quality selection now honors `SUBSHIM_KION_QUALITY` and the
  requested `open_stream` quality on the primary `/get-file-info` path: the
  signed file-info variant is accepted only when it satisfies the resolved
  quality preference (`LOSSLESS` keeps the file-info path per ADR-0020; lossy
  targets accept only a lossy variant at the exact target bitrate) and
  otherwise falls back to preference-aware `tracks_download_info` selection
  (item 417, #11). Covered by mocked regression tests; live lossy selection is
  not yet verified.

## [0.2.3] - 2026-12-31

### Fixed
- Track mapping now populates `album_id` and `artist_id` from the KION/Yandex payload (`albums[0].id` and `artists[0].id`, with the first/primary artist when several are credited) instead of leaving them null; `get_album` and playlist entries use the same centralized mapper. Album and artist models also resolve their ids from payload ids or a deterministic name-derived fallback (`album-name-<16 hex>` / `artist-name-<16 hex>` from the trimmed, case-folded name) when an id is absent, so clients never receive empty album/artist ids.

## [0.2.2] - 2026-12-29

### Added
- `ProviderFeature.SIMILAR_SONGS` declared and `MusicProvider.get_similar_songs` implemented: track ids call `/tracks/{id}/similar`, artist ids list the artist's tracks, album ids use the first album track's similar tracks; unknown kinds are treated as tracks and missing or empty source data returns `[]`.

### Changed
- Minimum `subshim` dependency raised to `>=1.3.0` (the release introducing the similar-songs plugin contract); `pyproject.toml`, `manifest.json` and tests updated.

## [0.2.1] - 2026-12-29

### Fixed
- Streams now request the signed `/tracks/{id}/file-info` direct URL first (`quality=lossless`, codecs `flac`/`mp3`), using the reachable `strm-*` host instead of `get-mp3` links that redirect to unreachable `ext-strm-*` hosts; falls back to `tracks_download_info` when file-info is unavailable.
- `get_artist()` now populates `albums` from `artists_direct_albums(artist_id, page=0, page_size=20)` for numeric artist lookups.
- `search_page()` no longer passes the unsupported `limit=` argument to `yandex-music` (3.3.1): it pages via `page`/`nocorrect` and trims result counts in Python. Empty query text no longer breaks `search()`/`search_page()`, and chart artist lookup falls back to `get_all_artists()` when empty-text search returns a bad request error.

## [0.2.0] - 2026-12-22

### Added
- `SEARCH_OFFSETS` capability declared and `MusicProvider.search_page` implemented: KION's `yandex-music` `ClientAsync.search` supports `type` + `page` + `limit`, so tracks/artists/albums are paged independently via three type-specific calls (`type=track`, `type=artist`, `type=album`) each mapping its offset to `page`. Negative offsets are normalized to 0; `count<=0` yields an empty section. Unavailable tracks are filtered when `include_unavailable` is false.

### Not implemented
- `ALBUM_LIST_BY_YEAR` / `get_album_list_by_year` skipped: KION Music (via `yandex-music` against music.mts.ru) has no ordered album-list endpoint with `byYear` year filtering (`fromYear`/`toYear`), so the capability is not declared.

### Changed
- Minimum `subshim` dependency bumped to `>=1.0.2` (required for `ProviderFeature.SEARCH_OFFSETS` / `search_page`); `pyproject.toml` and `manifest.json` updated.

## [0.1.0] - 2026-12-21

### Added
- Initial KION Music provider for subshim (plugin_api v1.0), built on the `yandex-music` Python library with a configurable API base URL (default `https://music.mts.ru/ya_proxy_api`).
- Declared capabilities: `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `PLAYLISTS`, `STARRED`, `LYRICS`.
- Streaming uses `tracks_download_info` with quality-aware codec/bitrate selection; `Quality.LOSSLESS` first tries `get-file-info` and falls back to the best available stream instead of raising.
- Mocked-client unit and behavioural tests, testkit manifest/conformance wiring, and entry-point/metadata smoke tests.
- CI: ruff check/format, mypy, pytest, `pytest --conformance`, build + twine check, and a clean-venv `subshim plugins list` smoke test. Release workflow publishes from `v*` tags via PyPI trusted publishing.
