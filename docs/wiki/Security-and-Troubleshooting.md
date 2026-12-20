# Security & Troubleshooting

## Security Architecture

- **AES-256-GCM At-Rest Encryption:** Every sensitive secret stored in SQLite (`apple_private_key`, `apple_user_token`, `apple_dev_token`, `spotify_sp_dc`, `spotify_client_secret`, `lastfm_api_secret`, `lastfm_session_key`, `listenbrainz_token`, `webhook_token`, `badge_token`, `notify_webhook_url`, `plex_token`, `jellyfin_api_key`, `subsonic_password`, `maloja_api_key`) is encrypted with `enc:v1:` AES-256-GCM. Supply your own `AIRSCROBBLE_ENCRYPTION_KEY` environment variable or let Nowheard auto-generate a `0600` 32-byte key in `data/.master.key`.
- **Multi-User & Role-Based Access (`/account`):** Passwords are hashed with salted **scrypt** (`n=16384, r=8, p=1`) and verified in constant time. Admins invite people with one-time links, send password reset links, and remove accounts. The main account can't be removed. Each person has their own database file in `data/people/`, with their own history, connections, and tokens. Changing a password increments `session_version` and immediately signs out all other sessions.
- **Session & HTTP Hardening:** `HttpOnly`, `SameSite=Lax` cookies, automatic `X-CSRF-Token` enforcement on mutating requests, sliding-window IP login rate limiting (5 attempts / 15 min), and strict headers (`X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, HSTS over HTTPS).

## RAM & Performance Tuning

- **Idle Chrome Sleep (`IDLE_SLEEP_MINUTES`):** Defaults to `20` minutes. When inactive, Chrome shuts down completely (~45 MB idle RAM on Raspberry Pi 5). Set to `0` if you prefer Chrome to stay warm for instant track switching.
- **Poll Interval (`POLL_INTERVAL_SECONDS`):** Defaults to `5` seconds for responsive real-time detection.
- **Low-RAM Runtime:** Chrome runs with capped renderer processes (`--renderer-process-limit=2`) and a 256 MB V8 heap cap; Xvfb runs at 16-bit color depth; Gunicorn runs 1 worker with 4 threads.

## Troubleshooting

### Spotify API returns `HTTP 429`
Spotify frequently rate-limits `api.spotify.com/v1/search` for web-player tokens. Nowheard automatically cools down API search for 15 minutes and resolves tracks through Deezer ISRC lookups and the Spotify web player search instead — no action needed.

### Last.fm returns `403 Forbidden` or `error 33`
Last.fm requires an active **Last.fm Pro** subscription on the API key owner's account to call `user.getRecentTracks`. Switch your inbound source to **ListenBrainz / Koito** (100% free), **Plex**, **Jellyfin**, **Navidrome**, or **WebScrobbler**.

### Coolify VPS gets `Connection refused` to Pi 5
In Coolify, use **Ports Mappings** (or `BIND_IP=100.64.0.1` in `coolify-compose.yml`), not **Ports Exposes**. Confirm with `ss -tulpn | grep 5000` on the Pi 5 and allow `tailscale0` in `ufw` if enabled.

### Scrubbing / Pausing Inside an Apple Music Track
Apple Music's cloud API (`GET /v1/me/recent/played/tracks`) only reports track changes (including skipping or going back to a previous song), not live playhead seconds or mid-song pause state. For exact second-by-second local playback tracking on macOS, use the native Swift app in `Sources/AirScrobble/`.

## Backup & Restore

Go to **Settings → Backup & Restore**. A backup has your own history, settings, and library. It never includes anyone else on the server, so each person makes their own. To save everyone at once, copy the whole `data` folder while Nowheard is stopped.

- **Moving to another server:** add a backup password before downloading, then enter it when you restore. Your saved logins come with you. Without a password, everything else is restored and Nowheard lists the services to connect again. A forgotten backup password can't be recovered.
- **Restoring on the same server:** no password needed.
- **If something goes wrong:** Nowheard checks the file before changing anything and keeps a copy of your current data in `data/backups/`. The last three copies are kept. To go back, restore the newest `before-restore-….db` file.

Versions before December 2026 could damage the database if a song was saved during a restore. Update before restoring. Backups made with older versions still work.
