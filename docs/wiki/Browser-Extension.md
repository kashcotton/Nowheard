# Browser Extension (test version)

Scrobbles YouTube Music from your phone, TV, speakers, and computer, plus the web players you choose. It reads your YouTube Music history in your own browser and sends only the songs to your Nowheard. Your sign-ins are never read or sent.

## Install

It isn't in the browser stores yet, so you add it by hand. Download Nowheard from GitHub with **Code → Download ZIP** and unzip it. Keep the `extension` folder somewhere it won't be moved.

**Chrome and Edge** (version 121 or newer)

1. Open `chrome://extensions`, or `edge://extensions` in Edge.
2. Turn on **Developer mode**.
3. Click **Load unpacked** and choose the `extension` folder.

**Firefox** (version 128 or newer)

1. In the Nowheard folder, run `python3 tools/build_extension.py`.
2. Open `about:debugging#/runtime/this-firefox`.
3. Click **Load Temporary Add-on** and choose `manifest.json` in `dist/nowheard-firefox`. Firefox removes it when you close the browser.

## Connect

1. Sign in at [music.youtube.com](https://music.youtube.com) in the same browser. If you have more than one account or channel, switch to the one you listen with.
2. Open your Nowheard and sign in.
3. Click the Nowheard icon in the toolbar and choose **Connect**. If it doesn't find your Nowheard, use **Copy Code** in the Setup Guide and paste it.

Songs you played before connecting aren't added.

## Web players

Click the Nowheard icon and turn on the sites you use: Spotify, SoundCloud, Apple Music, TIDAL, Deezer, Bandcamp, or YouTube. Your browser asks for access to each one the first time.

- Only what plays in this browser counts. What you play in the Spotify app on your phone doesn't.
- A song counts after half of it or 4 minutes, or the limits you chose in **Settings**. Pausing doesn't add time, and previews under 35 seconds don't count.
- YouTube only counts videos in its Music category.
- Bandcamp pages on an artist's own domain aren't covered.
- If your Nowheard can't be reached, plays are kept and sent later.

## Good to know

- The browser has to be running, but YouTube Music doesn't have to be open. When you open the browser again, it catches up on what you missed. Play times are then estimated, because YouTube Music only gives the day.
- It checks about every 30 seconds while you listen, and less often when you don't.
- Watch history has to be on in your Google account. Podcasts are skipped.
- If you sign in to a different YouTube Music account, it stops and asks first.
- The key it gets can only send plays and disconnect itself. Disconnecting, in the extension or in Nowheard, ends it.
- If you connected YouTube Music by pasting your sign-in, connecting the extension replaces that.

## What it can access

| Permission | Why |
| :--- | :--- |
| `music.youtube.com` | To read your history |
| Each web player you turn on | To read the song that's playing |
| Your Nowheard's address | To send your songs. Asked for when you connect. |
| The current tab, when you click the icon | To find your Nowheard and connect without a code |
| Storage and alarms | To remember the connection and check in the background |
