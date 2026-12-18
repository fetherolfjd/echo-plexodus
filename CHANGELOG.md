# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Versioned releases start at 1.0.0. Each `## [x.y.z]` heading corresponds to a
`vx.y.z` git tag and a GitHub Release; the tooling reads these sections
verbatim (see [RELEASING.md](RELEASING.md)). The dated entries under
**Pre-1.0.0 development log** predate tagging and are kept for detail.

## [Unreleased]

### Added

- Each Echo now shows up as a player on Plex's "Now Playing" dashboard while it
  plays, and plays count toward Plex history (so "recently played" and "most
  played" include music played through Alexa). The skill reports playing,
  paused and stopped to Plex's `/:/timeline` endpoint from Alexa's
  AudioPlayer events, plus a background heartbeat while a track plays, since
  Alexa sends no events between start and finish. Each Echo is identified by a
  hash of its Alexa device ID; the raw ID never leaves the container. Audio is
  still fetched directly, with no transcoding. Turn it off with
  `PLEX_REPORT_PLAYBACK=false`; tune the heartbeat with
  `PLEX_TIMELINE_INTERVAL_SECONDS` (default 10).

## [1.2.2] - 2026-10-19

### Fixed

- A release now publishes a single container image. Previously, pushing `main`
  and a `vX.Y.Z` tag together ran `docker-publish.yml` twice for the same
  commit, building two images with different digests: one tagged `dev` (and
  reporting `sha-<short>` as its version) and one tagged `X.Y.Z`, `X.Y` and
  `latest`. Both pushed `sha-<short>`, so whichever finished last took it. For
  v1.2.1 this left `dev` and `sha-3fbff78` on a different image from `1.2.1`.
  The main-branch run now skips commits that already carry a `v*` tag, and the
  tag run applies `dev` itself, so the release image carries every tag and
  reports the release version.

## [1.2.1] - 2026-10-19

### Fixed

- `/stream` and `/thumb` no longer silently truncate playback when Plex drops
  the connection mid-transfer. Previously, an `IncompleteRead`/
  `ChunkedEncodingError` partway through proxying a track escaped the
  response generator uncaught, crashing the WSGI worker thread (logged by
  gunicorn only as a bare "Socket error processing request") and handing
  Alexa a truncated audio file. Alexa's AudioPlayer doesn't report that kind
  of failure back to the skill, so the queue never advanced and playback just
  stopped after whatever track was playing when the connection broke — with
  nothing in the skill's own logs to explain why. `_proxy_signed_path` in
  `app.py` now catches `requests.exceptions.RequestException` during
  streaming, logs the Plex path and how many bytes made it through before
  ending the response cleanly.

### Added

- Logging to close the blind spots hit while diagnosing the above: every
  `AudioPlayer` event handler (`PlaybackStarted`, `PlaybackStopped`,
  `PlaybackFinished`, `PlaybackNearlyFinished`, `PlaybackFailed`) now logs its
  token on arrival, instead of several of them handling the request silently
  and leaving the event type to be inferred from the shape of an empty JSON
  response. `PlaybackNearlyFinishedHandler` specifically now logs which of
  its two silent-empty cases happened — queue legitimately exhausted vs. a
  queued track missing a `stream_key` — where previously both looked
  identical in the logs. `/stream` and `/thumb` now log the upstream status
  and byte count for every request, not just failures. And `Response to
  Alexa` logging now leads with a short structured summary (directive types,
  play token, `expectedPreviousToken`, `playBehavior`) before the existing
  truncated raw JSON, since that truncation reliably cut off exactly those
  fields on any response carrying album art.
- `resolve_play_request`'s entry log now includes `shuffle`, so "play the
  playlist X" and "shuffle the playlist X" — the only difference between
  `PlayPlaylistIntentHandler` and `ShufflePlaylistIntentHandler` — are
  distinguishable in the logs instead of producing an identical line.
- The log level is now configurable via `LOG_LEVEL` (default `INFO`, falls
  back to `INFO` with a note on an invalid value), and there's now DEBUG
  content worth turning it on for: the raw incoming Alexa request body in
  `/skill` (previously only the outgoing response was logged, so the actual
  request always had to be inferred from it), and every `plex.client._get`
  call's URL/params before and status/byte-size after — the one chokepoint
  all Plex API traffic goes through.

## [1.2.0]

### Added

- New `ShufflePlaylistIntent` for "ask Plex to shuffle the playlist X" — plays
  the playlist's tracks in random order instead of its stored order.

### Fixed

- "Shuffle the playlist X" previously just played the playlist in its stored
  order like a plain "play the playlist X" would: the sample utterance shared
  `PlayPlaylistIntent`, whose handler had no way to tell "shuffle" and "play"
  apart since only the intent name (not the slot) carries that signal. Shuffle
  now has its own intent, the same pattern `ShuffleArtistIntent` already uses
  relative to `PlayMusicIntent`. **Requires rebuilding the interaction model**
  for existing deployments to pick this up.

## [1.1.0] - 2026-09-07

### Changed

- **`:latest` image tag now means the newest tagged release, not the newest
  main-branch build.** Every push to `main` now publishes `:dev` instead;
  `:latest` only moves when a `vX.Y.Z` tag is pushed. Anyone running `:latest`
  in production was previously tracking unreleased `main` commits and will now
  get pinned to the last release instead — switch to `:dev` to keep tracking
  `main` directly.

### Fixed

- Playing a playlist ("ask Plex to play the playlist Road Trip") could be
  misrouted by Alexa's NLU into the artist slot instead, since the `playlist`
  slot shared `PlayMusicIntent` with the catalog-backed `AMAZON.MusicGroup`
  slot and personal Plex playlist names aren't in Amazon's music catalog.
  Playlists now have their own `PlayPlaylistIntent` with an `AMAZON.SearchQuery`
  slot, which does no catalog matching. **Requires rebuilding the interaction
  model** (paste the updated `interaction_model.json` into the Alexa Developer
  Console and Build Model) for existing deployments to pick this up.
- Track/artist/album/playlist names containing `&`, `<`, or `>` (e.g. "Mumford
  & Sons") produced invalid SSML — `speak()` wraps text in `<speak>...</speak>`
  with no escaping of its own — causing Alexa to reject the response entirely
  ("There was a problem with the requested skill's response"). All dynamic
  speech text is now XML-escaped before being spoken.

## [1.0.0] - 2026-09-03

First tagged release. Establishes a versioning and release process (git tags,
GHCR image tags, GitHub Releases) for the state the project has reached as a
security-focused fork of
[falk0069/plex-alexa-skill-bridge](https://github.com/falk0069/plex-alexa-skill-bridge).

### Added

- Semantic versioning: `app/src/_version.py` is the single source of truth,
  surfaced at runtime in `/health` (`{"version": ...}`), on the `/status` page,
  and in the startup log. The container stamps it from the git tag via the
  `APP_VERSION` build arg.
- `.github/workflows/release.yml` — on a `v*` tag, runs the test suite, then
  cuts a GitHub Release from this file's matching section.
- `docker-publish.yml` now also fires on `v*` tags and publishes
  `ghcr.io/<repo>:x.y.z` and `:x.y` alongside `:latest` and `:sha-<sha>`, with
  OCI image labels. Both release paths fail if the tag and `_version.py` disagree.

### Changed compared to upstream (carried forward from the pre-1.0.0 log below)

- The real Plex token no longer leaves the container: signed, short-lived
  `/stream/<token>` and `/thumb/<token>` proxy URLs replace embedding
  `X-Plex-Token` in URLs handed to Alexa; tokens are minted fresh per directive.
- `scripts/get_plex_token.py` PIN-auth flow for minting/rotating the token.
- Full unit + end-to-end test suite (fakes both Alexa and Plex).
- `DISABLE_REQUEST_VERIFY` now actually disables verification (both Flask config
  keys are set, not just the verifiers list).
- Repo scope narrowed to the app/container; hosting and orchestration are out of
  scope.

## Pre-1.0.0 development log

These dated entries predate semantic versioning and are kept for detail.

### 2026-08-28

#### Plex PIN-auth script for minting/rotating the token

Added `app/scripts/get_plex_token.py`, a standalone CLI implementing Plex's PIN-based device-linking flow (`POST /api/v2/pins`, poll `GET /api/v2/pins/<id>` until `authToken` is set) as an alternative to digging `X-Plex-Token` out of browser devtools. Deliberately not a route on the running app — it's a one-off setup/rotation step, and adding a public auth-flow endpoint to the container would expand its exposed surface for something run rarely, not as part of normal operation.

- Generates and persists a client identifier (`secrets/plex_client_identifier.txt`) on first run so re-running the script to rotate the token updates the same entry in Plex's Authorized Devices list rather than creating a new one each time.
- Writes the resulting token straight to `secrets/plex_token.txt` (`--print-only` to just print it instead) — the exact file the container already reads, so nothing about how the container is run or tested changes.
- `tests/test_get_plex_token.py` covers everything except the manual login step itself: client identifier persistence, PIN request headers, the poll loop (success, immediate-success, timeout — all without real delays via injectable `sleep`/`clock`), and `main()`'s file-writing behavior.
- Only depends on `requests`, already in `requirements.txt` — no new dependency, and no dev dependencies needed just to run it standalone.

README's "Get your Plex token" now leads with this script and keeps the devtools method as a fallback.

---

### 2026-08-27 (2)

#### Test suite: unit tests + an end-to-end test faking both Alexa and Plex

Added `app/tests/` (pytest, run via `cd app && pip install -r requirements-dev.txt && pytest -v`) and a CI workflow to run it on every push/PR touching `app/**`.

- `test_queue.py`, `test_client.py` — unit tests for the queue manager and the Plex client (signed-path round trip/tamper/expiry, stream/thumb key extraction, `resolve_play_request` against a mocked Plex, token-as-header verification).
- `test_stream_proxy.py` — the `/stream`/`/thumb` routes in isolation: valid token proxies bytes with the real token attached server-side, tampered/expired tokens get 403/410, upstream failures get 502, Range headers pass through for seeking.
- `test_end_to_end.py` — fakes "Alexa" (hand-built request envelopes posted to `/skill`, matching Alexa's real JSON schema) and "Plex" (`requests_mock`) together to prove the full loop: a play request resolves against fake Plex data, the returned `AudioPlayer.Play` directive's signed URL is fetched back through the real proxy route, and the real Plex token never appears anywhere in what "Alexa" receives. Also covers `PlaybackNearlyFinished` enqueuing a next track with a freshly-signed (not stale) URL, and a resume succeeding after the original token's TTL has elapsed — regression coverage for the per-directive signing fix earlier today.

Writing these surfaced a real bug, now fixed: `SkillAdapter`'s `verifiers=[]` (what `DISABLE_REQUEST_VERIFY=true` sets) does **not** disable verification on its own — `WebserviceSkillHandler` independently checks the Flask config keys `ASK_SDK_VERIFY_SIGNATURE`/`ASK_SDK_VERIFY_TIMESTAMP`, which default to `True` regardless of the verifiers list. `DISABLE_REQUEST_VERIFY` has therefore never actually worked. `app.py` now sets both config keys explicitly from the same flag.

Also surfaced, not fixed (documented in the README instead): `ask-sdk-webservice-support`'s verifier chain (`certvalidator` → `oscrypto`) fails to import on any host with an OpenSSL 3.0.10+ `libcrypto` — `oscrypto` is unmaintained and its version-string parser only handles single-digit patch numbers. This crashes at import time, before `DISABLE_REQUEST_VERIFY` is even checked, so it's worth independently verifying against the real deployment's base image.

---

### 2026-08-27

#### Sign stream/thumb tokens fresh per directive instead of once per queue

Signed `/stream` and `/thumb` URLs (see 2026-08-26 below) were minted once when a queue was built and then reused verbatim from the queue's in-memory track dicts for every later directive — including `PlaybackNearlyFinishedHandler`, `ResumeIntentHandler`, and `NextIntentHandler`. Since queues can run up to 100 tracks (5–7 hours of playback), a token minted at queue-build time could expire before a later track's turn came up, or before a long-paused session was resumed — surfacing as a `410 Link expired` and a failed track instead of anything seamless.

- `track_to_info` (`plex/client.py`) now stores the raw Plex path (`stream_key`/`thumb_key`) instead of a pre-signed URL.
- New `stream_url_for_key`/`thumb_url_for_key` helpers sign a key into a URL on demand.
- `_build_play_directive` (`handler.py`), the single function all four directive-building call sites funnel through, now calls these at directive-build time — so every token's clock starts right before Alexa actually needs it, regardless of how long the track sat in the queue or how long playback was paused.
- `STREAM_TOKEN_TTL_SECONDS` no longer needs to cover a whole queue's runtime — just the gap between minting a directive and Alexa fetching it. The 6-hour default is now headroom rather than a real constraint.

---

### 2026-08-26

#### Stop exposing the Plex token, and narrow this repo's scope to "the app"

The Plex token was being embedded directly in stream/thumbnail URLs (`?X-Plex-Token=...`) handed to Alexa, and the reverse proxy forwarded `/library/parts/` and `/library/metadata/` straight to Plex — meaning a real, non-expiring, full-account credential sat in every audio URL, Alexa's infrastructure, and access logs indefinitely.

- `get_stream_url`/`get_thumb_url` (`plex/client.py`) now return `https://<host>/stream/<token>` and `/thumb/<token>`, where `<token>` is an `itsdangerous`-signed, time-limited reference to the real Plex path — not the token itself.
- New `/stream/<token>` and `/thumb/<token>` routes in `app.py` verify the signature/expiry, then proxy the request to Plex, attaching the real `X-Plex-Token` as a header server-side (including `Range` passthrough for seeking). The token never leaves the container.
- Internal Plex API calls (`_get`) also moved the token from a query param to a session header.
- New env vars: `SECRET_KEY` (signing key — set explicitly so links survive restarts) and `STREAM_TOKEN_TTL_SECONDS` (default 6h, sized to outlive a full queue's playback). `PLEX_PUBLIC_HOSTNAME` is retired in favor of reusing `SKILL_HOSTNAME` for both the skill endpoint and stream/thumb URLs, since both now point at this app rather than Plex directly.
- Removed `apache-vhost.conf`, `nginx-vhost.conf`, and `docker-compose.yml`, and rewrote the README to drop domain/DDNS/SSL/reverse-proxy setup content. This repo now covers only the app/container; hosting and orchestration (Traefik, Ansible, etc.) live in a separate deployment repo.

---

### 2026-05-10

#### Song-by-artist disambiguation

Voice commands like "play the song baby by Justin Bieber" were being routed to the artist slot only, so the skill would shuffle the artist instead of playing the requested song. Alexa's NLU was dropping the song title because no sample utterance combined both slots, and short ambiguous song titles (e.g. "baby") tended to resolve as artists.

- Added five combined-slot samples to `interaction_model.json`: `play the song {song} by {artist}`, `play the track {song} by {artist}`, `play {song} by {artist}`, `I want to hear {song} by {artist}`, `put on {song} by {artist}`. **Requires re-uploading the interaction model in the Alexa Developer Console and rebuilding** for the new samples to take effect.
- `PlayMusicIntentHandler` now passes the artist value through to track search when both slots are filled.
- `resolve_play_request` accepts an `artist_filter` argument that narrows song results to tracks whose `grandparentTitle` matches (case-insensitive substring). If no track matches the filter, it falls back to the top result and logs a notice.
- Added a slot-debug log line that records all four slot values (`song`, `artist`, `album`, `playlist`) on every `PlayMusicIntent` so future NLU mis-routing is visible in the logs.

---

### 2026-04-26

#### New Discovery Commands

Added four new voice commands using Plex API sort and filter parameters:

- **Play recently played** (`PlayRecentlyPlayedIntent`) — queries `lastViewedAt:desc` for the top 100 played tracks and shuffles them. Falls back to a random 100-track sample from the full library if no play history exists. "Ask Plex to play music" with no qualifier routes here.
- **Play most played** (`PlayMostPlayedIntent`) — queries `viewCount:desc` for the top 100 tracks and shuffles them.
- **Play by genre** (`PlayGenreIntent`) — looks up the exact genre title from Plex's genre list (case-insensitive, partial match), then fetches and shuffles up to 100 tracks. "Ask Plex to play some Rock."
- **Play recently added** (`PlayRecentlyAddedIntent`) — fetches the 100 most recently added tracks sorted by `addedAt:desc`, filters to past 30 days; if empty, expands to past year; if still empty, responds that nothing new was found.

Also added `GENRE_TYPE` custom slot type to the Alexa interaction model with 22 common genres and synonyms.

---

### Development History

This project was built collaboratively with Claude AI (Anthropic) as a replacement
for the official Plex Alexa skill after Plex announced its discontinuation.

#### Core Features Built
- Flask + ask-sdk skill endpoint with proper Alexa AudioPlayer integration
- Plex API client with search for artists, albums, tracks, playlists
- Per-device in-memory queue manager for independent multi-device playback
- Decade-based search using Plex album decade filter
- Album art and metadata for Echo Show devices
- Fallback logic for tracks returned as album ratingKeys by Plex search
- Full track metadata fetch when search returns lightweight results

#### Infrastructure
- Docker container with gunicorn (single worker, 4 threads for shared queue state)
- Apache reverse proxy with path-based routing and HTTP method restrictions
- Docker secrets for Plex token
- iptables auto-heal script for Docker FORWARD chain bug on Linux

#### Known Issues Fixed
- ask-sdk-webservice-support API compatibility (WebserviceSkillHandler vs SkillAdapter)
- Plex search returns SearchResult[].Metadata not Metadata[] directly
- Queue split-brain with multiple gunicorn workers
- ClearQueue directive needed before REPLACE_ALL to flush Alexa's buffer
- track_to_info missing for decade search branch
- Plex token read from Docker secrets file path
- AudioPlayer interface must be enabled in Alexa developer console
