# Direct ABS streaming without a custom HA audio proxy

Audio streams use Audiobookshelf's unauthenticated, Range-capable `/public/session/{id}/track/{index}` URLs directly on the configured server URL (such as a private LAN/WireGuard endpoint or HTTPS reverse proxy). Cover art is proxied through Home Assistant so private `http://` server URLs render on HTTPS dashboards and isolated client subnets without mixed-content failures: **Bound Players** use Home Assistant's built-in `media_player` image proxy (`_attr_media_image_remotely_accessible = False`), and `BrowseMedia` thumbnails use an authenticated `/api/abs_ha_player/cover/{entry_id}/{item_id}` HTTP view. Keeping audio direct avoids relaying large streams and HTTP Range requests through Home Assistant while cover proxying keeps UI artwork working across all client networks.

## Considered Options

- **Custom HA HTTP proxy for audio and cover art**: Supports isolated ABS hosts that **Speakers** cannot reach directly, at the cost of relaying all audio bandwidth and Range requests through Home Assistant.
- **Direct ABS URLs for both audio and `BrowseMedia` thumbnails**: Avoids any custom HTTP view, but breaks Media Browser thumbnails via browser mixed-content blocking when Home Assistant is accessed over HTTPS and Audiobookshelf is configured via a private `http://` LAN or tunnel address.
