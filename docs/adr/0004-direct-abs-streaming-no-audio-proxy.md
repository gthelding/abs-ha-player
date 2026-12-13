# Direct ABS streaming without a custom HA audio proxy

Audio streams use Audiobookshelf's unauthenticated, Range-capable `/public/session/{id}/track/{index}` URLs directly on the configured server URL (such as an HTTPS reverse proxy), and cover art uses `{base_url}/api/items/{id}/cover` (with Home Assistant's built-in `media_player` image proxy enabled on **Bound Players**). Because the Audiobookshelf server is reachable over HTTPS from both **Speakers** and dashboards, omitting a custom HA audio/cover HTTP proxy avoids duplicating bandwidth through Home Assistant and removes custom URL-signing and Range-relay complexity.

## Considered Options

- **Custom HA HTTP proxy for audio and cover art**: Supports Tailscale-only or IoT-isolated ABS hosts that **Speakers** cannot reach directly, at the cost of relaying all audio through Home Assistant and maintaining signed proxy endpoints.
