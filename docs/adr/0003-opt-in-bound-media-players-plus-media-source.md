# Opt-in Bound Players alongside Media Source

The integration exposes both a Home Assistant `media_source` (usable from any **Speaker**) and opt-in **Bound Player** `media_player` entities for **Speakers** explicitly selected in integration options. Raw HA **Speakers** cannot be intercepted before unpausing and open HA's root Media Browser rather than Audiobookshelf directly, so **Bound Players** give dashboard media cards direct **Library** browsing, pre-resume **Remote Position** checks with no audio blip, whole-book metadata across multi-file rips, and a clean entity target for future voice control, while `media_source` plus a **Speaker** state watcher still covers ad-hoc playback and external **Speaker** controls.

## Considered Options

- **Media Source and state watcher only**: No extra `media_player` entities, but dashboard cards open HA's generic Media Browser, unpausing checks **Remote Position** only after audio starts (~1s blip), and multi-file audiobooks show single-track duration.
- **Single Bound Player per Listener with Speaker source picker**: Fewer entities, but room-specific dashboard cards all share one active **Speaker** selection.
