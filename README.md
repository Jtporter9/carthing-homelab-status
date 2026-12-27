# Car Thing homelab status

This repo turns a Spotify Car Thing into a glanceable status panel for a Proxmox homelab. The panel is 800×480, uses dot-matrix styling, and needs no frameworks or build step.

![Home](docs/screenshots/home.png)

The Car Thing plugs into the Proxmox host over USB. A small Python server on the host runs health checks every 30 seconds. The Car Thing's built-in Chromium loads the page from `127.0.0.1:8770` through `adb reverse`. All four top buttons and the dial are mapped to navigation.

## Screenshots

| | |
|---|---|
| **Home**: 15 checks plus the clock and weather<br>![Home](docs/screenshots/home.png) | **Dial turn on Home**: highlights a tile<br>![Selection](docs/screenshots/home-select.png) |
| **Button 2: Proxmox**: 1 h CPU and memory charts, guests, storage, Docker<br>![Proxmox](docs/screenshots/proxmox.png) | **Button 3: Network**: ping chart, AdGuard stats, Tailscale peers<br>![Network](docs/screenshots/network.png) |
| **Button 4: Weather**: now, the next 12 hours, 5 days<br>![Weather](docs/screenshots/weather.png) | **Detail: Memory**: 1 h chart and per-guest usage<br>![Memory detail](docs/screenshots/detail-memory.png) |
| **Detail: Git backup**: check history and the last runs<br>![Backup detail](docs/screenshots/detail-backup.png) | **Detail: Internet**: ping history, average, worst, failures<br>![Internet detail](docs/screenshots/detail-internet.png) |

## Controls

| Input | Action |
|---|---|
| Button 1 | Home. Pressing it again on an idle Home refreshes all checks now |
| Button 2 / 3 / 4 | Proxmox / Network / Weather pages |
| Dial turn | Home: move the tile highlight. Detail: next or previous tile. Other pages: scroll |
| Dial press | Home: highlight, then open the highlighted tile's detail. Other pages: refresh now |
| Back button | Step out one level (detail → Home → clear highlight) |
| 60 s idle | Return to Home |

These are the raw events the Car Thing sends to the page. Top buttons send `keydown` `1`–`4`, a dial turn sends `wheel` with `deltaX` ±53, a dial press sends `Enter`, and back sends `Escape`.

The panel is **view-only**. The one thing it can do besides display data is refresh, which runs the checks early and changes nothing on the server.

## Checks

| Tile | How it's measured |
|---|---|
| CPU / Memory / Storage / Uptime | `/proc` on the Proxmox host |
| AdGuard CT / Services CT | `pct status $ADGUARD_CT` / `pct status $SERVICES_CT` |
| DNS | `dig @$DNS_SERVER example.com` |
| Internet | `ping $PING_TARGET` |
| Basic Memory | HTTP probe of `$BASIC_MEMORY_URL` (optional) |
| Containers | `docker ps` inside `$SERVICES_CT` (expects `$CONTAINERS_EXPECTED` up) |
| Git backup | age and result of `$BACKUP_UNIT` inside `$SERVICES_CT` (optional) |
| Tailscale | `tailscale status --json` backend state |
| One tile per `$BOXES` entry | LAN ping, falling back to the Tailscale peer state |
| NIC | count of `Hardware Unit Hang` lines in the kernel log since boot |

Each check reports `ok`, `warn` or `bad`. Home shows "ALL SYSTEMS OK" or the problems, and blinks while anything is bad.

The detail data refreshes every 60 s and comes from `pvesh get /cluster/resources`, `docker ps`, `journalctl` and `tailscale status`. AdGuard's daily totals come from the tail of its `querylog.json`, so no AdGuard login is needed. Weather comes from [Open-Meteo](https://open-meteo.com/), which needs no API key.

## How it fits together

```
Car Thing (Chromium 69 kiosk)
   │  http://127.0.0.1:8770  ── adb reverse over USB ──┐
   ▼                                                    ▼
carthing-boot.html  ──waits for server──▶  server.py on the Proxmox host
                                             ├─ GET  /            index.html
                                             ├─ GET  /api/status  checks + weather (30 s)
                                             ├─ GET  /api/detail  guests, storage, peers, history (60 s)
                                             └─ POST /api/refresh run checks now
```

## Files

| File | What it is |
|---|---|
| `.env.example` | Template for your `.env` |
| `server.py` | Server using only the Python standard library. It runs the checks, keeps 1 h of history (120 × 30 s), and serves the API and page |
| `index.html` | ES5 front end (Chromium 69). Draws on a canvas with a built-in 5×7 dot font |
| `carthing-boot.html` | Boot page installed on the Car Thing. It retries until the server answers, then redirects |
| `adb-keeper.sh` | Re-applies `adb reverse tcp:8770` after reboots and replugs |
| `cdp.py` | Debug helper over Chrome DevTools, with `reload`, `eval <expr>` and `shot <png>` |
| `deploy/homelab-status.service` | systemd unit for `server.py` |
| `deploy/carthing-adb.service` | systemd unit for `adb-keeper.sh` |

## Install (on the Proxmox host)

Needs a Proxmox host, a Car Thing already flashed with [DeskThing](https://deskthing.app) (so `adb` can reach it), and a USB data cable.

```bash
git clone https://github.com/Jtporter9/carthing-homelab-status.git && cd carthing-homelab-status
apt install -y adb dnsutils
mkdir -p /opt/homelab-status
cp server.py index.html adb-keeper.sh cdp.py /opt/homelab-status/
cp deploy/*.service /etc/systemd/system/
cp .env.example /opt/homelab-status/.env && chmod 600 /opt/homelab-status/.env
```

Edit `/opt/homelab-status/.env` for your homelab (see [Configuration](#configuration)), then start it:

```bash
systemctl daemon-reload
systemctl enable --now homelab-status carthing-adb
```

Then make the Car Thing load `carthing-boot.html` as its start page. This setup replaced the DeskThing page on the device.

## Configuration

Everything specific to one homelab lives in `.env` next to `server.py`. The repo ignores `.env`, so it is never committed. After changing it, run `systemctl restart homelab-status`.

| Variable | Meaning |
|---|---|
| `DNS_SERVER` | DNS server to test |
| `PING_TARGET` | host pinged for the Internet tile and chart |
| `ADGUARD_CT`, `SERVICES_CT` | Proxmox container IDs: AdGuard, and the Docker host |
| `CONTAINERS_EXPECTED` | Docker containers that should be up (`0` = all that exist) |
| `BASIC_MEMORY_URL` | optional; the HTTP health probe tile is hidden when blank |
| `BACKUP_UNIT` | optional; systemd unit in `SERVICES_CT` whose last runs are shown |
| `BOXES` | `name=ip,name=ip`: other machines, one tile each |
| `WX_LAT`, `WX_LON`, `WX_TZ` | weather location and IANA timezone |
| `PORT` | listen port (default `8770`). `adb-keeper.sh` and `carthing-boot.html` have 8770 written in, so change those too |

Temperatures are in Fahrenheit. For Celsius, change `temperature_unit` in `server.py`.

## Debugging

```bash
adb forward tcp:9222 tcp:2222
python3 /opt/homelab-status/cdp.py reload
python3 /opt/homelab-status/cdp.py eval 'page+","+view+","+sel'
python3 /opt/homelab-status/cdp.py shot /tmp/screen.png
```

**Before you share a screenshot:** the panel shows machine names, Tailscale peers, container names and, on a box's detail page, its LAN IP. The names in the screenshots above are blurred.

**Gotcha:** never run `adb reverse --list` on the Car Thing. It crashes adbd on this firmware.
