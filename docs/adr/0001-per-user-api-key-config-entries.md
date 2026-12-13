# Per-user API key config entries instead of an admin key

Each **Listener** is configured as its own Home Assistant config entry using that user's own Audiobookshelf API key, rather than storing an admin API key to mint per-user keys on demand. Because this integration does not provide server-wide admin sensors and Home Assistant's `media_source` API does not pass the calling HA user's identity to browse or resolve calls, a single per-user key is sufficient for every browse, playback, and `/api/me/progress` operation while maintaining least-privilege credentials in Home Assistant.

## Considered Options

- **Admin key with linked-user key minting** (Audiobookshelf Plus pattern): Avoids asking household members to paste keys, but stores full ABS admin credentials in Home Assistant without needing admin endpoints.

## Consequences

- With one configured **Listener**, the Media Browser opens directly to their **Libraries**. With multiple configured **Listeners**, the top level groups by **Listener** so each person's browse tree and progress stay isolated.
