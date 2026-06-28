"""Steam Crossover Checker - Flask backend.

Reads a Steam library and reports CrossOver + ProtonDB compatibility.

Data sources:
  - Steam Web API   (owned games / vanity resolution)
  - ProtonDB        (per-appid JSON summary)
  - CrossOver DB    (scraped HTML search results from codeweavers.com)
"""

import json
import os
import re
import sqlite3
import threading
import time
from difflib import SequenceMatcher

import requests
from bs4 import BeautifulSoup
from flask import Flask, g, jsonify, render_template, request

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

DB_PATH = os.path.join(os.path.dirname(__file__), "cache.db")
CACHE_TTL = 60 * 60 * 24 * 7  # 7 days
LIBRARY_TTL = 60 * 60 * 6     # 6 hours for owned-games list
USER_AGENT = "SteamCrossoverChecker/1.0 (local personal tool)"

_session = requests.Session()
_session.headers.update({"User-Agent": USER_AGENT})

# Be polite to codeweavers: serialize + throttle scrape requests.
_crossover_lock = threading.Lock()
_last_crossover_hit = [0.0]
CROSSOVER_MIN_INTERVAL = 0.4  # seconds between scrape requests

# Steam storefront is rate-limited (~200/5min); serialize + throttle.
_store_lock = threading.Lock()
_last_store_hit = [0.0]
STORE_MIN_INTERVAL = 0.35


# --------------------------------------------------------------------------- #
# Cache (SQLite)
# --------------------------------------------------------------------------- #
def get_db():
    db = getattr(g, "_db", None)
    if db is None:
        db = g._db = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
    return db


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS protondb_cache (
            appid INTEGER PRIMARY KEY,
            tier  TEXT,
            fetched_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS crossover_cache (
            norm_name TEXT PRIMARY KEY,
            rating    INTEGER,   -- 0-5 stars, NULL if not found
            matched_name TEXT,
            slug      TEXT,
            url       TEXT,
            score     REAL,      -- fuzzy match confidence 0-1
            fetched_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS platforms_cache (
            appid   INTEGER PRIMARY KEY,
            windows INTEGER,
            mac     INTEGER,
            linux   INTEGER,
            fetched_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS library_cache (
            steamid TEXT PRIMARY KEY,
            games   TEXT,        -- JSON array of {appid,name}
            fetched_at INTEGER
        );
        """
    )
    db.commit()
    db.close()


@app.teardown_appcontext
def close_db(exc):
    db = getattr(g, "_db", None)
    if db is not None:
        db.close()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def normalize(name: str) -> str:
    """Normalize a game name for matching/caching."""
    name = name.lower()
    name = name.replace("&", " and ")
    name = re.sub(r"[\u2122\u00ae\u00a9]", "", name)  # ™ ® ©
    name = re.sub(r"[^a-z0-9]+", " ", name)
    # Drop common edition noise words that hurt matching.
    name = re.sub(
        r"\b(goty|game of the year|definitive|deluxe|ultimate|complete|"
        r"remastered|edition|enhanced|standard)\b",
        " ",
        name,
    )
    return re.sub(r"\s+", " ", name).strip()


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


# --------------------------------------------------------------------------- #
# Steam
# --------------------------------------------------------------------------- #
STEAMID_RE = re.compile(r"^\d{17}$")


def resolve_steamid(api_key: str, ident: str) -> str:
    """Accept a 17-digit steamid64, a profile URL, or a vanity name."""
    ident = ident.strip()
    # Pull the tail of a profile URL.
    m = re.search(r"steamcommunity\.com/(?:profiles|id)/([^/?#]+)", ident)
    if m:
        ident = m.group(1)
    if STEAMID_RE.match(ident):
        return ident
    r = _session.get(
        "https://api.steampowered.com/ISteamUser/ResolveVanityURL/v1/",
        params={"key": api_key, "vanityurl": ident},
        timeout=15,
    )
    r.raise_for_status()
    resp = r.json().get("response", {})
    if resp.get("success") == 1:
        return resp["steamid"]
    raise ValueError(f"Could not resolve '{ident}' to a SteamID.")


def get_owned_games(api_key: str, steamid: str, force_refresh: bool = False):
    db = get_db()
    if not force_refresh:
        row = db.execute(
            "SELECT games, fetched_at FROM library_cache WHERE steamid=?",
            (steamid,),
        ).fetchone()
        if row and time.time() - row["fetched_at"] < LIBRARY_TTL:
            return json.loads(row["games"]), True

    r = _session.get(
        "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/",
        params={
            "key": api_key,
            "steamid": steamid,
            "include_appinfo": 1,
            "include_played_free_games": 1,
            "format": "json",
        },
        timeout=30,
    )
    r.raise_for_status()
    games = r.json().get("response", {}).get("games", [])
    out = [
        {"appid": gm["appid"], "name": gm.get("name", f"App {gm['appid']}")}
        for gm in games
        if gm.get("name")
    ]
    out.sort(key=lambda x: x["name"].lower())
    if out:
        db.execute(
            "INSERT OR REPLACE INTO library_cache (steamid, games, fetched_at) "
            "VALUES (?,?,?)",
            (steamid, json.dumps(out), int(time.time())),
        )
        db.commit()
    return out, False


# --------------------------------------------------------------------------- #
# ProtonDB
# --------------------------------------------------------------------------- #
def protondb_tier(appid: int):
    db = get_db()
    row = db.execute(
        "SELECT tier, fetched_at FROM protondb_cache WHERE appid=?", (appid,)
    ).fetchone()
    if row and time.time() - row["fetched_at"] < CACHE_TTL:
        return row["tier"]

    tier = None
    try:
        r = _session.get(
            f"https://www.protondb.com/api/v1/reports/summaries/{appid}.json",
            timeout=15,
        )
        if r.status_code == 200:
            tier = r.json().get("tier")
        # 404 => no reports; cache the miss as None.
    except requests.RequestException:
        return None  # transient; don't poison cache

    db.execute(
        "INSERT OR REPLACE INTO protondb_cache (appid, tier, fetched_at) "
        "VALUES (?,?,?)",
        (appid, tier, int(time.time())),
    )
    db.commit()
    return tier


# --------------------------------------------------------------------------- #
# CrossOver (scrape)
# --------------------------------------------------------------------------- #
def _scrape_crossover(name: str):
    """Return best match dict for a steam game name, or a not-found result."""
    with _crossover_lock:
        wait = CROSSOVER_MIN_INTERVAL - (time.time() - _last_crossover_hit[0])
        if wait > 0:
            time.sleep(wait)
        try:
            r = _session.get(
                "https://www.codeweavers.com/compatibility/",
                params={"name": name, "search": "app"},
                timeout=20,
            )
        finally:
            _last_crossover_hit[0] = time.time()

    result = {"rating": None, "matched_name": None, "slug": None,
              "url": None, "score": 0.0}
    if r.status_code != 200:
        return result

    soup = BeautifulSoup(r.text, "html.parser")
    table = soup.find("table", id="teTable-app")
    if not table or not table.tbody:
        return result

    target = normalize(name)
    best = None
    for tr in table.tbody.find_all("tr"):
        link = tr.find("a", href=re.compile(r"/compatibility/crossover/"))
        if not link:
            continue
        cand_name = link.get_text(strip=True)
        score = similarity(target, normalize(cand_name))
        if best is None or score > best[0]:
            rating = len(tr.select("ul.star-rating-table li.active"))
            slug = link["href"].rsplit("/", 1)[-1]
            best = (score, cand_name, rating, slug, link["href"])

    if best:
        result.update(
            score=round(best[0], 3),
            matched_name=best[1],
            rating=best[2],
            slug=best[3],
            url="https://www.codeweavers.com" + best[4],
        )
    return result


def crossover_lookup(name: str):
    norm = normalize(name)
    db = get_db()
    row = db.execute(
        "SELECT rating, matched_name, slug, url, score, fetched_at "
        "FROM crossover_cache WHERE norm_name=?",
        (norm,),
    ).fetchone()
    if row and time.time() - row["fetched_at"] < CACHE_TTL:
        return {
            "rating": row["rating"],
            "matched_name": row["matched_name"],
            "slug": row["slug"],
            "url": row["url"],
            "score": row["score"],
        }

    res = _scrape_crossover(name)
    db.execute(
        "INSERT OR REPLACE INTO crossover_cache "
        "(norm_name, rating, matched_name, slug, url, score, fetched_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (norm, res["rating"], res["matched_name"], res["slug"],
         res["url"], res["score"], int(time.time())),
    )
    db.commit()
    return res


# --------------------------------------------------------------------------- #
# Native platforms (Steam storefront)
# --------------------------------------------------------------------------- #
def native_platforms(appid: int):
    """Return {'windows':bool,'mac':bool,'linux':bool} or None if unknown."""
    db = get_db()
    row = db.execute(
        "SELECT windows, mac, linux, fetched_at FROM platforms_cache "
        "WHERE appid=?", (appid,)
    ).fetchone()
    if row and time.time() - row["fetched_at"] < CACHE_TTL:
        if row["windows"] is None:
            return None
        return {"windows": bool(row["windows"]), "mac": bool(row["mac"]),
                "linux": bool(row["linux"])}

    plats = None
    with _store_lock:
        wait = STORE_MIN_INTERVAL - (time.time() - _last_store_hit[0])
        if wait > 0:
            time.sleep(wait)
        try:
            r = _session.get(
                "https://store.steampowered.com/api/appdetails",
                params={"appids": appid, "filters": "platforms"},
                timeout=15,
            )
            if r.status_code == 200:
                entry = r.json().get(str(appid), {})
                if entry.get("success"):
                    plats = entry["data"]["platforms"]
        except (requests.RequestException, ValueError, KeyError):
            return None  # transient; don't poison cache
        finally:
            _last_store_hit[0] = time.time()

    if plats:
        db.execute(
            "INSERT OR REPLACE INTO platforms_cache "
            "(appid, windows, mac, linux, fetched_at) VALUES (?,?,?,?,?)",
            (appid, int(plats["windows"]), int(plats["mac"]),
             int(plats["linux"]), int(time.time())),
        )
    else:
        db.execute(
            "INSERT OR REPLACE INTO platforms_cache "
            "(appid, windows, mac, linux, fetched_at) VALUES (?,NULL,NULL,NULL,?)",
            (appid, int(time.time())),
        )
    db.commit()
    return plats


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.after_request
def no_cache(resp):
    if request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/owned", methods=["POST"])
def api_owned():
    data = request.get_json(force=True)
    api_key = (data.get("api_key") or "").strip()
    ident = (data.get("steamid") or "").strip()
    refresh = bool(data.get("refresh"))
    if not api_key or not ident:
        return jsonify({"error": "api_key and steamid are required"}), 400
    try:
        steamid = resolve_steamid(api_key, ident)
        games, from_cache = get_owned_games(api_key, steamid, force_refresh=refresh)
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else 502
        msg = "Invalid Steam API key." if code in (401, 403) else str(e)
        return jsonify({"error": msg}), 502
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except requests.RequestException as e:
        return jsonify({"error": f"Steam request failed: {e}"}), 502
    if not games:
        return jsonify({
            "error": "No games found. The profile's game details may be "
                     "private (Steam > Privacy > Game details = Public)."
        }), 404
    return jsonify({"steamid": steamid, "games": games, "cached": from_cache})


@app.route("/api/compat")
def api_compat():
    try:
        appid = int(request.args.get("appid", ""))
    except ValueError:
        return jsonify({"error": "bad appid"}), 400
    name = request.args.get("name", "")
    proton = protondb_tier(appid)
    cross = crossover_lookup(name)
    native = native_platforms(appid)
    return jsonify({"appid": appid, "name": name, "protondb": proton,
                    "crossover": cross, "native": native})


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 5057))
    print(f" * Steam Crossover Checker -> http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
