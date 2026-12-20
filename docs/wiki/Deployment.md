# Deployment

Nowheard runs natively on both `linux/amd64` and `linux/arm64` (including Raspberry Pi 5, Linux VPS, and NAS) with official Google Chrome, Widevine DRM, and uBlock Origin Lite bundled inside the container image.

## Quick install

```sh
curl -fsSL https://nowheard.pages.dev/install.sh | sh
```

Works on Linux, Raspberry Pi (64-bit), and Mac. You need [Docker](https://docs.docker.com/get-started/get-docker/) and about 5 GB of free space. When it finishes, open the link it shows and create your account. The link includes a one-time setup code, so nobody else can claim your server first.

| To | Run |
| :--- | :--- |
| **Update** | The same command again |
| **Choose a port** | `curl -fsSL https://nowheard.pages.dev/install.sh \| sh -s -- --port 8080` |
| **Uninstall, keep history** | `curl -fsSL https://nowheard.pages.dev/install.sh \| sh -s -- --uninstall` |
| **Uninstall, delete everything** | `curl -fsSL https://nowheard.pages.dev/install.sh \| sh -s -- --uninstall --delete-data` |

- If port 5000 is taken, it uses the next free one.
- Before an update, your data is copied to `backups/` in the `nowheard_data` volume. If the new version doesn't start, the old one comes back with your data as it was. The last three copies are kept.
- If you already run Nowheard through Docker Compose, Portainer, or Coolify, the command stops without changing anything. Keep updating it there. To switch, download a backup in **Settings**, remove the old install, run the command, and restore the backup.
- On a Mac, plays are only captured while the Mac is awake and Docker is running.

You can [read the script](https://github.com/kashcotton/Nowheard/blob/main/web/install.sh) before running it.

## Setup code

A new install asks for a setup code before anyone can create the first account. The quick installer puts it in the link. Otherwise, run `docker logs nowheard` or look at `data/.setup-code`. It stops working once your account exists. You won't be asked for one if you set `DASHBOARD_PASSWORD`, which Coolify does for you.

Running it for people you don't know? See [Hosting for Others](Hosting-for-Others.md).

## Docker Compose

```sh
git clone https://github.com/kashcotton/Nowheard.git
cd Nowheard
cp .env.example .env
```

Nothing in `.env` has to change. Set `DASHBOARD_USERNAME` and `DASHBOARD_PASSWORD` only if you prefer a fixed admin login. Then start:

```sh
docker compose up -d --build
```

Open `http://<your-server-ip>:5000` and enter the [setup code](#setup-code) to create your account, or sign in if you set a password.

## Coolify

Nowheard includes [`coolify-compose.yml`](../../coolify-compose.yml) pre-configured for Coolify:

1. In Coolify, click **+ New Resource** → **Public Git Repository** (or **Git Repository with GitHub App**).
2. Enter `https://github.com/kashcotton/Nowheard`.
3. Set **Build Pack** to **Docker Compose** and **Docker Compose Location** to `/coolify-compose.yml`.
4. Coolify auto-generates `DASHBOARD_PASSWORD` and `FLASK_SECRET_KEY`, attaches persistent volumes (`/app/data`, `/app/browser_data`), allocates `shm_size: 1gb` for Chrome, and routes HTTPS to port `5000`.
5. Assign your domain under **Domains** and click **Deploy**.

### Raspberry Pi 5 Behind a VPS Reverse Proxy (Tailscale / Headscale)

To keep your home IP hidden while running Nowheard on a Raspberry Pi 5:

1. Deploy Nowheard on your Pi 5 in Coolify with **Domains** left blank.
2. Under **Environment Variables**, set `BIND_IP=<PI_MESH_IP>` (e.g. `100.64.0.1`) and `HOST_PORT=5000`.
3. Verify from your VPS: `curl -I http://<PI_MESH_IP>:5000/health` returns `200 OK`.
4. In Cloudflare DNS, point your subdomain (e.g. `air.yourdomain.com`) to your VPS IP with proxy (orange cloud) enabled and SSL mode set to **Full (strict)**.
5. In Coolify on your VPS (**Servers → VPS → Proxy → Dynamic Configurations → + Add**), route `Host(\`air.yourdomain.com\`)` to `http://<PI_MESH_IP>:5000`.

## Portainer

Deploy [`portainer-stack.yml`](../../portainer-stack.yml) as a Portainer Stack using the multi-arch image `ghcr.io/kashcotton/nowheard:latest`. Always replace the default password and secret key before deploying.

## Self-Hosting the Auth Portal (Cloudflare Pages)

The `web/` folder is a static Cloudflare Pages site with a Pages Function (`web/functions/api/token.js`) that signs MusicKit ES256 JWTs using Web Crypto:

1. Connect your fork in Cloudflare Dashboard → **Workers & Pages → Pages**.
2. Set **Framework preset** to `None`, **Build command** empty, **Build output directory** to `.`, and **Root directory** to `web`.
3. Add **Secret** variables under **Settings → Variables and Secrets**: `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY`.
4. Redeploy and confirm `/api/token` returns `{"ok":true,"token":"eyJ..."}`.
