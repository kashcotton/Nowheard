# Hosting for Others

Hosted mode is for running Nowheard for people you don't know. If it's only you, or family and friends you trust, you don't need it: invite them from **Account** instead.

> **Not ready for a public launch yet.** Accounts, limits, and network protection are in place. Off-server backups and load testing are still to come.

## What changes

- People sign up with an email address and confirm it before an account is created. They can reset their own password, download all their data, and delete their account.
- Nowheard never connects to private network addresses, so nobody can use your server to look around your network. Nowheard can only connect to Plex, Jellyfin, Navidrome, and Maloja at an address that works from anywhere. A Plex, Jellyfin, or Navidrome server that only works at home can send its plays out instead. The Setup Guide shows how, under **My server only works at home**. Plex needs Plex Pass for this.
- Sign-ins, sign-ups, emails, requests, uploads, and storage all have limits.
- Playing songs into Spotify, Blends, the YouTube Music sign-in, and restoring a backup are turned off. Only self-hosted servers have those.
- YouTube Music works through the [browser extension](Browser-Extension.md), so nobody's Google sign-in is stored on your server.
- Your own Spotify Client ID is never shared. People who want Spotify scrobbling add their own.

## Settings

| Setting | What it does |
| :--- | :--- |
| `NOWHEARD_HOSTED` | Set to `1` to turn hosted mode on |
| `NOWHEARD_PUBLIC_URL` | The full address people use, such as `https://nowheard.example.com`. Nowheard only answers on this address. |
| `NOWHEARD_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD` | Your email provider's SMTP details. Nobody can sign up until email works. Port 587 uses STARTTLS and 465 uses TLS. |
| `NOWHEARD_SMTP_FROM` | The sender, such as `Nowheard <hello@mail.example.com>` |
| `NOWHEARD_OWN_ADDRESSES` | Your server's public IP addresses, separated by commas. Needed if your domain points at Cloudflare or another proxy, so Nowheard can't be pointed back at your own server. |
| `NOWHEARD_PROXIES` | How many proxies are in front of Nowheard. `1` for Coolify, `2` for Cloudflare in front of Coolify. If this is too high, people can get around the limits. |
| `NOWHEARD_MAX_PEOPLE` | Most accounts allowed. Default 100. |
| `NOWHEARD_MAX_PERSON_MB` | Storage for each person. Default 250. |
| `NOWHEARD_MAX_UPLOAD_MB` | Largest import file. Default 100. |
| `NOWHEARD_TERMS_URL`, `NOWHEARD_PRIVACY_URL` | Shown on the sign-up page when both are set |
| `NOWHEARD_ENCRYPTION_KEY` | A long random text that protects saved logins. Set it before the first start and keep a copy somewhere safe. Without it, saved logins in a copy of your data can't be opened. |

In Coolify, use `/hosted-compose.yml` as the **Docker Compose Location**. It doesn't open a port to the internet, so everyone goes through the proxy, and it caps memory at 3 GB (`NOWHEARD_MEMORY`).

Use a new, empty server for this. Don't turn it on for the Nowheard you already use.

## Letting people in

On the **Admin** page, under **People**, choose who can create an account: nobody, people with an invite, or anyone. It starts with invites only.

## Running the server

The **Admin** page is in the sidebar for admins.

- **Health:** memory, processor, disk space, email, and whether music checks are running on time.
- **People:** who has an account, when they joined, signed in, and last scrobbled, and how much storage they use. You can suspend, unsuspend, or delete an account, and send a password reset.
- **Problems:** errors from the last 7 days, grouped.
- **Alerts:** a message to ntfy or Discord when something needs attention.

Suspending signs a person out, stops their scrobbling, and blocks their app keys. Their history is kept.

The page never shows what anyone listens to. Errors are recorded without song names or addresses. Whoever runs the server can still read its files, so say so in your privacy policy.
