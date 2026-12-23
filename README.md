<div align="center">

<!-- Animated Header Banner -->
<img src="https://capsule-render.vercel.app/api?type=waving&color=0:0f172a,50:1e293b,100:0ea5e9&height=220&section=header&text=Proxy%20Vault&fontSize=72&fontColor=f8fafc&fontAlignY=38&desc=Async%20Proxy%20Scraper%20%E2%80%A2%20Go-Powered%20Verifier%20%E2%80%A2%20Telegram%20Delivery%20Bot&descSize=18&descColor=94a3b8&descAlignY=60&animation=fadeIn" width="100%" alt="Proxy Vault Banner"/>

<br/>

<!-- Status & Tech Badges -->
<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%20(%E2%89%A53.11)-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python"/>
  <img src="https://img.shields.io/badge/Go-1.23%20Static%20Binary-00ADD8?style=for-the-badge&logo=go&logoColor=white" alt="Go"/>
  <img src="https://img.shields.io/badge/Telegram-Bot%20API-26A5E4?style=for-the-badge&logo=telegram&logoColor=white" alt="Telegram"/>
  <img src="https://img.shields.io/badge/SQLite-WAL%20Mode-003B57?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite"/>
  <img src="https://img.shields.io/badge/Docker-Multi--Stage-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker"/>
  <img src="https://img.shields.io/badge/Cloudflare-Workers-F38020?style=for-the-badge&logo=cloudflare&logoColor=white" alt="Cloudflare Workers"/>
</p>

<!-- Quick Info Pills -->
<p align="center">
  <img src="https://img.shields.io/badge/Sources-30%2B%20Feeds-10b981?style=flat-square&logo=rss&logoColor=white" alt="30+ Sources"/>
  <img src="https://img.shields.io/badge/RAM%20Target-%E2%89%A4512%20MB-6366f1?style=flat-square&logo=render&logoColor=white" alt="Render 512MB"/>
  <img src="https://img.shields.io/badge/Engine-Go%20%2B%20Python%20Fallback-0ea5e9?style=flat-square" alt="Hybrid Engine"/>
  <a href="https://github.com/junu098/proxy-vault-bot"><img src="https://img.shields.io/github/stars/junu098/proxy-vault-bot?style=flat-square&color=f59e0b&logo=github" alt="GitHub Stars"/></a>
  <a href="https://t.me/juned_aalam"><img src="https://img.shields.io/badge/Developer-%40juned__aalam-26A5E4?style=flat-square&logo=telegram&logoColor=white" alt="Developer"/></a>
</p>

<p align="center">
  <strong>Scrapes public proxy lists from 30+ sources, probes them with a static Go binary (with Python fallback), classifies by anonymity, protocol, country & IP type, stores in SQLite (WAL), and delivers via Telegram DM + a lightweight web status page.</strong>
</p>

<!-- Quick Navigation -->
<p align="center">
  <a href="#-features">Features</a> •
  <a href="#-tech-stack">Tech Stack</a> •
  <a href="#-architecture">Architecture</a> •
  <a href="#-how-to-use">How to Use</a> •
  <a href="#-environment-variables">Config</a> •
  <a href="#-deployment">Deploy</a> •
  <a href="#-developer--credits">Developer</a>
</p>

</div>

---

## ✨ Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🌐 Smart Multi-Source Scraping</h3>
      <p>Pulls from <b>30+ TXT, JSON, CSV, HTML & Base64</b> feeds through a pinned-IP <code>SafeDNSResolver</code> to block SSRF & DNS rebinding, with <code>ETag</code>/<code>If-Modified-Since</code> caching and dead-source cooldowns.</p>
    </td>
    <td width="50%" valign="top">
      <h3>⚡ Static Go Probing Engine</h3>
      <p>Offloads TCP, TLS, and SOCKS probing to a zero-dependency Go binary over NDJSON <code>stdin</code>/<code>stdout</code>—with automatic fallback to <code>python-socks</code> + <code>aiohttp</code>.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🛡️ Deep Reputation & Classification</h3>
      <p>Enriches live IPs with GeoLite2 Country/ASN MMDBs, FireHOL, Spamhaus DROP, Tor exits, AWS/GCP/Cloudflare CIDRs, rDNS PTR, and SpamCop DNSBL. Unknown ASNs stay <code>ISP-UNVERIFIED</code>.</p>
    </td>
    <td width="50%" valign="top">
      <h3>🤖 Telegram DM Bot + Admin Panel</h3>
      <p>4-step proxy wizard, Quick Grab (25 Best), live <code>/check</code>, quota tracking with per-user locks, private Auth Vault, source management, and automated channel exports.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>♻️ Self-Healing SQLite Pool</h3>
      <p>WAL-mode SQLite indexed by <code>(day, category, proto, country, capacity)</code> with accurate <code>country_stats</code> recomputation and a background stale-proxy re-checker.</p>
    </td>
    <td width="50%" valign="top">
      <h3>📊 Lightweight Web Dashboard</h3>
      <p>Built-in <code>aiohttp</code> server exposing a public status page (<code>/</code>), Render health endpoint (<code>/health</code>), metrics (<code>/api/metrics</code>), and token-protected <code>/logs</code>.</p>
    </td>
  </tr>
</table>

---

## 🛠️ Tech Stack

<div align="center">

<img src="https://skillicons.dev/icons?i=py,go,js,html,css,sqlite,docker,cloudflare,linux,git&theme=dark" alt="Tech Stack Icons"/>

</div>

| Layer | Technology | Version / Notes |
| :--- | :--- | :--- |
| **Bot, Scraper Loop & Web Server** | ![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white) | `3.12` (`>=3.11`) |
| **Hot Proxy Checker Worker** | ![Go](https://img.shields.io/badge/Go-00ADD8?style=flat-square&logo=go&logoColor=white) | `1.23` (stdlib only, static binary) |
| **Anonymity Echo Endpoint** *(optional)* | ![Cloudflare Workers](https://img.shields.io/badge/Cloudflare%20Workers-F38020?style=flat-square&logo=cloudflare&logoColor=white) | JavaScript ES module |
| **Status Page & Log Viewer** | ![HTML5](https://img.shields.io/badge/HTML%20%2F%20CSS%20%2F%20JS-E34F26?style=flat-square&logo=html5&logoColor=white) | Vanilla |
| **Database** | ![SQLite](https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white) | WAL mode (built-in) |
| **Containerization** | ![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white) | Multi-stage: `golang:1.23-alpine` + `python:3.12-slim` |

> **Core Python Packages:** `python-telegram-bot` • `aiohttp` • `aiohttp-socks` • `python-socks` • `aiodns` • `maxminddb` • `orjson` • `pydantic-settings` • `uvloop` *(Linux)*

---

## 🏗️ Architecture

Everything runs inside a single container to keep memory low enough for **Render's 512 MB free tier**. TCP/TLS/SOCKS probing is offloaded to the static Go binary over NDJSON `stdin`/`stdout`.

```mermaid
flowchart LR
    classDef src fill:#0f172a,stroke:#38bdf8,stroke-width:2px,color:#f8fafc
    classDef core fill:#1e293b,stroke:#818cf8,stroke-width:2px,color:#f8fafc
    classDef go fill:#082f49,stroke:#00ADD8,stroke-width:2px,color:#f8fafc
    classDef db fill:#064e3b,stroke:#10b981,stroke-width:2px,color:#f8fafc
    classDef out fill:#3b0764,stroke:#c084fc,stroke-width:2px,color:#f8fafc
    classDef opt fill:#431407,stroke:#fb923c,stroke-width:2px,color:#f8fafc,stroke-dasharray: 5 5

    SRC["30+ Proxy Sources\n(TXT / JSON / CSV / HTML / Base64)"]:::src --> FETCH["sources_pkg/\n(SafeDNSResolver + ETag + Cooldowns)"]:::core
    FETCH --> PARSE["sources_pkg/parser.py\n(Extract + Strip fake auth tags)"]:::core
    PARSE --> LOOP["worker_pkg/loop.py\n(Orchestrator + Dedup)"]:::core
    PARSE --> VAULT["worker_pkg/auth_vault.py\n(Private user:pass vault)"]:::db

    LOOP --> ENGINE["checker_pkg/engine.py"]:::core
    ENGINE --> GO["checker_go/proxy-checker\n(Static Go binary, NDJSON)"]:::go
    ENGINE -. "fallback" .-> PY["checker_pkg/prober.py\n(python-socks + aiohttp)"]:::core

    GO --> CF["worker/echo.js\n(Optional Cloudflare Worker)"]:::opt
    GO --> REP["checker_pkg/reputation.py\n(MMDB + CIDRs + Tor + PTR + DNSBL)"]:::core
    PY --> REP

    REP --> DB[("storage_pkg/\n(SQLite WAL)")]:::db
    RECHK["rechecker.py\n(Periodic stale-proxy pruner)"]:::core --> ENGINE
    RECHK --> DB

    DB --> BOT["bot_app/\n(Telegram DM Bot + Admin Panel)"]:::out
    DB --> WEB["web_server.py\n(aiohttp: /, /health, /api/metrics, /logs)"]:::out
```

### 🔄 Pipeline Overview

| Step | Stage | Module | What Happens |
| :---: | :--- | :--- | :--- |
| **1** | **Fetch & Parse** | `sources_pkg/` | Fetches feeds via pinned-IP `SafeDNSResolver` (anti-SSRF/DNS rebinding), honors `ETag`/`If-Modified-Since`, backs off dead feeds, and strips fake auth tags (e.g., `#:184ms@ip:port`) to bare `ip:port`. |
| **2** | **Check** | `checker_go/` + `checker_pkg/` | Streams unchecked proxies to the Go checker (or Python fallback). Verifies HTTP liveness, TLS-verified HTTPS `CONNECT`, IP leaks, and proxy header leaks (when `ECHO_URL` is set). |
| **3** | **Classify** | `checker_pkg/lists.py` + `reputation.py` | Enriches live IPs using GeoLite2 Country/ASN MMDBs, FireHOL, Spamhaus DROP, Tor exits, AWS/GCP/Cloudflare CIDRs, rDNS PTR checks, and SpamCop DNSBL. Unknown ASNs stay `ISP-UNVERIFIED`. |
| **4** | **Store** | `storage_pkg/` | Persists to SQLite (WAL) indexed by `(day, category, proto, country, capacity)`. `country_stats` are recomputed after writes, re-checks, and deletes so totals stay exact. |
| **5** | **Re-check** | `rechecker.py` | Periodically re-tests older verified proxies, updates latency/tier changes, and prunes dead entries. |
| **6** | **Serve** | `bot_app/` + `web_server.py` | Serves user/admin Telegram DMs with a per-user lock around quota deduction, plus `/`, `/health`, `/api/metrics`, and header-protected `/logs`. |

---

## 📁 Project Structure

```text
proxy-vault-bot/
├── bot.py                  # 🚀 Application entrypoint
├── config.py               # ⚙️ Typed settings (pydantic-settings) & redacted logging
├── rechecker.py            # ♻️ Background re-checker for stale proxies
├── web_server.py           # 🌐 In-process aiohttp server (status, metrics, logs)
├── bot_app/                # 🤖 Telegram handlers, keyboards, formatters, delivery, alerts
├── checker_go/             # ⚡ Zero-dependency static Go proxy checker
├── checker_pkg/            # 🔬 Go bridge, Python fallback prober, MMDB/CIDR lists, reputation
├── sources_pkg/            # 📡 Source catalog (31 defaults), parsers, SSRF-safe fetcher
├── storage_pkg/            # 🗄️ SQLite WAL schema & repository mixins
├── worker_pkg/             # 🔁 Scraper loop, queries, state, private auth vault
├── worker/                 # ☁️ Optional Cloudflare Echo Worker (echo.js)
├── templates/index.html    # 📊 Web status page & log viewer
└── tests/                  # 🧪 Unit tests
```

---

## 🎮 How to Use

> [!IMPORTANT]
> All bot commands work in **private DM only** — group messages are automatically ignored.

### 👤 Users

| Action | Command / Button | Description |
| :--- | :--- | :--- |
| **Open Menu** | `/start` | Opens the interactive main menu. |
| **Quick Grab** | `Quick Grab (25 Best)` | Instantly returns the top 25 verified clean proxies. |
| **Filtered Grab** | `Get Proxies` | 4-step wizard: **Tier → Protocol → Country → Speed & Amount**. ≤30 proxies in a code block; larger batches as a `.txt` file. |
| **Live Checker** | `/check ip:port socks5://ip:port` | Live-tests up to 25 pasted proxies (sorted alive-first with latency, country, TLS flag & tier). |
| **Stats & Quota** | `Pool Stats` / `My Quota` | Live counts per tier and remaining daily limit (resets at `00:00 UTC`). |
| **Exit / Info** | `/cancel` • `/help` | Cancel any active prompt or view proxy tier definitions. |

### 👑 Owner (`OWNER_ID`)

Open `/start` → **Admin Panel** (or use commands directly):

- **Country Progress** (`/stats`) — Per-country daily progress against `max_total` and `max_elite`.
- **Auth Vault** (`/auth`) — View/export verified or full `user:pass` entries, trigger verification, send to `FILE_CHANNEL_ID`, switch auto-send (`DM` / `Channel` / `Both` / `Off`), or clear the vault.
- **Sources** — Bulk-add URLs (text or `.txt`/`.json`), browse/remove sources, force retest, and prune dead/404 sources.
- **Routing** — Send progress/announcements to `LOG_GROUP_ID`, upload daily summaries to `FILE_CHANNEL_ID`, and test channel permissions.
- **Export Today / Storage** — Export categorized `.txt` files, inspect DB/temp disk usage, and clear old/all proxies.
- **Pause / Resume** (`/pause`, `/resume`) — Pause or resume scraping without losing today's data.

### 🌐 Web Endpoints

| Endpoint | Access | Purpose |
| :--- | :---: | :--- |
| `/` | Public | Live status page & dashboard |
| `/health` | Public | JSON health check *(used by Render)* |
| `/api/metrics` | Public | Alias of `/health` polled by the dashboard |
| `/logs` | Token | Admin log buffer — requires `X-Logs-Token: <LOGS_SECRET>` (`403` if unset) |

---

## ⚙️ Environment Variables

Copy `sample.env` to `.env` locally, or configure these in Render / Docker:

| Variable | Required | Default | Description |
| :--- | :---: | :---: | :--- |
| `TELEGRAM_BOT_TOKEN` | ✅ Yes | — | Bot token from `@BotFather` |
| `OWNER_ID` | ✅ Yes | — | Numeric Telegram user ID for admin access |
| `LOG_GROUP_ID` | ➖ No | — | Group ID for progress posts & alerts *(bot must be Admin)* |
| `FILE_CHANNEL_ID` | ➖ No | — | Private channel ID for daily `.txt` archives & vault backups *(bot must be Admin)* |
| `LOGS_SECRET` | ⭐ Recommended | — | Secret header token for `/logs` *(auto-generated by `render.yaml`)* |
| `ALLOW_PUBLIC_LOGS` | ➖ No | `false` | Set `true` only if you intentionally want `/logs` open |
| `ECHO_URL` | ➖ No | — | Deployed Cloudflare Echo Worker URL |
| `PORT` | ➖ No | `8000` | HTTP server port |
| `CHECK_CONCURRENCY` | ➖ No | `60` | Concurrent probes during scraper sweeps |
| `USER_CHECK_CONCURRENCY` | ➖ No | `25` | Concurrent probes for `/check` |
| `DNSBL_CONCURRENCY` | ➖ No | `12` | Concurrent DNSBL lookups |
| `PTR_CONCURRENCY` | ➖ No | `12` | Concurrent reverse DNS lookups |
| `RECHECK_INTERVAL_SECONDS` | ➖ No | `900` | Interval between stale-proxy re-checks |
| `RECHECK_BATCH_SIZE` | ➖ No | `150` | Proxies re-checked per pass |
| `RECHECK_MIN_AGE_SECONDS` | ➖ No | `1200` | Minimum age before a proxy is eligible for re-check |
| `DNSBL_ZONES` | ➖ No | `bl.spamcop.net` | Comma-separated DNSBL zones |
| `GO_CHECKER_BIN` | ➖ No | `auto` | Override Go binary path (auto-detected at `/app/bin/proxy-checker` or `checker_go/proxy-checker`) |

---

## 🚀 Deployment

<details open>
<summary><b>☁️ Deploy on Render (Blueprint / Docker)</b></summary>
<br/>

The repository ships with a multi-stage `Dockerfile` and `render.yaml`.

1. Push the repository to GitHub.
2. On Render: **New** → **Blueprint** *(picks up `render.yaml`)*, or create a **Web Service** with **Runtime: Docker**.
3. Set `TELEGRAM_BOT_TOKEN`, `OWNER_ID`, and optionally `LOG_GROUP_ID`, `FILE_CHANNEL_ID`, and `ECHO_URL`.
4. Confirm **Health Check Path** is `/health`.
5. For the first deploy (or to refresh baked GeoIP/CIDR lists), run **Manual Deploy → Clear build cache & deploy**.

> [!WARNING]
> Render's **free** plan has an ephemeral disk, so `data/proxy_vault.db`, custom sources, and saved auth entries reset on redeploy. Pre-baked GeoIP/CIDR files in the Docker image and daily `.txt` archives in `FILE_CHANNEL_ID` remain intact.
>
> **Tip:** If you see occasional Telegram polling timeouts during the first ~20k-proxy sweep on free tier, lower `CHECK_CONCURRENCY` to `50`.

</details>

<details>
<summary><b>🐳 Deploy on a VPS — Docker (Recommended)</b></summary>
<br/>

```bash
git clone https://github.com/junu098/proxy-vault-bot.git
cd proxy-vault-bot
cp sample.env .env
nano .env   # fill in your values and a strong LOGS_SECRET

docker build -t proxy-vault-bot .
docker run -d \
  --name proxy-vault-bot \
  --restart unless-stopped \
  --env-file .env \
  -p 8000:8000 \
  -v $(pwd)/data:/app/data \
  proxy-vault-bot
```

> [!TIP]
> Mounting `-v $(pwd)/data:/app/data` preserves `proxy_vault.db`, custom `sources.json`, and your Auth Vault across restarts and rebuilds. On first run with an empty host `data/` directory, the bot downloads the GeoIP/CIDR lists automatically.

**Logs & Updates:**

```bash
docker logs -f proxy-vault-bot

# Update after new commits
git pull
docker build -t proxy-vault-bot .
docker rm -f proxy-vault-bot
# then re-run the docker run command above
```

</details>

<details>
<summary><b>🖥️ Deploy on a VPS — Without Docker (Python + optional Go)</b></summary>
<br/>

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip build-essential golang-go git
git clone https://github.com/junu098/proxy-vault-bot.git
cd proxy-vault-bot

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Optional: build the Go checker (falls back to Python if skipped)
cd checker_go && CGO_ENABLED=0 go build -ldflags="-s -w" -o proxy-checker . && cd ..

cp sample.env .env
nano .env
python bot.py
```

For auto-restart on boot, create `/etc/systemd/system/proxy-vault-bot.service`:

```ini
[Unit]
Description=Proxy Vault Bot
After=network.target

[Service]
WorkingDirectory=/path/to/proxy-vault-bot
EnvironmentFile=/path/to/proxy-vault-bot/.env
ExecStart=/path/to/proxy-vault-bot/.venv/bin/python bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Enable and start it:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now proxy-vault-bot
sudo journalctl -u proxy-vault-bot -f
```

</details>

<details>
<summary><b>⚡ Deploy Cloudflare Echo Worker (Optional)</b></summary>
<br/>

Used for accurate header-leak anonymity checks (`X-Forwarded-For`, `Via`, `Forwarded`, etc.) on HTTP-only proxies. Cloudflare's free tier includes **100,000 requests/day**.

**Dashboard (easiest):**
1. Go to [dash.cloudflare.com](https://dash.cloudflare.com) → **Workers & Pages** → **Create** → **Create Worker**.
2. Name it (e.g., `proxy-vault-echo`) → **Deploy**.
3. Click **Edit code**, paste the contents of `worker/echo.js`, and click **Deploy**.
4. Copy the generated URL (`https://<name>.<subdomain>.workers.dev`).

**Wrangler CLI:**
```bash
cd worker
npx wrangler login
npx wrangler deploy
```

Set that URL as `ECHO_URL` in Render or your VPS `.env` and restart the bot.

</details>

---

## 🧪 Running Locally & Tests

```bash
pip install -r requirements.txt
python bot.py

# Run unit tests
python -m unittest discover -s tests -v
```

---

## 👨‍💻 Developer & Credits

<div align="center">

<br/>

<table>
  <tr>
    <td align="center" width="220">
      <a href="https://t.me/juned_aalam">
        <img src="https://img.shields.io/badge/Lead%20Developer-0f172a?style=flat-square&logo=visualstudiocode&logoColor=38bdf8" alt="Lead Developer"/><br/><br/>
        <b>@juned_aalam</b>
      </a><br/>
      <sub>Creator &amp; Maintainer</sub><br/><br/>
      <a href="https://t.me/juned_aalam"><img src="https://img.shields.io/badge/Telegram-Contact-26A5E4?style=flat-square&logo=telegram&logoColor=white" alt="Telegram"/></a>
      <a href="https://github.com/junu098"><img src="https://img.shields.io/badge/GitHub-Profile-181717?style=flat-square&logo=github&logoColor=white" alt="GitHub"/></a>
    </td>
  </tr>
</table>

<br/>

**Built & Maintained With**

<p align="center">
  <a href="https://t.me/Fx_Recovery"><img src="https://img.shields.io/badge/%40Fx__Recovery-Telegram-26A5E4?style=for-the-badge&logo=telegram&logoColor=white" alt="Fx_Recovery"/></a>
  <a href="https://t.me/Fx_Team_Link"><img src="https://img.shields.io/badge/%40Fx__Team__Link-Telegram-0ea5e9?style=for-the-badge&logo=telegram&logoColor=white" alt="Fx_Team_Link"/></a>
  <a href="https://t.me/temphaibkl"><img src="https://img.shields.io/badge/%40temphaibkl-Telegram-6366f1?style=for-the-badge&logo=telegram&logoColor=white" alt="temphaibkl"/></a>
</p>

<br/>

<sub>If you find <b>Proxy Vault</b> useful, consider giving the repository a ⭐ on GitHub!</sub>

<!-- Footer Wave -->
<img src="https://capsule-render.vercel.app/api?type=waving&color=0:0ea5e9,50:1e293b,100:0f172a&height=110&section=footer" width="100%" alt="Footer"/>

</div>