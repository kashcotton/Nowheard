<p align="center">
  <img src="static/logo.svg" alt="Nowheard" width="88" height="88">
</p>

<h1 align="center">Nowheard</h1>

<p align="center">
  <strong>Every play. Everywhere you listen.</strong><br>
  A self-hosted scrobbler for Apple Music, Plex, Jellyfin, Navidrome, and your browser. It sends your plays to Last.fm, ListenBrainz, and Maloja, shows them on Discord, and keeps your Spotify Blends, Instagram, and Tunesimo up to date without Spotify Premium.
</p>

> [!NOTE]
> **Last.fm Pro:** sending scrobbles *to* Last.fm is free with any account. Reading your plays *from* a Last.fm account (as a source, or to import history) needs an API key from an account with Last.fm Pro. Without Pro, you can still [bring over your whole Last.fm history with a file](docs/wiki/Moving-Your-History.md#export-your-lastfm-history-without-an-api-key), or use ListenBrainz, which is free both ways.

<p align="center">
  <a href="https://nowheard.pages.dev/demo">Live Demo</a> ·
  <a href="https://nowheard.pages.dev">Auth Portal</a> ·
  <a href="docs/wiki/Home.md">Wiki</a> ·
  <a href="https://nowheard.pages.dev/wiki">Web Docs</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#deployment">Deployment</a> ·
  <a href="https://ko-fi.com/kashcotton">Donate on Ko-fi</a> ·
  <a href="#legal--disclaimers">Legal &amp; Disclaimers</a>
</p>

```sh
curl -fsSL https://nowheard.pages.dev/install.sh | sh
```

---

> [!WARNING]
> **Use at your own risk.** Nowheard is provided strictly for personal, educational, and self-hosted use. The maintainers and contributors are **not responsible** for your Spotify, Apple Music, Last.fm, ListenBrainz, Discord, Instagram, or any other connected platform accounts — including any warnings, session revocations, rate limits, restrictions, suspensions, bans, or unintended changes to your listening history, scrobbles, or playlists. Automated web playback and session-cookie usage may conflict with third-party Terms of Service; you assume full responsibility for how you configure and run this software.

## Why Nowheard?

If you prefer **Apple Music** — or self-host your music on **Plex, Jellyfin, or Navidrome**, or listen on **YouTube Music, Tidal, Qobuz, SoundCloud, or Bandcamp** — you shouldn't have to switch to Spotify or pay for a second subscription just because your friends use **Spotify Blends** and apps like **Discord, Instagram, and Tunesimo** are built around Spotify.

Nowheard solves this cleanly: it runs headless on any `amd64` or `arm64` Docker host (Raspberry Pi 5, Linux VPS, NAS, or home server), captures what you're listening to across all your devices, matches each track on Spotify, and streams it silently inside an isolated **Spotify Free** web session with **uBlock Origin Lite** built in — while also acting as a full multi-scrobble hub for **Last.fm**, **ListenBrainz / Koito**, and **Maloja**.

<p align="center">
  <img src="docs/screenshots/listen-now-dark.jpg" alt="Nowheard Listen Now" width="100%">
</p>

## Key Capabilities

| Capability | Details |
| :--- | :--- |
| **Guided Setup** | First launch asks you to create an account (no default password), then a step-by-step setup asks where you listen, connects and tests each service, and turns on Discord. Reopen it any time from **Setup Guide**. |
| **Listen Now** | See the song playing right now on any source, with artwork, live progress, Discord status, today's and this week's listening, and recent scrobbles. |
| **Replay** | Your own year in music for the last 7 or 30 days, any month, or any year: minutes listened, top artists, songs and albums, listening clock, daily chart, best streak, artist photos, a shareable image, and a story-style Replay video (1080×1920 MP4 with a song preview soundtrack) you can save or post. |
| **Scrobble Editor** | Search your whole history, fix a title or artist, change the time, delete mistakes, or resend a play to every service. |
| **Move In, Move Out** | Bring your history from Last.fm, Spotify, ListenBrainz, or any CSV, with a preview before anything is added. Imports skip duplicates, survive restarts, and can be undone. Export every scrobble any time. [How it works](docs/wiki/Moving-Your-History.md). |
| **Discord Status** | "Listening to" with album art, a real progress bar, and a song link. Works directly when Nowheard runs next to Discord, or through a tiny helper script when it runs on a server or Raspberry Pi. |
| **Spotify Free Playback** | Drives native Google Chrome (with Widevine DRM on both `amd64` and `arm64`) routed to a silent PulseAudio null-sink. No Spotify Premium subscription required. |
| **Full-Song & Fast Modes** | Streams full tracks by default so **Discord ("Listening to Spotify")**, **Instagram**, **Tunesimo**, and **Spotify Blends** stay live; transitions cleanly when you switch songs after clearing the 30-second stream threshold. |
| **Built-in Ad Blocking** | Bundles **uBlock Origin Lite (MV3)** in the container image alongside Spotify network-level route blocking and an automatic ad-wait fallback. |
| **Headless Apple Music** | Polls Apple Music cloud history (`GET /v1/me/recent/played/tracks`) across iPhone, iPad, HomePod, Apple TV, Mac, Android, and Web — no Mac required. |
| **YouTube Music, Any Device** | Reads your YouTube Music history every few seconds while you listen, so plays on iPhone, Android, TVs, and speakers count too. Works out when each song started, leaves out songs you skipped, catches up after downtime, and doesn't count a play twice if Web Scrobbler or Pano Scrobbler also sends it. Unofficial, so you may need to sign in again now and then. A song on repeat counts once. |
| **Spotify, No Extra Server** | Scrobble what you play in the Spotify app on any device, without Last.fm or ListenBrainz in between. Uses Spotify's official sign-in. Skipped songs don't count, and plays missed during downtime are filled in from Spotify's recent history. Someone with Spotify Premium makes one free Spotify app, and up to five people can share it. |
| **Works With Last.fm Apps** | Apps that let you enter their own Last.fm, GNU FM, or Libre.fm address can send plays straight to Nowheard at `/2.0/`. Now playing, batches, and loved songs work too. |
| **Charts & Loved Songs** | See every artist, album, and song you've played, with a page for each one: plays, listening time, rank, and history by month and year. Press the heart to keep a song in Loved. If Last.fm is connected, it's loved there too. |
| **Apple Music → Last.fm Scrobbler** | Optional built-in Last.fm API 2.0 scrobbler with 1-click OAuth and three layers of anti-duplicate & anti-loop protection (local dedupe log, 15-minute poll suppression, and live check against your recent Last.fm history before scrobbling). |
| **One-Click MusicKit Auth** | Authorize via official Apple MusicKit JS at [nowheard.pages.dev](https://nowheard.pages.dev/connect) with zero Apple Developer account required, or bring your own `.p8` MusicKit key. |
| **Works With Any Last.fm Source** | Not limited to Apple Music — any platform or player that scrobbles to Last.fm (YouTube Music, Tidal, Qobuz, SoundCloud, Plex / Plexamp, Jellyfin, Navidrome, Deezer, Bandcamp, Amazon Music, and more) syncs automatically with live Now Playing and recent-scrobble catch-up, plus `POST /api/scrobble` for iOS Shortcuts and scripts. |
| **Persistent SQLite Queue** | Deduplicates and queues every track so back-to-back albums and offline listening sessions are never dropped. |
| **Unified Music Library** | Centralize your saved songs across **Apple Music**, **Spotify**, **YouTube Music** (playlists), and **SoundCloud** (public likes) in one searchable dark-mode catalog with platform badges, two-way **Sync Missing → Apple / Spotify** (works on Spotify Free), and CSV/JSON export. |
| **Transfer** | Move playlists, albums, and liked songs between Spotify, Apple Music, YouTube Music, and TIDAL, from SoundCloud playlists and Likes, from public Deezer links, or to and from a file. Review every match first: pick a similar song, search for another, or skip it. Turn on Keep in Sync to add new songs automatically. |
| **Blends & Playlist Sync** | Mirror any Spotify playlist or Blend directly into your Apple Music library with batched ISRC matching, description sync, cached cover thumbnails (with 1-click download), and automatic 30-minute snapshot-based updates. |
| **Universal Link Converter** | Paste any Spotify, Apple Music, YouTube Music, or SoundCloud track URL in the dashboard (or call `POST /api/convert` from an iOS Shortcut) for instant cross-platform links. |
| **ListenBrainz, Koito & Maloja** | 100% free ListenBrainz-compatible inbound sync and outbound scrobbling with custom API URL support (`LISTENBRAINZ_URL`) for self-hosted servers like **Koito** and **Maloja**. |
| **Private Insights** | Built-in local analytics (7d / 30d / all-time top artists, top tracks, active streak, match accuracy), counting every play from every source and import, kept on your own server. |
| **Ignore Filters & Quiet Hours** | Exclude ambient/sleep artists or keywords (e.g. *White Noise, Rain Sounds*) and pause Spotify syncing during quiet hours so background audio never pollutes your Blends or Discord status. |
| **Smart Spotify Matching** | Gathers candidates from exact ISRC lookups, cleaned-up Spotify searches, Deezer (to find a missing ISRC), and the Spotify web player itself, then ranks them by title, artists, song length, album, and version. Live, remix, sped-up, karaoke, and cover versions are only picked when that's what you played, non-Latin titles work, unplayable tracks are skipped, and misses are remembered. Map any song to a Spotify link by hand when needed. |
| **Performance & Ops** | Runs on Gunicorn WSGI with real-time Server-Sent Events (`/api/stream`), automatic Idle Chrome Sleep mode (~45 MB idle RAM on Pi 5), live in-app Logs (`/logs`), global Pause/Skip controls, 1-click SQLite Backup & Restore, PWA installability, and an embeddable Live "Now Playing" SVG Badge (`/badge.svg`). |
| **Security & Multi-User** | Encrypts all stored tokens and keys at rest with **AES-256-GCM** (`NOWHEARD_ENCRYPTION_KEY` or `0600` master key), hashes passwords with salted **scrypt**, enforces brute-force login rate limiting, CSRF tokens, and strict HTTP security headers. |
| **A Place for Everyone** | Invite family or friends with a one-time link. Each person gets their own history, Replay, stats, connections, imports, and backups, kept in their own database file. Nobody can see anyone else's music in the app, admins included. |
| **Multi-Scrobble Pipeline** | Full multi-source to multi-client engine (`/pipeline`, shown as **Connections**): poll or receive webhooks from **Apple Music**, **Plex**, **Jellyfin**, **Navidrome / Subsonic**, **WebScrobbler**, **Last.fm**, **ListenBrainz / Koito**, and **iOS Shortcuts**, clean metadata with **Regex Transformers** (with live playground), fan out simultaneously to **Spotify**, **Last.fm**, **ListenBrainz / Koito**, and **Maloja** with loop protection, and automatically recover failed deliveries via the **Dead Letter Queue**. |

<p align="center">
  <img src="docs/screenshots/replay-dark.jpg" alt="Nowheard Replay" width="100%">
</p>

<p align="center">
  <img src="docs/screenshots/scrobbles-dark.jpg" alt="Nowheard Scrobbles" width="100%">
</p>

## Architecture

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
  (ISRC-First Matcher + Override)            · Last.fm (API 2.0)
  Headless Chrome (amd64/arm64 +             · ListenBrainz / Koito
   Widevine DRM + uBlock Origin Lite)        · Maloja
  Silent PulseAudio Null-Sink                └─► Dead Letter Queue
          │                                      (auto-retry backoff)
          ▼
  Spotify Blends · Discord · Instagram · Tunesimo
```

- **Decoupled low-RAM workers:** Source polling, Spotify playback, playlist sync, and Dead Letter Queue recovery run on separate background threads. Idle Chrome Sleep mode automatically shuts down the browser when inactive (~45 MB idle RAM on Raspberry Pi 5).
- **Encrypted at rest:** Every stored token, cookie, API key, and private key is encrypted in SQLite using **AES-256-GCM** (`NOWHEARD_ENCRYPTION_KEY` or an auto-generated `0600` master key). Older `AIRSCROBBLE_*` variable names keep working.
- **Session resilience:** Short-lived Spotify access tokens refresh automatically inside the browser session, rotated `sp_dc` cookies are persisted back to SQLite, and optional webhook alerts notify you if a session ever requires re-authentication.
- **Reverse-proxy ready:** Built-in Werkzeug `ProxyFix` middleware, strict security headers, and CSRF protection work cleanly behind Traefik, Caddy, Nginx, or Cloudflare Tunnel.

---

## Deployment

### Quick install (Raspberry Pi, VPS, Home Server, Mac)

```sh
curl -fsSL https://nowheard.pages.dev/install.sh | sh
```

You need [Docker](https://docs.docker.com/get-started/get-docker/) and about 5 GB of free space. Open the link it shows and create your account. Run the same command again to update. [Ports, uninstalling, and more](docs/wiki/Deployment.md#quick-install).

### Docker Compose (build it yourself)

```sh
git clone https://github.com/kashcotton/Nowheard.git nowheard
cd nowheard
cp .env.example .env
docker compose up -d --build
```

Open `http://<your-server-ip>:5000`, enter the setup code from `docker logs nowheard`, create your account, and follow the setup. Nothing needs to be edited in `.env`: the session secret and encryption key are generated on first start and kept in `data/`. Set `DASHBOARD_PASSWORD` only if you prefer a fixed admin login.

### Coolify

Nowheard ships with [`coolify-compose.yml`](coolify-compose.yml) pre-configured for Coolify.

1. In Coolify, select **+ New Resource** → **Public Git Repository** (or **Git Repository with GitHub App** for automatic deployments).
2. Enter `https://github.com/kashcotton/Nowheard`.
3. Set **Build Pack** to **Docker Compose** and **Docker Compose Location** to `/coolify-compose.yml`.
4. Coolify automatically generates `DASHBOARD_PASSWORD` and `FLASK_SECRET_KEY`, attaches persistent volumes (`/app/data`, `/app/browser_data`), allocates `shm_size: 1gb` for Chrome, and routes HTTPS to port `5000`.
5. Review **Environment Variables** to note your generated `DASHBOARD_PASSWORD`, assign your domain under **Domains**, and click **Deploy**.

> **Tailscale / Headscale VPS-to-Pi proxy:** Leave **Domains** empty on the Pi 5 resource, set `BIND_IP=<PI_MESH_IP>` (e.g. `100.64.0.1`) in Environment Variables, and proxy your VPS domain to `http://<PI_MESH_IP>:5000`.

### Portainer

Deploy [`portainer-stack.yml`](portainer-stack.yml) as a Portainer Stack using the multi-arch `ghcr.io/kashcotton/nowheard:latest` image (`linux/amd64` and `linux/arm64`). Open it after deploying and create your account.

---

## Configuration

Sign in to the web dashboard and open **Settings**.

<p align="center">
  <img src="docs/screenshots/setup-mobile-dark.jpg" alt="Nowheard setup on iPhone" width="320">
</p>

### 1. Apple Music

Select one of three modes under **Apple Music (Cloud History)**:

- **Nowheard Auth Portal (Recommended — 1-Click, no Apple Developer account):**
  1. Leave the Auth Portal URL at `https://nowheard.pages.dev`.
  2. Click **Connect Apple Music** and complete Apple's official MusicKit sign-in.
  3. You are returned to Settings with **Music User Token** pre-filled. Click **Save Settings** and run **Test Apple Music**.
- **Own MusicKit Key (Apple Developer account):**
  1. In the [Apple Developer Portal](https://developer.apple.com/account), copy your 10-character **Team ID** under **Membership details**.
  2. Under **Identifiers → `+` → Media IDs**, register a Media ID with **MusicKit** enabled.
  3. Under **Keys → `+`**, create a **MusicKit** key linked to that Media ID, copy the 10-character **Key ID**, and download the `.p8` file.
  4. Enter your Team ID, Key ID, and `.p8` key in Settings, click **Save Settings**, then click **Connect Apple Music**.
- **Web Token Fallback:**
  1. Sign in to [music.apple.com](https://music.apple.com), open DevTools (`F12`) → **Application** → **Cookies**, and copy `media-user-token`.
  2. Paste it into **Music User Token**, click **Save Settings**, and run **Test Apple Music**.

### 2. Spotify

1. Sign in to [open.spotify.com](https://open.spotify.com), open DevTools (`F12`) → **Application** → **Cookies**, and copy the **`sp_dc`** cookie.
2. Paste `sp_dc` under **Spotify Playback** and keep mode on **Free Web Player (Recommended)** (or select **Premium Web API** if you have Premium and want to target an active Spotify Connect device).
3. *(Optional)* Provide a Spotify **Client ID** and **Client Secret** from the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) as an additional search-token fallback.
4. Click **Save Settings** and run **Test Spotify**.

### 3. ListenBrainz (Recommended — 100% Free) & Last.fm

**Using ListenBrainz (any music platform — free, zero API key needed):**
If you listen on **YouTube Music, Tidal, Qobuz, SoundCloud, Plex / Plexamp, Jellyfin, Navidrome, Deezer, Bandcamp, Amazon Music**, or any player supported by Web Scrobbler / Pano Scrobbler / Finale / Cider:
1. Create a free account at [listenbrainz.org](https://listenbrainz.org) — or use any self-hosted ListenBrainz-compatible server like **Koito** (`https://koito.yourdomain.com/apis/listenbrainz/1`) or **Maloja** by setting **API Base URL**.
2. In Nowheard Settings, select **ListenBrainz** (or **All Enabled**), enter just your **ListenBrainz Username**, click **Save Settings**, and run **Test ListenBrainz**.
3. *(Optional)* Paste your ListenBrainz User Token to also submit Apple Music plays to ListenBrainz automatically.

**Using Last.fm (requires a Last.fm Pro API key):**
> **Note:** Last.fm now enforces an active **Last.fm Pro** subscription on the API key owner's account (`error 33`) to read `user.getRecentTracks`. If you do not have Last.fm Pro, use **ListenBrainz** above instead.

1. If you have a Last.fm Pro API key, set **Listening Source** to **Last.fm** (or **All Enabled**), enter your **Last.fm Pro API Key** and **Username**, click **Save Settings**, and run **Test Last.fm**.
2. **Scrobbling Apple Music plays to Last.fm (zero dual scrobbles):** Enter your Last.fm **API Key** and **Shared Secret**, save, then click **Connect Last.fm Scrobbler**. Built-in duplicate and loop protection checks both Nowheard's local scrobble log and your last 5 tracks on Last.fm before scrobbling, so external scrobblers never create duplicates and outbound scrobbles never loop back into your Spotify queue.

### Spotify

1. Open [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) with a Spotify Premium account and create an app.
2. Under **Redirect URIs**, add the address shown in Nowheard's **Setup Guide**. Tick **Web API** and save.
3. Under **User Management**, add the email of each Spotify account that will use it. Free accounts are fine, up to five in total.
4. Copy the **Client ID** into Nowheard's **Setup Guide → Spotify** and press **Sign In**.

Everyone on the server can use the same Client ID once an admin has saved it, and each person signs in with their own Spotify account. Nothing played before connecting is scrobbled. Podcasts, private sessions, and local files may not appear, because Spotify doesn't always share them.

If your server has no https address, Spotify sends you to `nowheard.pages.dev/spotify` first. That page shows your server's address and takes you back when you press **Continue**. It doesn't save anything.

If Spotify is already connected to your Last.fm or ListenBrainz account, turn that off there, or don't send to the same account from Nowheard, so plays aren't counted twice.

### Apps made for Last.fm

Use these in any app that lets you enter its own Last.fm, GNU FM, or Libre.fm address. If the app offers ListenBrainz with a custom address, use that instead; both work.

| Setting | Value |
| :--- | :--- |
| Address | `https://your-nowheard-url/2.0/` |
| Username | Your Nowheard username |
| Password | Your token from **Setup Guide → Other Apps** (your Nowheard password also works in newer apps) |
| API key and secret | Anything, if the app asks |

Some phone apps only accept `https` addresses. Apps that ask for a sign-in page can use `https://your-nowheard-url/api/auth/`, and older ones can use `https://your-nowheard-url/?hs=true`.

### YouTube Music

1. In the **Setup Guide**, choose **YouTube Music**.
2. Follow the steps to copy your sign-in from a computer browser, then press **Save & Test**. Nowheard shows the last song you played if it worked.
3. Turn it on or off any time under **Connections**. If you already connected YouTube Music for Transfer, you only need the switch.

**Brand accounts** and second channels work too. Switch to that account in YouTube Music (your picture, then **Switch account**) before you copy the sign-in. Nowheard shows which account it connected to. To change accounts later, switch and paste again.

Watch history has to be on in your Google account, because that's what Nowheard reads. Nothing you played before connecting is scrobbled. The sign-in is encrypted on your server.

### 4. Multi-Scrobble Pipeline (Plex, Jellyfin, Navidrome, WebScrobbler & Maloja)

Open **Pipeline** (`/pipeline`, shown as **Connections**) in the dashboard to configure additional self-hosted sources, outbound scrobble destinations, metadata transformers, and failure recovery:

- **Direct Polling & Webhooks:** Connect **Plex** (`X-Plex-Token` or `POST /api/webhook/plex`), **Jellyfin** (API key or `POST /api/webhook/jellyfin`), **Navidrome / Subsonic** (`getNowPlaying.view`), and **WebScrobbler** (`POST /api/webhook/webscrobbler` — supports SoundCloud, YouTube, Bandcamp, Tidal Web, Deezer, Mixcloud, and 300+ web players).
- **Multi-Client Fan-Out:** Enable any combination of **Spotify (Free & Blends)**, **Last.fm**, **ListenBrainz / Koito**, and **Maloja** (`/apis/mlj_1/newscrobble`). Same-source loop protection ensures plays never bounce back to their originating service.
- **Metadata Transformers:** Toggle built-in cleaners (strip YouTube/video tags, Remaster/Deluxe tags, or featuring credits) or add custom regex rules targeting `track`, `artist`, `album`, or `all`, and preview changes live in the **Transformer Playground**.
- **Real Scrobble Rules:** Plex, Jellyfin, Navidrome/Subsonic, and Last.fm/ListenBrainz now-playing sessions are tracked per player. A track is scrobbled only after you have listened to half of it or 4 minutes (whichever comes first), tracks under 30 seconds are never scrobbled, skipped and paused time does not count, and every scrobble carries the time the track actually started. Tune with `SCROBBLE_PERCENT` and `SCROBBLE_MAX_SECONDS`.
- **Now Playing:** When a track starts, Nowheard sends a live Now Playing update to Last.fm and ListenBrainz and mirrors the track to Spotify immediately. Disable with `NOW_PLAYING_ENABLED=0`.
- **Duplicate Protection:** The same listen reported by two sources (for example a Plex webhook and Plex polling) is scrobbled once. Each client also keeps its own timestamp-based duplicate log, so repeat listens of the same song are still counted.
- **Scrobble History:** Every accepted play is stored locally with per-client delivery status (`scrobbled`, `duplicate`, `queued`, `failed`) and shown under **Scrobbles** and **Connections → Recent Deliveries** (`GET /api/scrobbles`).
- **Dead Letter Queue (DLQ):** Retryable failures (network drops, rate limits, `5xx`, expired tokens) are preserved in SQLite and automatically retried with exponential backoff (`60s` up to `1h`, 10 attempts), with 1-click **Retry**, **Retry All**, and **Dismiss** controls. Permanent rejections (such as Last.fm refusing a timestamp older than 14 days) are logged instead of retried forever.

### ListenBrainz-Compatible Endpoint (works with almost any player)

Nowheard accepts scrobbles from any app that supports a custom ListenBrainz server — Navidrome, Pano Scrobbler (Android), Finale, Marvis, Rockbox, Strawberry, foobar2000, mpd scrobblers, and more. Point the app at your Nowheard URL and use your webhook token:

| Setting | Value |
| :--- | :--- |
| ListenBrainz API URL | `https://your-nowheard-url` (apps add `/1/submit-listens`; `/apis/listenbrainz/1/` also works) |
| User token | your `WEBHOOK_TOKEN` (shown under **Pipeline**) |

`playing_now` listens update Now Playing and Spotify; `single` and `import` listens are scrobbled to every enabled client with their original timestamps.

### 5. Security & Multi-User Accounts

Open **Account** (`/account`) after signing in as admin:

- **Credential Management:** Update your admin username and password at any time (changing a password immediately invalidates all other active sessions via `session_version`).
- **Invite people:** Admins click **Invite Someone** and send the link. It works once and lasts 7 days, and the person chooses their own username and password. Password reset links work the same way and last 24 hours.
- **Everyone is separate:** Each person connects their own services and has their own webhook address and token, history, stats, and backups. Admins can't open anyone else's music in the app. Whoever runs the server can still reach the files on it, and an admin who opens a reset link themselves could sign in as that person.
- **Share a Plex or Jellyfin server:** Connect it on the main account, fill in that account's own username, then enter each person's account name under **Account → Shared Media Server**. Your Last.fm API key is shared automatically, so others only need to sign in.
- **Spotify for several people:** Each person adds their own Spotify login. Every player runs its own Chrome, about 1 GB of memory each, so the server runs 1 to 3 at a time depending on its memory, and you can change that on the Account page. When more people are listening, they take turns and catch up with shorter plays.
- **Removing someone** deletes their account, history, and saved logins. You can keep a copy in `data/removed`.
- **Upgrading:** Your existing history stays with the first admin account. Other existing accounts start with an empty history of their own. A safety copy is saved in `data/backups` first.
- **Encryption & Hardening:** Passwords are stored with salted **scrypt**, all third-party credentials are encrypted at rest with **AES-256-GCM**, logins are protected by a sliding-window IP rate limiter (5 attempts / 15 min), and all mutating routes enforce CSRF validation and strict HTTP security headers.

### 6. Webhook Push (iOS Shortcuts / Scripts)

Use the generated bearer token under **Settings → Playback Timing & Alerts** or copy your pre-authenticated webhook URLs from **Pipeline**:

```sh
curl -X POST https://your-nowheard-url/api/scrobble \
  -H "Authorization: Bearer YOUR_WEBHOOK_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"track": "Nights", "artist": "Frank Ocean", "source": "shortcut"}'
```

Optional fields: `album`, `duration` (seconds), `timestamp` (Unix start time, for back-filling plays), and `"now_playing": true` to send a Now Playing update instead of a scrobble. Only plays from the last 30 minutes are mirrored to Spotify.

### 7. Expiry Alerts (Optional)

Enter an [ntfy.sh](https://ntfy.sh) topic URL, a Discord webhook URL, or any JSON endpoint in **Expiry Alert Webhook** to receive rate-limited notifications (at most once every 12 hours per service) if a session expires.

---

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DASHBOARD_USERNAME` | `admin` | Optional fixed admin username (used with `DASHBOARD_PASSWORD`) |
| `DASHBOARD_PASSWORD` | *(empty)* | Optional fixed admin password. Leave empty to create your account in the browser on first launch |
| `FLASK_SECRET_KEY` | *(auto-generated)* | Session signing secret, stored in `data/.flask_secret` when not set |
| `NOWHEARD_DISCORD_CLIENT_ID` | *(empty)* | Default Discord Application ID for the "Listening to" status |
| `NOWHEARD_ENCRYPTION_KEY` | *(auto-generated)* | Optional master passphrase/key for AES-256-GCM credential encryption (defaults to `data/.master.key` with `0600` permissions) |
| `SOURCE_MODE` | `apple_music` | `apple_music`, `lastfm`, `listenbrainz`, `both`, or `all` |
| `APPLE_MODE` | `portal` | `portal` (1-click), `musickit` (own `.p8`), or `web` |
| `APPLE_AUTH_SERVER` | `https://nowheard.pages.dev` | MusicKit auth portal URL for `portal` mode |
| `LISTENBRAINZ_URL` | `https://api.listenbrainz.org/1` | Custom ListenBrainz-compatible base URL (e.g. Koito) |
| `SPOTIFY_MODE` | `free_web` | `free_web` (no Premium needed) or `premium_api` |
| `PLAYBACK_LENGTH` | `full` | `full` (Discord, Instagram, Tunesimo & Blends) or `fast` (minimum seconds only) |
| `MIN_STREAM_SECONDS` | `42` | Minimum stream duration before switching or in `fast` mode (30–180) |
| `POLL_INTERVAL_SECONDS` | `15` | Source polling interval in seconds (5–300) |
| `IDLE_SLEEP_MINUTES` | `20` | Minutes of inactivity before sleeping Chrome to save RAM (`0` disables) |
| `SCROBBLE_PERCENT` | `50` | Percentage of a track that must be heard before it is scrobbled (1–100) |
| `SCROBBLE_MAX_SECONDS` | `240` | Scrobble after this many seconds even if the percentage is not reached (30–3600) |
| `NOW_PLAYING_ENABLED` | `1` | Send live Now Playing updates to Last.fm and ListenBrainz (`0` disables) |
| `GUNICORN_THREADS` | `32` | Web server threads (each open dashboard tab holds one for live updates) |
| `MALLOC_ARENA_MAX` | `2` | glibc memory arenas; low values keep Python's RAM use small |
| `BIND_IP` | `0.0.0.0` | Host interface binding in `coolify-compose.yml` |
| `HOST_PORT` | `5000` | Published host port in `coolify-compose.yml` |
| `WEBHOOK_TOKEN` | *(auto-generated)* | Bearer/query token for `/api/scrobble` and `/api/webhook/*` |
| `NOTIFY_WEBHOOK_URL` | — | Optional ntfy / Discord / JSON alert endpoint |

Optional credential overrides: `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY`, `APPLE_USER_TOKEN`, `LASTFM_API_KEY`, `LASTFM_API_SECRET`, `LASTFM_SESSION_KEY`, `LASTFM_USERNAME`, `APPLE_TO_LASTFM`, `LISTENBRAINZ_USERNAME`, `LISTENBRAINZ_TOKEN`, `APPLE_TO_LISTENBRAINZ`, `SPOTIFY_SP_DC`, `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `PLEX_URL`, `PLEX_TOKEN`, `PLEX_USER`, `PLEX_ENABLED`, `JELLYFIN_URL`, `JELLYFIN_API_KEY`, `JELLYFIN_USER`, `JELLYFIN_ENABLED`, `SUBSONIC_URL`, `SUBSONIC_USER`, `SUBSONIC_PASSWORD`, `SUBSONIC_ENABLED`, `MALOJA_URL`, `MALOJA_API_KEY`, `MALOJA_ENABLED`.

---

## Self-Hosting the Auth Portal (Cloudflare Pages)

The [`web/`](web/) directory is a zero-dependency Cloudflare Pages site and Pages Function ([`web/functions/api/token.js`](web/functions/api/token.js)) that signs MusicKit JWTs using Web Crypto.

1. In Cloudflare Dashboard → **Workers & Pages → Create → Pages** *(select "Looking to deploy Pages? Get started" if it defaults to Workers)* → connect this repository.
2. Set **Framework preset** to `None`, **Build command** empty, **Build output directory** to `.`, and **Root directory (advanced)** to `web`.
3. Deploy once, then add four **Secret** variables under **Settings → Variables and Secrets**: `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY`, and *(optional)* `LASTFM_API_KEY`.
4. Retry the latest deployment and confirm `https://<your-project>.pages.dev/api/token` returns `{"ok":true,"token":"eyJ..."}`.

---

## Native macOS App & Development

The standalone Swift macOS 14+ app remains available in [`Sources/AirScrobble/`](Sources/AirScrobble/):

```sh
./build-mac.sh
open AirScrobble.app
```

Run the test suites locally:

```sh
pip install -r requirements.txt
python3 -m unittest test_dashboard test_scrobbler -v
npm install && npm run build:css
python3 tools/build_demo.py
swift test
```

---

## Support the Project

If you like Nowheard, please consider donating on [Ko-fi](https://ko-fi.com/kashcotton) — it helps keep the hosted auth portal running and supports me while I build my other apps.

---

## License

Nowheard is free software under [GPLv3](LICENSE). You can use it, host it yourself, change it, and share it under the same license.

The license covers the code, not the Nowheard name or logo. If you offer your own version or hosted service to others, give it a different name and logo. You can still say it's based on Nowheard.

Want to help? Read the [contributing guide](CONTRIBUTING.md).

---

## Legal & Disclaimers

- **Independent Open-Source Project:** Nowheard is an independent, community-maintained open-source software project developed by individual contributors, not a commercial entity or incorporated company.
- **No Affiliation & Trademarks:** Nowheard is **not affiliated with, endorsed by, sponsored by, or officially connected with** Apple Inc. (Apple Music, MusicKit), Spotify AB (Spotify, Spotify Blend), Last.fm Ltd., MetaBrainz Foundation (ListenBrainz), Discord Inc., Meta Platforms, Inc. (Instagram), Tunesimo, Google LLC (YouTube Music, Chrome, Widevine), Tidal, Qobuz, SoundCloud, Plex Inc. (Plex, Plexamp), Jellyfin, Navidrome, Subsonic, Maloja, Koito, WebScrobbler, Deezer, Bandcamp, Amazon Music, Cloudflare, Inc., or uBlock Origin. All product names, trademarks, service marks, and logos are the property of their respective owners and are referenced strictly for identification and interoperability purposes.
- **Third-Party Terms & User Responsibility:** Nowheard interacts with third-party platforms, media servers, and web interfaces using credentials that you supply. You are solely responsible for how you deploy and operate this software, for safeguarding your own credentials and encryption keys (`NOWHEARD_ENCRYPTION_KEY`, `sp_dc`, `Music-User-Token`, `.p8` keys, media server tokens, and API keys), and for ensuring your usage complies with the applicable Terms of Service and Acceptable Use Policies of each connected service.
- **Privacy & Local Storage:** Nowheard is self-hosted by design. All listening history, queues, metadata rules, user accounts, and encrypted credentials remain exclusively on your own hardware. The optional public auth portal at `nowheard.pages.dev` only serves signed MusicKit Developer JWTs and passes your Music User Token back to your browser via a client-side URL fragment (`#apple_user_token=...`); it does not log, store, or transmit your listening history, Spotify cookies, or media server tokens.
- **No Warranty:** This software is provided **"AS IS"**, without warranty of any kind, express or implied, as detailed in the [LICENSE](LICENSE).
