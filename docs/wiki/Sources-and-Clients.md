# Sources & Clients

Nowheard acts as a multi-source to multi-client scrobble hub. Every play captured from any source passes through your Metadata Transformers and optional ignore filters, then fans out simultaneously to every enabled destination with automatic loop prevention.

## Inbound Sources

### Apple Music (Headless Cloud History)
Polls `GET /v1/me/recent/played/tracks` across iPhone, iPad, HomePod, Apple TV, Mac, Android, and Web — no Mac needed.
- **Nowheard Auth Portal (Recommended):** Leave Auth Portal URL at `https://nowheard.pages.dev`, click **Connect Apple Music**, sign in with Apple, and save. Your Music User Token returns via client-side URL fragment (`#apple_user_token=...`) and is never stored on the portal.
- **Own MusicKit Key:** Enter your Apple Developer **Team ID**, **Key ID**, and `.p8` private key in Settings.
- **Web Token Fallback:** Copy `media-user-token` from cookies on `music.apple.com`.

### Plex Media Server
Configure under **Pipeline → Media Servers & Clients**:
- **Direct Polling:** Enter your Plex URL (e.g. `http://100.64.0.1:32400`), `X-Plex-Token`, optional username filter, and enable polling.
- **Webhook:** Copy the pre-authenticated Plex Webhook URL (`/api/webhook/plex?token=...`) into **Plex Settings → Webhooks**.

### Jellyfin
Configure under **Pipeline → Media Servers & Clients**:
- **Direct Polling:** Enter your Jellyfin URL, API Key, optional username filter, and enable polling.
- **Webhook:** In the Jellyfin Webhook plugin, add a **Generic Destination** with `/api/webhook/jellyfin?token=...`. Tick **Playback Start**, **Playback Progress**, **Playback Stop**, **Songs**, and **Send All Properties**, and choose yourself under **User Filter**.

### Navidrome / Subsonic
Works with Navidrome, Airsonic, Gonic, Ampache, and any Subsonic API 1.16.1 server using salted MD5 authentication (`getNowPlaying.view`). Enter URL, username, and password in **Pipeline**.

Navidrome can also send plays by itself. Set `ND_LISTENBRAINZ_BASEURL` to your Nowheard address followed by `/1/`, restart Navidrome, then turn on **Scrobble to ListenBrainz** under **Personal** and paste your Nowheard token.

### Spotify
1. Open [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) with a Spotify Premium account and create an app.
2. Under **Redirect URIs**, add the address shown in Nowheard's **Setup Guide**. Tick **Web API** and save.
3. Under **User Management**, add the email of each Spotify account that will use it. Free accounts are fine, up to five in total.
4. Copy the **Client ID** into Nowheard's **Setup Guide → Spotify** and press **Sign In**.

Everyone on the server can use the same Client ID once an admin has saved it, and each person signs in with their own Spotify account. Nothing played before connecting is scrobbled. Podcasts, private sessions, and local files may not appear, because Spotify doesn't always share them.

If your server has no https address, Spotify sends you to `nowheard.pages.dev/spotify` first. That page shows your server's address and takes you back when you press **Continue**. It doesn't save anything.

If Spotify is already connected to your Last.fm or ListenBrainz account, turn that off there, or don't send to the same account from Nowheard, so plays aren't counted twice.

### Apps Made for Last.fm
Use these in any app that lets you enter its own Last.fm, GNU FM, or Libre.fm address. If the app offers ListenBrainz with a custom address, use that instead; both work.

| Setting | Value |
| :--- | :--- |
| Address | `https://your-nowheard-url/2.0/` |
| Username | Your Nowheard username |
| Password | Your token from **Setup Guide → Other Apps** (your Nowheard password also works in newer apps) |
| API key and secret | Anything, if the app asks |

Some phone apps only accept `https` addresses. Apps that ask for a sign-in page can use `https://your-nowheard-url/api/auth/`, and older ones can use `https://your-nowheard-url/?hs=true`.

### WebScrobbler (300+ Web Players)
Copy `/api/webhook/webscrobbler?token=...` from **Pipeline** into the WebScrobbler browser extension's Webhook settings to capture plays from YouTube, SoundCloud, Bandcamp, Tidal Web, Deezer, Mixcloud, and more.

### ListenBrainz & Koito (Recommended — 100% Free)
Enter your ListenBrainz username in **Settings** (no API key required). For self-hosted ListenBrainz-compatible servers such as **Koito**, set **API Base URL** (e.g. `https://koito.yourdomain.com/apis/listenbrainz/1`).

### Last.fm
> **Note:** Last.fm enforces an active **Last.fm Pro** subscription on the API key owner's account (`error 33`) to read `user.getRecentTracks`. If you do not have Last.fm Pro, use ListenBrainz, Plex, Jellyfin, Navidrome, or WebScrobbler instead.

### iOS Shortcuts & Custom Webhooks
Send a `POST` request with your bearer token (or `?token=...`):

```sh
curl -X POST https://your-nowheard-url/api/scrobble \
  -H "Authorization: Bearer YOUR_WEBHOOK_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"track": "Chasing Cars", "artist": "Snow Patrol", "source": "shortcut"}'
```

## Outbound Clients

| Client | Details |
| :--- | :--- |
| **Spotify (Free & Blends)** | Headless Google Chrome (`amd64` & `arm64`) with Widevine DRM and uBlock Origin Lite routed to a silent PulseAudio null-sink. Paste your `sp_dc` cookie from `open.spotify.com` in Settings. Rotated cookies persist automatically. |
| **Last.fm (API 2.0)** | Official `track.scrobble` with 1-click OAuth and three layers of anti-duplicate and anti-loop protection. |
| **ListenBrainz / Koito** | Submits plays via `submit-listens` to ListenBrainz or your custom `LISTENBRAINZ_URL`. |
| **Maloja** | Native `/apis/mlj_1/newscrobble` integration using your Maloja server URL and API key. |

## Connect Spotify (sp_dc cookie)

Spotify mirroring signs in to the Spotify web player with your `sp_dc` cookie. A free account works. You need a computer, not a phone.

**Chrome, Edge, Brave or Arc**

1. Open [open.spotify.com](https://open.spotify.com) and sign in.
2. Press `F12` (`⌥⌘I` on a Mac) to open Developer Tools.
3. Click the **Application** tab (click **»** if you can't see it).
4. In the sidebar, open **Cookies** and click `https://open.spotify.com`.
5. Find `sp_dc`, double-click its **Value**, and copy it.

**Firefox:** press `F12`, open **Storage → Cookies → https://open.spotify.com**, and copy `sp_dc`.

**Safari:** turn on **Settings → Advanced → Show features for web developers**, press `⌥⌘I`, open **Storage → Cookies**, and copy `sp_dc`.

Paste it into **Setup Guide → Where should scrobbles go → Spotify Mirror**, or into **Settings**. Treat it like a password. Nowheard encrypts it with AES-256-GCM and keeps it only in its database on your server. It's only ever sent to Spotify. Signing out of Spotify everywhere ends the session, and Nowheard will then ask you for a new cookie.
