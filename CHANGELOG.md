# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-21

### Added
- Initial KION Music provider for subshim (plugin_api v1.0), built on the `yandex-music` Python library with a configurable API base URL (default `https://music.mts.ru/ya_proxy_api`).
- Declared capabilities: `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `PLAYLISTS`, `STARRED`, `LYRICS`.
- Streaming uses `tracks_download_info` with quality-aware codec/bitrate selection; `Quality.LOSSLESS` first tries `get-file-info` and falls back to the best available stream instead of raising.
- Mocked-client unit and behavioural tests, testkit manifest/conformance wiring, and entry-point/metadata smoke tests.
- CI: ruff check/format, mypy, pytest, `pytest --conformance`, build + twine check, and a clean-venv `subshim plugins list` smoke test. Release workflow publishes from `v*` tags via PyPI trusted publishing.
