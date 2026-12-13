# ABS session sync and close with progress PATCH fallback

Progress writes during an active **Playback Session** use Audiobookshelf's session lifecycle (`POST /api/session/{id}/sync` while playing and on pause, and `POST /api/session/{id}/close` with the final position on stop), falling back to `PATCH /api/me/progress/{itemId}` (or `/{episodeId}` for podcasts) if the ABS session has expired. Keeping the ABS session open while paused preserves the unauthenticated `/public/session/{id}/track/{index}` stream URL for resume, and session sync updates both **Remote Position** and Audiobookshelf listening-time statistics.

## Considered Options

- **Direct `PATCH /api/me/progress` only**: Simpler write path and closes the ABS session without sync data on stop, but HA listening time is omitted from ABS statistics and closing a session on pause risks invalidating the stream URL on resume.
