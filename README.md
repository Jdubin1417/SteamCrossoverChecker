# Steam Crossover Checker

A small **local** web app that reads your Steam library and shows each game's
compatibility rating from **CrossOver** (CodeWeavers) and **ProtonDB**, side by
side, in a sortable/filterable table.

Everything runs on your machine. Your Steam API key never leaves localhost
(it's sent only to the official Steam API).

## Screenshot of what it does

```
Game                      CrossOver        ProtonDB
Cyberpunk 2077            ★★★★☆            [Gold]
Hades                     ★★★★★            [Platinum]
Some Obscure Game         — not found      — no reports
```

## How it works

| Source     | Method                                                                    |
|------------|---------------------------------------------------------------------------|
| Steam      | Official Steam Web API (`GetOwnedGames`, vanity-URL resolution).           |
| ProtonDB   | Public per-appid JSON summary (`/api/v1/reports/summaries/{appid}.json`).  |
| CrossOver  | No public API, so the app scrapes the public compatibility search page and fuzzy-matches each game by name (5-star rating). |
| Native     | Steam storefront `appdetails?filters=platforms` — shows official Windows / Mac / Linux builds. |

Results are cached in a local `cache.db` (SQLite) for 7 days (library list 6h),
and the browser keeps your last results so reopening the page is instant.
A **Refresh library** button forces a fresh pull. You can filter by CrossOver
rating (e.g. 4★+, rated only, not-found only).

## Setup

```bash
cd SteamCrossoverChecker
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Then open <http://127.0.0.1:5057>.

You'll need:
1. A **Steam Web API key** — free from <https://steamcommunity.com/dev/apikey>.
2. Your **SteamID64, profile URL, or vanity name** (e.g. the custom part of
   `steamcommunity.com/id/yourname`).

> **Important:** your Steam profile's *Game details* privacy must be set to
> **Public** (Steam → Profile → Edit Profile → Privacy Settings), otherwise the
> API returns an empty library.

## Notes & caveats

- **Name matching is fuzzy.** Steam and CrossOver don't share IDs, so the app
  matches by normalized name. A `≈` marker next to a CrossOver rating means the
  match was low-confidence — hover it to see what it matched against. Click the
  stars to open the CrossOver page and verify.
- **Scraping is best-effort.** If CodeWeavers changes their HTML, the CrossOver
  column may break; the selector lives in `_scrape_crossover()` in `app.py`.
- Be a good citizen: scrape requests are serialized and throttled. The local
  cache means you normally hit each game only once a week.
- "Remember on this device" stores your key in the browser's `localStorage`.
  Leave it unchecked on shared machines.

## Privacy

This app is 100% local. Nothing is sent anywhere except the official Steam,
ProtonDB, and CodeWeavers APIs. Your API key and SteamID stay on your machine:

- The local `cache.db` (your library + ratings) is **git-ignored** and never
  committed.
- "Remember on this device" stores your key only in your browser's
  `localStorage` — it is never written to the repo. Leave it unchecked on shared
  machines.
- No secrets are hardcoded anywhere in the source.

## Project layout

```
app.py                 Flask backend + Steam/ProtonDB/CrossOver logic
templates/index.html   UI
static/style.css       Styling
static/app.js          Frontend logic (fetch, render, sort, filter)
requirements.txt
```
