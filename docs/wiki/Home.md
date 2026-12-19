# Nowheard Wiki

**Keep Spotify's social features without using Spotify.**

Nowheard is built for people who prefer Apple Music, Plex, Jellyfin, Navidrome, YouTube Music, Tidal, SoundCloud, or any other player — but still want **Spotify Blends**, **Discord**, **Instagram**, and **Tunesimo** because everyone and everything uses Spotify. It runs headless in a low-RAM Docker container (`linux/amd64` and `linux/arm64`) with no Spotify Premium and no 24/7 Mac required.

## Guides

1. **[Deployment](Deployment.md)** — Docker Compose, Coolify, Portainer, and Raspberry Pi 5 behind a Tailscale / Headscale VPS proxy.
2. **[Sources & Clients](Sources-and-Clients.md)** — Apple Music (1-Click MusicKit, `.p8`, Web Token), Spotify Free, Plex, Jellyfin, Navidrome / Subsonic, WebScrobbler, ListenBrainz / Koito, Last.fm, Maloja, and webhooks.
3. **[Pipeline, Discord RPC & Live Badge](Pipeline-and-Discord.md)** — Regex Metadata Transformers, Dead Letter Queue, native Discord Rich Presence, and the Apple-style `/badge.svg`.
4. **[Unified Library & Playlist Sync](Library-and-Playlists.md)** — Cross-platform library management, automatic Spotify → Apple Music playlist mirroring, ISRC matching, and Universal Link Converter.
5. **[Security & Troubleshooting](Security-and-Troubleshooting.md)** — AES-256-GCM encryption, `scrypt` multi-user administration, RAM tuning, and common fixes.
6. **[Moving Your History](Moving-Your-History.md)** — Import from Last.fm, Spotify, ListenBrainz, or any CSV, and export every scrobble.

## Architecture Overview

```
Sources: Apple Music · Plex · Jellyfin · Navidrome/Subsonic
         WebScrobbler · Last.fm · ListenBrainz/Koito · iOS Shortcuts
                                │
                                ▼
             Metadata Transformers (Presets + Custom Regex)
                   & Optional Ignore Filters / Quiet Hours
                                │
                                ▼
                   SQLite Queue & Fan-Out Dispatcher
          ┌─────────────────────┴─────────────────────┐
          ▼                                           ▼
  Spotify Free Engine                        Scrobble Clients
  (Cache → ISRC/Search/Deezer → Web player)  · Last.fm (API 2.0)
  Headless Chrome (amd64/arm64 +             · ListenBrainz / Koito
   Widevine DRM + uBlock Origin Lite)        · Maloja
  Silent PulseAudio Null-Sink                └─► Dead Letter Queue
          │                                      (exponential backoff)
          ▼
  Spotify Blends · Discord · Instagram · Tunesimo · Live /badge.svg
```

## Legal & Account Responsibility

Nowheard is an independent, community-maintained open-source project provided **"AS IS"** without warranty of any kind. It is not affiliated with, endorsed by, or connected with Apple Inc., Spotify AB, Last.fm Ltd., MetaBrainz Foundation, Discord Inc., Meta Platforms, Inc., Plex Inc., Jellyfin, Navidrome, Maloja, Koito, WebScrobbler, Google LLC, SoundCloud, Tidal, Qobuz, Cloudflare, Inc., or uBlock Origin. You are solely responsible for your self-hosted deployment, credentials, and compliance with third-party Terms of Service.
