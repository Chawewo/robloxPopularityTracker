"""Find games Rolimons has not listed yet, and read their player counts straight from Roblox.

Rolimons adds games late and in bursts, so a game can pass 100,000 players before the tracker
sees it. Every run this scans Roblox's own Explore lists and a few searches, remembers every
game found in data/discovered.csv, and keeps reading unlisted games directly from Roblox even
after they fall off every list. The same file records launch evidence: the first day a game was
on any list, the first day on Up-and-Coming, and any change to its maturity label.

Roblox rate-limits these endpoints hard, so every loop paces itself, waits out a limit instead
of giving up, and stops at a time budget. Games not read this run are read first next run.

Best effort: these endpoints are public but undocumented, and losing them must never stop the
Rolimons collection.
"""
import json
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import charts
import config
from collect import append_rows, atomic_write, csv_text, read_csv, utc_text
from enrich import GAMES_URL, batches, fetch_once, paced

ICON_URL = "https://thumbnails.roblox.com/v1/games/icons?universeIds={}&size=150x150&format=Webp&isCircular=false"
SEARCH_URL = "https://apis.roblox.com/search-api/omni-search?searchQuery={}&pageType=all&sessionId={}"
FIELDS = ["game_id", "universe_id", "name", "icon_url", "created", "first_chart", "first_up_and_coming",
          "listed", "maturity", "visits_at_first", "last_active", "last_read", "last_excluded", "found_on"]
COVERAGE_FIELDS = ["date", "charted_5k", "missing_5k", "charted_500", "missing_500", "watching",
                   "lists_scanned", "searched", "read_wanted", "read_done"]
MATURITY_FIELDS = ["timestamp", "game_id", "old", "new"]
STATE_FILE = "discovery_state.json"


def read_state(data_dir):
    try:
        return json.loads((Path(data_dir) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def rotation(items, cursor, size):
    """The next `size` items after `cursor`, wrapping round, and the cursor to use next time."""
    if not items or size <= 0:
        return [], 0
    cursor %= len(items)
    picked = [items[(cursor + offset) % len(items)] for offset in range(min(size, len(items)))]
    return picked, (cursor + len(picked)) % len(items)


def rotating_lists():
    return [(device, country) for country in config.DISCOVERY_COUNTRIES for device in config.DISCOVERY_DEVICES
            if (device, country) not in config.DISCOVERY_SCANS]


def scan_plan(state):
    """Core lists every run, plus the next slice of every other device and country list."""
    extra, _ = rotation(rotating_lists(), state.get("scan_cursor", 0), config.DISCOVERY_ROTATE)
    return list(config.DISCOVERY_SCANS) + extra


def advance(cursor, done, total):
    """Move a rotation on by what was actually done, so a list cut short is first next time."""
    return (cursor + done) % total if total else 0


def search(fetch, pause, terms, clock=time.monotonic):
    """Games Roblox's search returns for these terms, and how many terms were asked.

    The newest games are often on no list yet.
    """
    found, asked = {}, 0
    session = uuid4()

    def ask(term):
        return fetch(SEARCH_URL.format(quote(term), session))
    for _, payload in paced(terms, ask, pause, config.SEARCH_DELAY, config.SEARCH_SECONDS, clock):
        asked += 1
        for group in (payload or {}).get("searchResults", []):
            for game in group.get("contents") or []:
                if game.get("isSponsored") or not game.get("rootPlaceId") or not str(game.get("universeId", "")).isdigit():
                    continue
                found.setdefault(str(game["rootPlaceId"]), dict(
                    universe_id=str(game["universeId"]), name=game.get("name", ""),
                    players=game.get("playerCount") or 0, maturity="", up_and_coming=False, source="search"))
    return found, asked


def merge_seen(rows, seen, today, stamp):
    """Update the permanent record from one scan. Returns the maturity label changes."""
    changes = []
    for game_id, game in seen.items():
        row = rows.setdefault(game_id, dict.fromkeys(FIELDS, "") | dict(game_id=game_id, first_chart=today,
                                                                         found_on=game.get("source", "")))
        row["universe_id"] = game["universe_id"] or row["universe_id"]
        row["name"] = game["name"] or row["name"]
        if game["players"] >= config.YOUNG_FLOOR:
            row["last_active"] = today
        if game["up_and_coming"] and not row["first_up_and_coming"]:
            row["first_up_and_coming"] = today
        if game["maturity"] and game["maturity"] != row["maturity"]:
            if row["maturity"]:
                changes.append(dict(timestamp=stamp, game_id=game_id, old=row["maturity"], new=game["maturity"]))
            row["maturity"] = game["maturity"]
    return changes


def watch_list(rows, listed, today):
    """Unlisted games active recently. Order does not matter here: reads rotate by last_read."""
    cutoff = (date.fromisoformat(today) - timedelta(days=config.WATCH_DAYS)).isoformat()
    waiting = [row for game_id, row in rows.items()
               if game_id not in listed and row["universe_id"].isdigit() and row["last_active"] >= cutoff]
    waiting.sort(key=lambda row: (row["last_active"], int(row["game_id"])), reverse=True)
    return waiting[:config.WATCH_MAX]


def read_order(watching, seen):
    """Games to read this run, most in need first.

    A game on a list this run already has a fresh count, so it needs a read only to learn its
    release date. Every other game is read in turn, longest unread first, so none is skipped
    for good when a run ends early.
    """
    undated = [row for row in watching if row["game_id"] in seen and not row["created"]]
    rest = [row for row in watching if row["game_id"] not in seen]
    rest.sort(key=lambda row: (row["last_read"], int(row["game_id"])))
    return undated + rest


def fetch_live(universe_ids, fetch, pause, clock=time.monotonic):
    """Read current games from Roblox. Returns ({universe_id: item}, ids asked, ids answered).

    A failed batch still counts as asked, so the rotation moves past it instead of retrying the
    same games first every run.
    """
    items, asked, answered = {}, [], []

    def read(batch):
        return fetch(GAMES_URL.format(",".join(batch)))
    for batch, payload in paced(list(batches(universe_ids, config.ENRICH_BATCH)), read, pause,
                                config.WATCH_DELAY, config.WATCH_SECONDS, clock):
        asked += batch
        if payload is None:
            continue
        answered += batch
        for item in payload.get("data", []):
            items[str(item["id"])] = item
    return items, asked, answered


def fetch_icons(rows, fetch, pause, clock=time.monotonic):
    """Rolimons supplies icons for listed games, so only unlisted ones need this."""
    missing = [row for row in rows if not row["icon_url"]][:config.ICON_BUDGET]
    by_universe = {row["universe_id"]: row for row in missing}

    def read(batch):
        return fetch(ICON_URL.format(",".join(batch)))
    for _, payload in paced(list(batches(list(by_universe), 100)), read, pause, config.WATCH_DELAY, 30, clock):
        for item in (payload or {}).get("data", []):
            row = by_universe.get(str(item.get("targetId")))
            if row and item.get("state") == "Completed" and item.get("imageUrl"):
                row["icon_url"] = item["imageUrl"]


def read_counts(watching, seen, now, today, fetch, pause, created_dates=None, clock=time.monotonic):
    """Return ({game_id: players} for unlisted games above their floor, (wanted, read)).

    A count comes from a direct read when there is one, otherwise from a list this run. A game
    neither read nor listed this run is left out of this snapshot, and the dashboard keeps
    showing its last reading for a day. last_excluded records when a real reading left a game
    out (under its floor, or unavailable), so the dashboard does not keep showing it.
    """
    young_from = utc_text(now - timedelta(days=config.YOUNG_DAYS))
    created_dates = created_dates or {}
    order = read_order(watching, seen)
    items, asked, answered = fetch_live([row["universe_id"] for row in order], fetch, pause, clock)
    asked, answered = set(asked), set(answered)
    found = {}
    for row in watching:
        item = items.get(row["universe_id"])
        if row["universe_id"] in asked:
            row["last_read"] = utc_text(now)
        if row["universe_id"] in answered and not item:
            row["last_excluded"] = utc_text(now)  # Roblox answered without it: removed or private.
        if item:
            row["name"] = item.get("name") or row["name"]
            row["created"] = item["created"][:19] + "Z" if item.get("created") else row["created"]
            row["visits_at_first"] = row["visits_at_first"] or item.get("visits", "")
            players = item.get("playing") or 0
        elif row["game_id"] in seen:
            players = seen[row["game_id"]]["players"]  # The list's count is close enough for one run.
        else:
            continue
        if players >= config.YOUNG_FLOOR:
            row["last_active"] = today
        created = row["created"] or created_dates.get(row["game_id"], "")
        young = bool(created) and created >= young_from
        if players >= (config.YOUNG_FLOOR if young else config.COLLECT_FLOOR):
            found[row["game_id"]] = players
            row["last_excluded"] = ""
        else:
            row["last_excluded"] = utc_text(now)
    return found, (len(order), len(asked))


def record_coverage(data_dir, today, seen, listed, watching, lists, searched, reads):
    """One row a day showing how much of Roblox's lists Rolimons is missing, and how much was read.

    Only the core lists, read every run, count towards coverage, so the series stays comparable
    whichever rotating lists and searches a run happened to use.
    """
    count = lambda low, high: [game_id for game_id, game in seen.items()
                               if game.get("source") == "core" and low <= game["players"] < high]
    big, middle = count(5_000, float("inf")), count(500, 5_000)
    row = dict(date=today, charted_5k=len(big), missing_5k=sum(game_id not in listed for game_id in big),
               charted_500=len(middle), missing_500=sum(game_id not in listed for game_id in middle),
               watching=len(watching), lists_scanned=lists, searched=searched,
               read_wanted=reads[0], read_done=reads[1])
    path = Path(data_dir) / "coverage.csv"
    rows = [existing for existing in read_csv(path) if existing["date"] != today] + [row]
    atomic_write(path, csv_text(COVERAGE_FIELDS, rows))


def discover(listed, now, data_dir=config.DATA_DIR, fetch=fetch_once, pause=time.sleep, clock=time.monotonic):
    """Scan Roblox and return {game_id: [name, players, icon]} for games Rolimons is missing."""
    data_dir = Path(data_dir)
    stamp, today = utc_text(now), utc_text(now)[:10]
    state = read_state(data_dir)
    lists = scan_plan(state)
    positions, seen, stats = charts.scan(fetch, pause, lists, clock)
    rotated = max(0, stats["attempted"] - len(config.DISCOVERY_SCANS))
    scan_cursor = advance(state.get("scan_cursor", 0), rotated, len(rotating_lists()))
    terms, _ = rotation(list(config.SEARCH_TERMS), state.get("search_cursor", 0), config.SEARCH_PER_RUN)
    searched, asked = search(fetch, pause, terms, clock)
    search_cursor = advance(state.get("search_cursor", 0), asked, len(config.SEARCH_TERMS))
    for game_id, game in searched.items():
        seen.setdefault(game_id, game)  # A list's entry carries chart and label data, so it wins.
    charts.write_positions(now, data_dir, positions)
    path = data_dir / "discovered.csv"
    rows = {row["game_id"]: dict.fromkeys(FIELDS, "") | row for row in read_csv(path)}
    changes = merge_seen(rows, seen, today, stamp)
    for game_id, row in rows.items():
        if game_id in listed and not row["listed"]:
            row["listed"] = today
    watching = watch_list(rows, listed, today)
    created_dates = {row["game_id"]: row["created"] for row in read_csv(data_dir / "details.csv")}
    counts, reads = read_counts(watching, seen, now, today, fetch, pause, created_dates, clock)
    fetch_icons([row for row in watching if row["game_id"] in counts], fetch, pause, clock)
    atomic_write(path, csv_text(FIELDS, [rows[key] for key in sorted(rows, key=int)]))
    atomic_write(data_dir / STATE_FILE, json.dumps(dict(state, scan_cursor=scan_cursor, search_cursor=search_cursor)) + "\n")
    if changes:
        append_rows(data_dir / "maturity_changes.csv", MATURITY_FIELDS, changes)
    if seen:
        record_coverage(data_dir, today, seen, listed, watching, stats["succeeded"], len(searched), reads)
    return {game_id: [rows[game_id]["name"], players, rows[game_id]["icon_url"]] for game_id, players in counts.items()}
