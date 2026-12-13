# ABS HA Player

Domain language for browsing Audiobookshelf libraries from Home Assistant, playing audio on Home Assistant speakers, and keeping listening progress synchronized with Audiobookshelf.

## Language

**Listener**:
An Audiobookshelf user account configured in Home Assistant with its own credentials, whose enabled libraries and listening progress stay separate from other accounts.
_Avoid_: User, account, profile

**Speaker**:
A Home Assistant media output device (such as a Chromecast or Sonos) that plays audio streams.
_Avoid_: Player, target, cast device

**Library**:
An audio collection (audiobooks or podcasts) on Audiobookshelf that a **Listener** has enabled for browsing in Home Assistant. Zero-audio e-book collections are excluded.
_Avoid_: Folder, shelf, collection

**Playable Item**:
An audiobook or podcast episode in a **Library** that has playable audio and tracks progress for a **Listener**.
_Avoid_: Media item, content, entry

**Local Position**:
The playback timestamp most recently played or paused on a **Speaker** during a **Playback Session** for a **Playable Item**.
_Avoid_: Cached position, client position

**Remote Position**:
The listening progress timestamp stored on Audiobookshelf for a **Listener** and **Playable Item**.
_Avoid_: Server position, cloud position

**Playback Session**:
An active listening lifecycle binding a **Listener**, a **Playable Item**, and a **Speaker** across start, play, pause, resume, and stop.
_Avoid_: Stream, cast session

**Bound Player**:
An optional Home Assistant media player entity created for a **Listener** and paired with one **Speaker**, providing direct **Library** browsing, pre-resume progress checks, and whole-book metadata on dashboard cards.
_Avoid_: Proxy player, wrapper entity, virtual speaker

**Agreement Tolerance**:
The maximum difference between **Local Position** and **Remote Position** treated as matching, allowing a paused **Speaker** to resume in place without seeking.
_Avoid_: Drift threshold, sync margin

**Read-Only Playback**:
A degraded **Playback Session** mode used when a **Speaker** cannot seek to a non-zero offset or cannot report playback position, playing audio without writing progress back to Audiobookshelf.
_Avoid_: Unsynced mode, safe mode
