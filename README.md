# subshim-provider-kion

KION Music provider for [subshim](https://github.com/phxrus/subshim).

A Subsonic-compatible gateway that lets Subsonic clients (Symfonium, DSub,
Feishin, substreamer, …) play music from KION Music (MTS Music). This package is
a separate, installable distribution that registers a `MusicProvider` subclass
in the `subshim.providers` entry-point group; it requires no subshim core
changes.

The provider talks to KION Music through the
[`yandex-music`](https://pypi.org/project/yandex-music/) Python library. The
library's `ClientAsync` accepts a `base_url` argument, so KION is reached by
simply pointing the same client at the KION proxy endpoint
(`https://music.mts.ru/ya_proxy_api`) instead of
`https://api.music.yandex.net`. No library fork or subclass is needed.

The package is **not** a scaffold and does not raise `NotImplementedError`.

## Base URL and proxy setup

KION Music exposes a Yandex-Music-compatible API behind the
`https://music.mts.ru/ya_proxy_api` endpoint (the roadmap notes the endpoint
moved from `music.mts.ru/ya_api` to `ya_proxy_api`). The default base URL is:

```text
https://music.mts.ru/ya_proxy_api
```

Note: `https://api.music.yandex.net` has also been observed to work as a
KION-compatible endpoint (for example via `extra.base_url` /
`SUBSHIM_KION_BASE_URL`), while the documented default remains
`https://music.mts.ru/ya_proxy_api`.

This default matches the public Music Assistant KION provider, which uses the
same `yandex-music` library with that base URL
([#3100](https://github.com/music-assistant/server/pull/3100),
[#3144](https://github.com/music-assistant/server/pull/3144)). The endpoint is
not part of a stable public contract: if KION changes it again, override
`extra.base_url` (or `base_url`/`url`, or the `SUBSHIM_KION_BASE_URL`
environment variable). The base URL is passed straight to
`yandex_music.ClientAsync(token, base_url=...)`; all library calls
(`/search`, `/tracks`, `/albums`, `/artists`, `/users/...`, `/get-file-info`,
etc.) are resolved relative to it.

## Token authentication

The provider authenticates with a KION Music OAuth token (an MTS/KION account
token; a KION Music Plus subscription is required for full playback and for
lossless streams). The token is sent by the library as
`Authorization: OAuth <token>`.

Provide it as the upstream `token` field or through
`SUBSHIM_KION_OAUTH_TOKEN`. Tokens are secrets: keep them in the environment or
an untracked config file, never in git or CI logs.

## Implemented features

Declared in `KionProvider.capabilities` (mirroring the reference
`subshim-provider-yandex` provider):

| Capability | What it does |
|---|---|
| `search` | Search KION Music tracks by query. |
| `get_track` | Get a single track by KION/Yandex ID. |
| `get_album` | Get an album with its tracks by ID. |
| `get_artist` | Get an artist by numeric ID (and by legacy name lookup); numeric lookups include the artist's direct albums. |
| `stream` | Open an audio stream for a track; prefers the signed `/get-file-info` direct URL and falls back to download-info variants. |
| `cover_art` | Fetch cover art bytes for an album/track/artist cover URI. |
| `library_tracks` | List artists for `getIndexes` from KION's trending track search. |
| `playlists` | List the user's playlists and fetch a single playlist with tracks. |
| `starred` | List the user's liked tracks and add/remove a single track. |
| `lyrics` | Get track lyrics: timed LRC when available, otherwise plain text. |
| `similar_songs` | Return similar tracks for a track, artist or album (radio). |

KION/Yandex-specific behaviour:

- `search`, `get_track`, `get_album`, `get_artist` and listings omit
  unavailable tracks unless `extra.include_unavailable` is enabled.
- `get_lyrics` returns `None` for missing, empty or plus-only lyrics.
- `playlists`/`starred` require a valid token; without an account UID they
  return an empty list (and `star`/`unstar` are no-ops).
- Track mapping populates `album_id` from the payload's first album id
  (`albums[0].id`) and `artist_id` from the first credited artist
  (`artists[0].id`); display names still join all credited artists, and the
  album model's `artist_id` uses the first album artist. `get_album` tracks
  and playlist entries share the same mapper. If a payload omits an id but
  has a name, the provider emits a stable synthetic id derived from the
  trimmed, case-folded name (`album-name-<16 hex>` /
  `artist-name-<16 hex>`) rather than a null id; synthetic ids are not
  resolvable against the upstream API.

## Quality mapping

`open_stream(track_id, quality=...)` accepts subshim's `Quality` enum:

- Every quality asks `tracks_file_info` (`get-file-info`, `codecs=flac`/`mp3`)
  first for a signed direct URL. For lossy targets a returned variant is
  accepted only when it is a lossy codec at the target bitrate; otherwise the
  provider falls back to preference-aware `tracks_download_info` selection.
  `LOSSLESS` keeps the file-info path (flac when available, otherwise the
  upstream lossy upgrade).
- If file-info is denied or returns no usable variant, `LOSSLESS` asks for
  `flac`/`flac-mp4` via the same endpoint, and the provider falls back to the
  best available stream from `tracks_download_info` instead of raising.
- `HIGH` targets 320 kbps, `MEDIUM` targets 192 kbps and `LOW` targets 96 kbps;
  the best lossy codec/bitrate at or below the target is chosen, falling back
  to the closest available stream.
- When `quality` is `None` or `UNKNOWN`, the configured `extra.quality` name is
  used. Only core named qualities (`MP3_320`, `MP3_192`, `MP3_128`, `AAC_256`,
  `AAC_192`, `AAC_64`, `FLAC`, `LOSSLESS`, …) are accepted; unknown names are
  rejected at construction rather than silently reported as unreported quality.

`StreamHandle.content_type` is the delivery signal (`audio/flac`,
`audio/mpeg`, `audio/aac`). `flac-mp4` (FLAC in an MP4 container) is mapped to
`audio/flac`, matching the Music Assistant KION provider. Track metadata
returned by search/listings does not invent bitrate/codec values; KION's
track metadata does not carry per-track stream quality.

## Configuration

The provider reads config from the subshim provider config dict:

| Key | Meaning |
|---|---|
| `token` | KION Music OAuth token. Falls back to `SUBSHIM_KION_OAUTH_TOKEN`. |
| `extra.base_url` (or `base_url` / `url`) | KION API base URL. Falls back to `SUBSHIM_KION_BASE_URL` (alias `SUBSHIM_PROVIDER_KION__URL`), then `https://music.mts.ru/ya_proxy_api`. |
| `extra.quality` | Default audio quality when `open_stream` receives no quality request: core named quality (`AAC_64`, `AAC_192`, `AAC_256`, `MP3_128`, `MP3_192`, `MP3_256`, `MP3_320`, `FLAC`, `LOSSLESS`); default `MP3_320`. Falls back to `SUBSHIM_KION_QUALITY`. |
| `extra.include_unavailable` | Include unavailable tracks (`true`/`false`). Falls back to `SUBSHIM_KION_INCLUDE_UNAVAILABLE`. |

Example config:

```yaml
upstreams:
  - name: kion
    type: kion
    token: your-kion-oauth-token
    extra:
      base_url: https://music.mts.ru/ya_proxy_api
      quality: MP3_320
      include_unavailable: false
```

The provider id is `kion`, its display name is `KION`, and the entry point is
`kion = subshim_provider_kion.provider:KionProvider`, so `subshim plugins list`
shows it under that id once installed.

## Install

Install alongside subshim:

```bash
pip install subshim-provider-kion
```

The distribution depends on `subshim>=0.4.0` (plugin_api v1.0) and
`yandex-music[async]>=3.2.3`, and declares the `subshim-plugin-api-1` extra.

## Run example

```python
import asyncio

from subshim_provider_kion.provider import KionProvider


async def main() -> None:
    config = {
        "token": "YOUR_KION_OAUTH_TOKEN",
        "extra": {"quality": "MP3_320", "include_unavailable": False},
    }
    provider = KionProvider(config)
    try:
        tracks = await provider.search("Queen", limit=20)
        for track in tracks:
            print(track.id, track.title, track.artist, track.album)
    finally:
        await provider.close()


asyncio.run(main())
```

## Verify locally

Run the package test suite (mocked `yandex-music` client, no live calls):

```bash
git clone https://github.com/phxrus/subshim-provider-kion.git
cd subshim-provider-kion
uv sync --all-extras
uv run pytest -q
```

Run the testkit conformance suite:

```bash
uv run pytest --conformance -v -o addopts=''
```

The shipped conformance suite discovers every installed `subshim.providers`
entry point. The `kion` provider declares no transport (remote providers are
judged only through a provider-supplied transport or recorded responses, W2),
so its live network checks skip with that documented reason while capabilities
and manifest checks run. Behavioural coverage uses the mocked client in
`tests/test_kion_provider.py`.

## Caveats

- **Unofficial endpoint.** The KION proxy URL is an observation, not a
  published contract; the base URL is configurable for exactly that reason.
  The provider has not been exercised against live KION credentials in CI (no
  secrets are stored in the repository).
- **Library/roadmap discrepancy.** The roadmap describes the reference Yandex
  provider as using the same `yandex-music` library; the current
  `subshim-provider-yandex` checkout implements its own `httpx` client. This
  package follows the roadmap and task requirement and uses the
  `yandex-music` library (`ClientAsync(..., base_url=...)`) directly.
- **Lossless.** `get-file-info` requires an authenticated KION Plus account;
  when it is unavailable the provider serves the best download-info stream and
  signals that through `content_type`.
- **Covers.** Cover URIs coming through the proxy may still point at Yandex's
  CDN (`avatars.yandex.net`, with a `%%` size placeholder); the provider
  expands the placeholder and fetches the image, and also accepts the older
  bare `av/...` cover path form.
- **Network checks in conformance.** They skip without a transport; the
  behavioural suite is the mocked-client evidence for those paths.

## License

[MIT](LICENSE)
