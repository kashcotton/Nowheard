# Moving Your History

Open **Scrobbles → Import or Export**. Importing needs an admin account. Any signed-in user can export.

## Bring it in

| From | What to use |
| :--- | :--- |
| **Last.fm** | A CSV or JSON export file, or your username and a Last.fm Pro API key |
| **Spotify** | The zip from Spotify's privacy page, exactly as it arrives. Ask for **Extended streaming history**. |
| **ListenBrainz** | Your export zip, or just your username |
| **Nowheard** | A CSV or JSON export from another server |
| **Anything else** | Any CSV with a song, artist, and date. Nowheard asks which column is which. |

File imports show a preview first: how many plays, the date range, what you already have, and anything left out. Nothing is added until you press **Import**. Account imports show the number of plays and ask before they start.

- Plays you already have are skipped.
- Spotify plays under 30 seconds and podcasts are left out.
- Imported plays are never sent to Last.fm, Spotify, or any other service.
- If the server restarts, the import carries on. You can also stop and resume it yourself.
- **Undo** removes exactly what one import added.
- Some files don't say which time zone their dates use. The preview lets you choose.

Last.fm only lets API keys from Last.fm Pro accounts read listening history, so importing by username needs a Pro key. A Last.fm export file needs neither Pro nor a key.

Files can be up to 1 GB. Your reverse proxy may have a lower limit, so upload over your local network if a large file fails.

## Export your Last.fm history without an API key

Last.fm has no export button, but this gets you every scrobble for free.

1. Open your [Last.fm privacy settings](https://www.last.fm/settings/privacy) and turn off **Hide recent listening information**. You can turn it back on afterwards.
2. Go to [mainstream.ghan.nl/export.html](https://mainstream.ghan.nl/export.html) and enter your Last.fm username. It never needs your password.
3. Choose **Scrobbles**, then **CSV**, leave the timestamp empty, and press **Go**.
4. Keep the page open until a file called `scrobbles-yourname-….csv` downloads. In our test, 83,172 scrobbles took about 15 seconds.
5. In Nowheard, open **Scrobbles → Import or Export** and drop the file in.
6. Check the preview. The number of plays should match the scrobble count on your Last.fm profile, or be very close. Press **Import**.

### If that page is down

- **[lastfmstats.com](https://lastfmstats.com/):** enter your username and wait until it says **Loading finished** (about 3 minutes for 83,000 scrobbles), then choose **CSV** or **JSON**. Saving early gives you only part of your history.
- **Ask Last.fm:** email [dp3@last.fm](mailto:dp3@last.fm) with "Data Request" in the subject and ask for a copy of your personal data, including all your scrobbles. Their privacy policy says they reply within a month, or up to three for complex requests. They don't say what kind of file you get.

These pages are run by other people, not by Nowheard or Last.fm, and could stop working. Older tools such as lastfm-to-csv now fail with "Pro Required" or "Couldn't find user". Last checked in December 2026.

## Take it with you

Download every scrobble as a spreadsheet (CSV), a Nowheard file (JSON), or ListenBrainz format (JSON Lines). Passwords and connected accounts are never included.

Scripts can use `/api/export?format=csv`, `json`, or `listenbrainz` while signed in.

## Updating from an older version

The first start after updating corrects how songs are identified, so songs in Japanese, Korean, Arabic, Cyrillic, and other alphabets are no longer mistaken for each other, and re-recordings stay separate from the originals. Nowheard saves a copy of your database in `data/backups/` before it changes anything. You can delete that copy once everything looks right.

`/api/export` now returns your scrobbles. It used to return only songs queued for Spotify, up to 5,000.
