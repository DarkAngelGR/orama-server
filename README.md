<p align="center">
  <img src="https://raw.githubusercontent.com/DarkAngelGR/orama/main/assets/brand/lockup-horizontal-light-1920x640.png" alt="Orama" width="420">
</p>

<h3 align="center">Orama Server. Watchlists, requests, and TV updates in one place.</h3>

<p align="center">
  Watchlist to Sonarr and Radarr · Requests from the TV · Orama updates on the Samsung
</p>

<p align="center">
  <a href="https://github.com/DarkAngelGR/orama-server/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/DarkAngelGR/orama-server?label=release&labelColor=2A2C31&color=1C1D21&style=for-the-badge"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-1C1D21?labelColor=2A2C31&style=for-the-badge">
  <img alt="Samsung TV" src="https://img.shields.io/badge/Samsung-TV%20updates-1C1D21?labelColor=2A2C31&style=for-the-badge">
  <a href="LICENSE"><img alt="License MIT" src="https://img.shields.io/badge/license-MIT-1C1D21?labelColor=2A2C31&style=for-the-badge"></a>
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> &nbsp;·&nbsp;
  <a href="#what-it-does">What it does</a> &nbsp;·&nbsp;
  <a href="#settings">Settings</a> &nbsp;·&nbsp;
  <a href="#moving-from-watchlist-sync-and-the-installer">Migration</a> &nbsp;·&nbsp;
  <a href="recommendations/README.md">AI discovery</a>
</p>

<br>

<p align="center">
  <img src="assets/screenshot.png" alt="Orama Server: sync status, recent titles, and the TV app update" width="900">
</p>

<br>

**Orama Server** is the companion that runs next to [Orama](https://github.com/DarkAngelGR/orama).
It was two things: **Watchlist Sync**, and the **Orama installer**. One container does both, and an
existing Watchlist Sync data folder keeps working.

Sign in with Plex once. Shows from the household's watchlists go to Sonarr, movies go to Radarr,
and Bazarr is told about them. The same page installs a new Orama release on a Samsung TV.

<table>
  <tr>
    <td width="33%" valign="top">
      <h4>Watchlists</h4>
      Yours and your friends'. Each add is tagged with who asked, so you can see it in Sonarr and Radarr.
    </td>
    <td width="33%" valign="top">
      <h4>From the TV</h4>
      Search, request, subtitles, collections, and delete. Orama talks to this server on port 8789.
    </td>
    <td width="33%" valign="top">
      <h4>Updates</h4>
      Check GitHub, then sign and install the .wgt with your Apps2Samsung certificate.
    </td>
  </tr>
</table>

## New in 3.8

- saved titles, named lists and requests
- ready-to-watch checks with Greek subtitle retries
- followed people, shared filmography, franchise completion and a release calendar
- household sharing and Movie Night, and a phone companion at `/companion`
- optional [AI discovery](recommendations/README.md) for Orama

**Most of this needs Jellyfin.** Without `JELLYFIN_URL` the Watchlist, Household, Manage and Phone
pages, following and franchise completion are hidden. Plex watchlist sync, cleanup, TV updates and
shared filmography (needs a TMDB key) work as before.

**Experimental:** request approval and daily or weekly request limits. Both are off by default. Do
not rely on them yet:

- simultaneous retries of one request can get it through without counting against the limit
- a denied request can show up again as pending
- a request that timed out in Radarr can count against the limit although nothing was added
- approving while dry run is on reports the title as added
- another profile that reuses the same request ID can see its approval status

### Upgrading from 2.0.0

Back up the data folder first. **3.8.0 removes parts of 2.0.0:**

- **The converter** (DTS and Dolby Vision) is gone. Delete the `/api/hooks/arr` webhooks in Sonarr and Radarr.
- **The dashboard on port 8765** is gone, with container updates. Orama now has an optional
  check that shows which images have updates; keep your previous dashboard if you need one-click updates.
  `MEDIADASH_PASSWORD`, `ORAMA_PARTS`, the `config.yaml` mount and the Docker socket are no longer used; remove them.

Before pulling the new image:

1. **Set `UI_PASSWORD`.** It was optional; without it the server now refuses to start. This also
   applies to the `watchlist-sync` image name.
2. **Move the TV updater's files:** `apps2samsung/` (the certificate) and `state.json` (installed
   version and log) from `<data>/installer/` into `<data>`, your `DATA_DIR` folder. If you had set
   `INSTALLER_DATA_DIR`, move them from that folder instead. Keep `DATA_DIR` and its volume as they are.
3. **Old TVs:** port 8790 is now off. Set `INSTALLER_PORT=8790` if your TV app still uses it.
4. **TV password:** `INSTALLER_PASSWORD` is no longer read. On every TV, under
   **Settings › Download service**, enter your `UI_PASSWORD` or `TV_PASSWORD`.

Then run `docker compose pull && docker compose up -d`.

3.8.0 also trims old history: an add older than 180 days, for a title no longer on any watchlist, is
removed along with who asked for it. Keep your backup if you want that record.

### Try it beside your current install

This runs a separate copy with its own Docker volume at
[localhost:18789](http://127.0.0.1:18789), with the old installer port off. It needs Jellyfin.

1. Copy the two alpha settings from [.env.example](.env.example) into a local
   `.env` file. Set `ORAMA_ALPHA_PASSWORD` to a separate password and
   `JELLYFIN_URL` to the trusted base URL reachable **from the container**.
   Prefer HTTPS. A loopback address there would point back at the container.
2. Build from this directory and start it.

   ```sh
   docker compose -f compose.alpha.yaml up -d --build
   ```

3. Open the local link and use any username with that password.
   Start with fresh data. Leave Plex, TV installation, cleanup and live
   requests disabled during testing. Saved settings override environment
   defaults, including dry run.
4. To stop it and keep its data, run
   `docker compose -f compose.alpha.yaml down`. The named volume is reused
   next time. Keep that volume separate from production data and certificates.

### Jellyfin watchlists

Open **Watchlist** in the server dashboard and sign in to the configured
Jellyfin server. The first password prompt protects the Orama administration
page. Only give that password to trusted administrators. The second sign-in
selects a Jellyfin profile. Orama forwards these credentials to the configured
Jellyfin server and keeps the returned session in page memory. Reloading the
page requires a fresh sign-in.

- **Save** records a movie by TMDB ID or a show by TVDB ID. You can enter
  the ID and title directly. Search needs Radarr for movies or Sonarr for
  shows. Saving and removing titles only changes this profile's list.
- **Request** explicitly asks the corresponding service for the title.
  Leave dry run enabled to preview the request without adding it. A real
  Jellyfin request puts the title on **Cleanup → Keep** because Plex watch
  history cannot report Jellyfin viewing. Keep is set before sending the
  request and remains on a timeout or failed add. An administrator can remove it.
- **Export JSON** downloads this list. **Restore JSON** adds missing entries
  to the signed-in profile and keeps the existing ones. Neither action runs
  a request. Back up the entire data volume separately for settings, Plex
  history and signing certificates.
- Restricted Jellyfin profiles are excluded from this first version.
  The beta TV client can show saved titles alongside recent TV requests.
  Older clients keep their local history. Plex sync operates independently.

### Import a Plex watchlist once

1. Back up the destination list with **Export JSON**. Leave the regular Plex
   account disconnected on this instance. Import is blocked while a normal
   Plex sync token is configured, even with dry run enabled. A separate
   production sync instance will still follow its own rules.
2. Set `ORAMA_IMPORT_PLEX_TOKEN` in the local alpha environment to a token
   for the source Plex account. Keep the environment file private. Recreate
   the container with `docker compose -f compose.alpha.yaml up -d --no-build`.
3. Sign in under **Watchlist** as the unrestricted Jellyfin administrator
   who will receive the list. Import reads the Plex token owner's own list.
   Each batch checks up to 50 source entries. Continue until the last batch
   and check the counts for duplicates, missing IDs and lookup errors.
   Avoid editing the source during import. Running it again adds missing
   titles and keeps existing entries. No download requests are submitted.
4. Remove `ORAMA_IMPORT_PLEX_TOKEN` and recreate the container again with
   the same command. Verify that import is disabled.

### Check installed Greek subtitles

In **Watchlist**, use the Greek subtitle action on a movie or pick a season
and episode for a show. Orama reads installed track metadata from Jellyfin
and reports each version separately. Forced tracks may translate only a few
lines. An unknown result means the file or its language metadata could not
be verified. This check does not fetch subtitles or start a download.

### Connect a test TV

The default loopback binding keeps the dashboard on the Docker host. Prefer
an HTTPS proxy on a trusted network. For an isolated LAN test you can set
`ORAMA_ALPHA_BIND_IP` to the host's specific LAN address and recreate the
container. Plain HTTP exposes the administrator password and Jellyfin
session to anyone able to observe that traffic. Never expose the dashboard
to the public internet. Use a separate test account and a trusted device.

On the matching TV beta, enter the server address with its port under
**Settings › Download service** and use the server password. The test copy's
port is `18789`. The TV uses the current Jellyfin profile for saved titles.
Use **Save** for later and **Request** only to submit a download request.
The regular installer does not install these beta packages.

## Quick start

You need Docker, a Plex server you own, and Sonarr and/or Radarr. Host networking is on so the
server can reach those apps and the TV.

```yaml
services:
  orama-server:
    image: ghcr.io/darkangelgr/orama-server:latest
    container_name: orama-server
    network_mode: host
    environment:
      - TZ=Europe/London
      - UI_PASSWORD=change-me
      # - TV_PASSWORD=tv-change-me
    volumes:
      - ./data:/data
    restart: unless-stopped
```

```sh
docker compose up -d
```

Open **http://&lt;server-ip&gt;:8789**.

1. **Sign in with Plex** using the account that owns the server.
2. Under **Settings**, enter Sonarr (and Radarr, and Bazarr if you use it). Press **Test and load options**, then pick a profile and a folder.
3. **Save.** The first syncs are a dry run. When the list looks right, untick **Dry run** and save again.

To update: `docker compose pull && docker compose up -d`. Settings, the Plex sign-in and the history live in `./data`.

The snippet above is enough to start. Optional container update checks use a commented `orama-updater` block in the repository [`docker-compose.yml`](docker-compose.yml); copy that file if you want those checks.

### Optional container update checks

Off by default. The web app never mounts the Docker socket. A second service, `orama-updater`, uses the same image with `python updater.py`, `network_mode: none`, and no published port. The two talk over a Unix socket in a shared volume (`0660` on the socket, `0750` on its directory). Socket access is root-equivalent even for code that only reads, which is why the check runs in a separate container.

1. Uncomment `orama-updater` in the repository `docker-compose.yml`, the matching volume line on `orama-server`, and the `volumes:` block. Leave the web volume read-only (`orama-updater:/run/orama-updater:ro`). The quick-start snippet does not include this block.
2. `UI_PASSWORD` is already required on the web app. Set `TV_PASSWORD` for the TV; do not give a TV the UI password.
3. Mount the Docker socket into the updater. On rootless Docker only the source path changes:

   ```yaml
   volumes:
     - /run/user/1000/docker.sock:/var/run/docker.sock
     # or: ${XDG_RUNTIME_DIR}/docker.sock:/var/run/docker.sock
   ```

   On rootless Docker Engine older than 29.5, `network_mode: host` does not publish the web port on the host. Publish it instead, for example `"8789:8789"`, and drop host networking for that install.
4. `docker compose up -d`. Open **Updates**. If the checker is missing, the page says how to turn it on.

The checker lists compose-labelled containers and reports whether the registry digest for the tag matches the running image, whether the container is running the image currently tagged locally, is pinned, was built locally, or could not be checked. A differing registry digest means the tag points to a different image, which is not necessarily newer (a tag can be moved back) and may not differ for this platform. A local tag pointing at a different image ID means the container is not running the image currently tagged locally, which can happen after a local rebuild. It sends only GET requests to Docker. It never pulls, creates, stops, or deletes. The page shows the container name, image, and state. Update containers the way you normally do. Dashboard admin login only. A request with no Origin header is accepted. The scheme is ignored so a reverse proxy that terminates HTTPS still matches. Origin `null`, the TV login, and other websites are refused.

The same image is published as `ghcr.io/darkangelgr/watchlist-sync` with the same tags, so an old Watchlist Sync compose file keeps updating until you switch the image name.

## What it does

- **Movies go to Radarr, shows go to Sonarr**, by TMDB and TVDB id, and are searched right away.
- **Everyone's watchlist counts.** Friends set Plex **Privacy › Watchlist** to **Friends**. The People page shows who is readable and who is still private.
- **Anime** can use its own folder and profile. Leave those empty and anime is added like any other show.
- **Bazarr** is told to pick up new titles, and the TV can search and download subtitles through it.
- **Requests** from Orama on Jellyfin go straight to Sonarr or Radarr. On Plex, a watchlist add syncs right away.
- **Disk cleanup** can remove titles this server added after they are watched, or after nobody plays them. It stays off until you turn a rule on.
- **TV updates** watch the Orama releases and install the `.wgt` on a Samsung TV with Apps2Samsung.
- **Overview status cards** show whether Plex, Sonarr, Radarr, Bazarr and any extra services you add are up, plus CPU load, memory used, and disk free space.

Removing a title from a watchlist does not delete it. Excluding someone can. The dialog shows what would go and what stays. Only titles this server added are ever deleted.

## Settings

Values saved on the page win over the environment. `UI_PASSWORD` is required and locks the page
and the API (HTTP Basic, any username; the TV sends `flexplex:<password>`). The installer's
`PASSWORD` is accepted as the same thing. Optional `TV_PASSWORD` is a limited login for the TV
app: browse, status, request, search-again, watchlist and lists, household, AI, logs, and TV
updates. It cannot open the dashboard, read or change settings, approve requests, delete library
files, or configure the certificate or installer. `TV_PASSWORD` must differ from `UI_PASSWORD`.
Existing TVs keep working with `UI_PASSWORD` until you change the password on the TV.
When both `JELLYFIN_URL` and a Plex token are set, a `TV_PASSWORD` request without a Jellyfin
token is treated as a Plex TV. Those Plex TV requests are not limited per profile. Jellyfin TVs
must send the profile token so request limits and approval apply.

| Variable | Default | |
| --- | --- | --- |
| `UI_PASSWORD` | (required) | Password for the page and the full API. `PASSWORD` works too. The server will not start without it. |
| `TV_PASSWORD` | (none) | Optional limited TV login. Must differ from `UI_PASSWORD`. With both `JELLYFIN_URL` and a Plex token, a request without a Jellyfin token is accepted only as a Plex TV and is not limited per profile. |
| `PORT` | `8789` | Web UI and API |
| `TZ` | (container) | Time zone |
| `SYNC_INTERVAL_MINUTES` | `15` | How often to read watchlists |
| `DRY_RUN` | `true` | Show what would be added, and add nothing |
| `SONARR_URL` / `SONARR_API_KEY` | | Sonarr |
| `RADARR_URL` / `RADARR_API_KEY` | | Radarr, optional |
| `BAZARR_URL` / `BAZARR_API_KEY` | | Bazarr, optional |
| `TMDB_API_KEY` | | Trending shows on Orama's Discover row |
| `NTFY_URL` / `NTFY_TOKEN` | | ntfy topic, token optional |
| `DISCORD_WEBHOOK` | | Discord webhook |
| `TV_IP` | | Samsung TV address. Required to install. |
| `AUTO_INSTALL` | `false` | Install a new release when the TV answers |
| `CHECK_HOURS` | `6` | How often to look for a release |
| `ALLOW_REINSTALL` | `false` | Let Apps2Samsung remove and reinstall. This erases Orama's settings and sign-in on the TV. |
| `GITHUB_REPO` | `DarkAngelGR/orama` | Where releases come from |
| `GITHUB_TOKEN` | | Read-only token, only if that repo is private |
| `INSTALLER_PORT` | `0` | Old installer paths for TVs that still call port 8790. Off unless you set a port. |
| `ALLOWED_HOSTS` | | Extra host names, comma-separated |
| `A2S_BIN` | `apps2samsung-cli` | Installer binary, if it is not on `PATH` |
| `STATUS_DISKS` | data directory | Comma-separated paths whose free and total space the Overview cards show |
| `STATUS_SERVICES` | (none) | Extra Overview services, one `Name\|http://host:port` per line. Saved Settings win. |

The image includes Apps2Samsung CLI v3.3.1, checked against a pinned hash.

### Status cards

The Overview page checks the Plex server this account owns, plus Sonarr, Radarr and Bazarr when those URLs are set. Add Prowlarr, SABnzbd, qBittorrent or anything else under **Settings › Status cards**, one `Name|http://host:port` per line. A reply of any HTTP status counts as up. The cards do not use API keys and do not show response bodies. `TV_PASSWORD` cannot read this status.

CPU load and memory come from the machine the container can see. Disk space is the data directory unless you set `STATUS_DISKS`. Inside Docker that is the container's view of those paths. To show a host disk, mount it read-only and point `STATUS_DISKS` at the mount:

```yaml
    volumes:
      - ./data:/data
      - /volume1:/host/volume1:ro
    environment:
      - STATUS_DISKS=/data,/host/volume1
```

### Certificate

Installing needs the certificate Apps2Samsung already made for your TV. On the computer where
you use Apps2Samsung, copy the **Certificate** folder from its data directory
(Windows: `%APPDATA%\Apps2Samsung`, Linux and macOS: `~/.config/Apps2Samsung`) into
`data/apps2samsung/Certificate` on the server. Or zip that folder and upload it under **Updates**.
The zip is size-limited and is unpacked only inside that directory.

On the TV, Developer Mode's host PC IP stays **this server's** address.

### TV API

Library calls stay on port 8789 and still report `"product": "watchlist-sync"`.
Updater calls report `"product": "flexplex-installer"` and `"server": "orama-server"`.

| | |
| --- | --- |
| `GET /api/updates/status?installed=X.Y.Z` | Installed version, latest release, whether an update is waiting, busy, last result, log, certificate |
| `POST /api/updates/check` | Look for a release now. Returns the same object. |
| `POST /api/updates/install` | Body `{"version": "1.2.3"}` optional. `202` started, `409` already busy, `400` bad version. |

Set `INSTALLER_PORT=8790` to serve the old paths: `GET /health`, `GET /api/status`, `POST /api/check`, `POST /api/install`.

Cross-origin calls are allowed from the TV app and from other devices on your network, not from other websites.

## Moving from Watchlist Sync and the installer

Coming from Orama Server 2.0.0, follow [Upgrading from 2.0.0](#upgrading-from-200) instead.

1. Point the compose file at `ghcr.io/darkangelgr/orama-server:latest` and name the service `orama-server`. The old `watchlist-sync` image name receives the same updates if you have not switched yet.
2. Keep the existing `./data` volume. The database and settings files are unchanged.
3. Copy the installer's `data/apps2samsung` folder (the one that contains `Certificate`) into this data volume, so you have `data/apps2samsung/Certificate`.
4. Move `TV_IP`, `AUTO_INSTALL`, `CHECK_HOURS`, `ALLOW_REINSTALL`, `GITHUB_REPO` and `GITHUB_TOKEN` onto this service. `PASSWORD` still works; `UI_PASSWORD` is the name used here.
5. Start it, then remove the old installer container. Developer Mode on the TV already points at this machine. Leave it.

Old Orama builds that call port 8790 need `INSTALLER_PORT=8790`. New builds use port 8789 and `/api/updates/`.

## Security

Set `UI_PASSWORD` (or `PASSWORD`). The server will not start without it. Optional `TV_PASSWORD`
gives the TV a limited login. Keep the server on your home network or a VPN such as Tailscale. It refuses
requests that another website could make through your browser, and it only answers to an IP
address or a local name (`nas.local`, a bare machine name, a Tailscale `*.ts.net` name). Add any
other name to `ALLOWED_HOSTS`.

API keys are not sent to the browser. A blank secret field on the page keeps the saved value.

## Notifications

Optional. ntfy and Discord can hear about an add, a finished download, a failure, or a cleanup.
Each channel has a **Send test** button. Dry run writes the message to the log instead of sending it.

## Disk cleanup

Off until you turn a rule on under **Settings**. Once a day the page lists titles this server
added, with size and why, and a **Keep** button. It warns, waits the grace period, then deletes
the files. Nothing still on a watchlist, playing, added too recently, tagged with the keep tag,
or on the Keep list is deleted.

## Uptime

`GET /health` is a fast `{"ok": true}` with no password. Docker's healthcheck uses it.

`GET /health/full` is for an uptime monitor. It has no password, it is rate-limited, and the JSON
has no secrets. `200` means ok. `503` means degraded or down.

### Optional AI ranking for Orama

There are two separate options. The [AI discovery service](recommendations/README.md) powers
personalised Home rows and description search. The setting below only re-orders Orama's
library recommendations with a model you choose.

Set `UI_PASSWORD`, `RECOMMEND_URL` (the full URL of a chat completions endpoint), and `RECOMMEND_MODEL`
in the container environment. Set `RECOMMEND_API_KEY` when the endpoint requires a bearer token.
Choose a model endpoint reachable from the container. With a recent Orama build, add the companion
password under **Settings › Download service**, then enable **AI recommendations** for the current viewer.

Orama sends preferred genres, the just-watched title when available, and a shortlist of playable
or requestable titles. A hosted model provider receives that selection. The recommendation endpoint
ranks titles from the shortlist and returns picks and reasons. Plex Watchlist sync operates
independently of the model.

## For developers

`app.py` is the service (Python standard library plus `requests`). `updater.py` is the optional
container update checker. `ui.html`, `ui.css` and `ui.js` are the page. `python test_app.py` runs the
tests against fake Plex, Sonarr and Radarr. `node test_dashboard.mjs` checks the page.
Stable versions in `app.py` publish from `main`. The release workflow skips prereleases.

## License

[MIT](LICENSE) © 2026 Aggelos (DarkAngelGR).

Not affiliated with or endorsed by Plex, Inc., Sonarr, Radarr, Bazarr, or Samsung.
