# ABS HA Player

A Home Assistant custom integration (`abs_ha_player`) for browsing Audiobookshelf libraries, playing audiobooks and podcasts on Home Assistant speakers, and keeping listening progress synchronized with Audiobookshelf.

Built to bypass Music Assistant for audiobooks after persistent resume-position clobbering, while remaining focused strictly on browsing, playback, and progress sync. It runs standalone and can coexist with [Audiobookshelf Plus](https://github.com/free9d9/ha-audiobookshelf) without duplicating sensors or Socket.IO listeners.

> **Status:** Architecture and specification are finalized ([Issue #1](https://github.com/gthelding/abs-ha-player/issues/1)); implementation is in progress.

## Features

- **Media Browser (`media_source`)**: Browse enabled audio libraries on any compatible Home Assistant speaker (Chromecast, Sonos, etc.):
  - Root **Continue Listening** (filtered to enabled libraries)
  - Audiobook libraries organized into **In Progress**, **Series** (series -> books -> chapters), **Authors** (author -> books -> chapters), and **All Books** (A-Z buckets)
  - Podcast libraries organized into **Shows -> Episodes** (newest first)
  - Zero-audio e-book libraries and items are excluded automatically
- **Opt-in Bound Players (`media_player`)**: Tick specific room speakers in setup or options to create dedicated `media_player` entities for dashboard cards:
  - Stock `media-control` cards open Browse directly inside your enabled Audiobookshelf libraries
  - Tapping Play while idle triggers one-tap Continue Listening
  - Resuming from pause checks Audiobookshelf remote progress before unpausing the speaker
  - Displays whole-book title, author, chapter, cover art, and duration across multi-file audiobooks
  - Passes volume and mute through to the bound speaker and maps Next/Previous Track to chapter navigation (or +/-30s skip when no chapters exist)
- **Least-privilege per-Listener auth**: One config entry per Audiobookshelf user using that user's own API key. No Audiobookshelf admin key is stored in Home Assistant.
- **Direct streaming**: Streams via Audiobookshelf's unauthenticated, Range-capable `/public/session/{id}/track/{index}` URLs on your configured server so no API key is ever handed to a speaker and no custom Home Assistant audio proxy is required.
- **Speaker quirk protection**: Waits until a speaker reaches `playing` before checking `SEEK` (Chromecast behavior), rejects talkback/chime devices lacking `PAUSE`, handles multi-file track auto-advance, and degrades unseekable or positionless speakers to read-only playback so saved progress is never overwritten.

## How Progress Sync Works

- **Start and resume**: Reads remote progress from Audiobookshelf (resolving multiple entries by newest `lastUpdate`) and compares it against local position using a 5-second agreement tolerance. Local position is never written over remote during this check. If they agree on a paused speaker, playback resumes in place; if they disagree or local is absent, playback starts or seeks to the remote position.
- **Chapter selection and finished items**: Picking a specific chapter jumps directly to that chapter's start timestamp and syncs normally once playing. Picking an item marked finished starts from `0:00`.
- **While playing, paused, and stopped**: Syncs every 20 seconds while playing via `POST /api/session/{id}/sync`, syncs immediately on pause (keeping the ABS session open so the stream URL stays valid), and closes with the final position on stop via `POST /api/session/{id}/close`. Falls back to `PATCH /api/me/progress` if a session expired during a long pause.
- **Room handoff and external takeover**: Each configured listener keeps at most one active Home Assistant playback session. Starting playback on another speaker stops, syncs, and closes the previous speaker first. If another app (Spotify, YouTube, TTS) takes over the speaker, the integration saves the last known position from the prior state and closes the ABS session.

## Requirements

- Home Assistant Core 2026.10 or newer
- An Audiobookshelf server reachable from Home Assistant and from your target speakers (for example over HTTPS)
- A per-user Audiobookshelf API key (**Audiobookshelf -> Settings -> API Keys**, created with no expiry)

## Installation

### HACS (Custom Repository)

1. In HACS, add `https://github.com/gthelding/abs-ha-player` as a custom integration repository.
2. Download **ABS HA Player** and restart Home Assistant.
3. Go to **Settings -> Devices & Services -> Add Integration -> ABS HA Player**.

### Manual

Copy `custom_components/abs_ha_player/` into your Home Assistant `config/custom_components/` directory and restart Home Assistant.

## Configuration

1. Enter your Audiobookshelf server URL and your user's API key.
2. Tick the audio libraries you want exposed in the Media Browser and dashboard cards.
3. Optionally tick the speakers that should get dedicated **Bound Player** entities.

Both library and speaker selections can be changed later under the integration's **Configure** options. Additional household members can be added as separate config entries with their own API keys.

## Out of Scope

- Multi-room synchronous playback (use Music Assistant)
- Non-Audiobookshelf media sources
- Queue management, DSP, or equalizer controls
- Server-wide Audiobookshelf admin sensors, listening-stats sensors, or Socket.IO event streams

## Documentation

- [Domain Glossary](GLOSSARY.md)
- [Architecture Decision Records](docs/adr/)
- [Specification (Issue #1)](https://github.com/gthelding/abs-ha-player/issues/1)
