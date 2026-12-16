"""Record what players type into Roblox search, and which of those searches no big game answers.

Roblox's search box suggests the queries players type most. A new game's name appearing there
means players are looking for it by name, often before its player count shows it. A suggestion
whose best game is small is a gap: players want it and nothing big is there yet.

Once a UTC day this saves the suggestions for every letter, digit and a list of game-name
templates to data/search/YYYY-MM-DD.csv, then looks up the best game for suggestions never
looked up before (data/search_matches.csv) and re-checks week-old matches. Both endpoints are
public but undocumented and rate-limited, so each step paces itself, stops at a time budget and
keeps the day's progress in data/search_state.json, so a failing endpoint is not hammered on
every run. Best effort: run() never raises, because losing Roblox search must never stop collection.
"""
import json
import string
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import config
from collect import atomic_write, csv_text, read_csv, utc_text
from enrich import GAMES_URL, batches, fetch_once, paced
from rollup import read_daily

SUGGEST_URL = "https://apis.roblox.com/games-autocomplete/v1/get-suggestion/{}"
SEARCH_URL = "https://apis.roblox.com/search-api/omni-search?searchQuery={}&pageType=all&sessionId={}"
SUGGESTION_FIELDS = ["prefix", "position", "query"]
# created comes from Roblox's game details, asked for right after the match, so a game the
# tracker has never stored still gets an age.
MATCH_FIELDS = ["query", "resolved_at", "universe_id", "root_place_id", "name", "players", "created"]
MATCHES_FILE = "search_matches.csv"
STATE_FILE = "search_state.json"
CREATED_SECONDS = 20  # Time budget for reading release dates of newly matched games.


def prefixes():
    """Every letter and digit, then the templates. Letters show what is popular overall."""
    letters = list(string.ascii_lowercase) + list(string.digits)
    return list(dict.fromkeys(letters + [normalize(text) for text in config.SEARCH_DEMAND_TEMPLATES]))


def normalize(query):
    """One spelling per query, so the same search from two prefixes is looked up once."""
    return " ".join(str(query or "").lower().split())


def suggestion_rows(prefix, payload):
    """Rows for one prefix, in Roblox's order. None when the answer is not the expected shape."""
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        return None
    rows, seen = [], set()
    for entry in payload["entries"]:
        query = normalize(entry.get("searchQuery") if isinstance(entry, dict) else "")
        if query and query not in seen:
            seen.add(query)
            rows.append(dict(prefix=prefix, position=len(rows) + 1, query=query))
    return rows


def ranked_queries(rows):
    """Unique queries, best suggestion rank first; ties keep the prefix order.

    Position 1 under any prefix is what most players see, so it outranks position 2 anywhere.
    """
    order = {prefix: index for index, prefix in enumerate(prefixes())}
    ranked = sorted(rows, key=lambda row: (int(row["position"]), order.get(row["prefix"], len(order))))
    return list(dict.fromkeys(row["query"] for row in ranked))


def load_state(data_dir, day):
    """The day's progress: prefixes answered with nothing, failures per prefix, when suggestions
    last stopped early, and lookups used.

    The suggestion file only holds prefixes that returned something, so without this a prefix
    with no suggestions, or one that always fails, would be asked on every run. Another day's
    state, or a damaged file, starts the day afresh.
    """
    state = dict(date=day, empty=[], failed={}, stopped_at=None, lookups=0)
    try:
        saved = json.loads((Path(data_dir) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if isinstance(saved, dict) and saved.get("date") == day:
        kinds = dict(empty=list, failed=dict, stopped_at=(str, type(None)), lookups=int)
        state.update({key: saved[key] for key, kind in kinds.items() if isinstance(saved.get(key), kind)})
    return state


def save_state(data_dir, state):
    atomic_write(Path(data_dir) / STATE_FILE, json.dumps(state, indent=1, sort_keys=True) + "\n")


def backing_off(state, now):
    """True within SEARCH_BACKOFF_MINUTES of a run that stopped on its time budget or a failure streak."""
    if not state["stopped_at"]:
        return False
    stopped = datetime.fromisoformat(state["stopped_at"].replace("Z", "+00:00"))
    return now - stopped < timedelta(minutes=config.SEARCH_BACKOFF_MINUTES)


def snapshot(now, data_dir, fetch, pause, clock=time.monotonic):
    """Save today's suggestions. Returns (prefixes asked, suggestions saved).

    Each prefix is asked once a UTC day: one in today's file, or answered with no suggestions,
    is done, so a complete day costs nothing and a day cut short is finished by a later run. A
    prefix that failed is asked again on later runs, up to SEARCH_PREFIX_TRIES times a day. A run
    that stops on the time budget or a failure streak makes the next wait SEARCH_BACKOFF_MINUTES,
    so a rate-limited or broken endpoint is tried about once an hour, not on every run.
    """
    stamp = utc_text(now)
    path = Path(data_dir) / "search" / f"{stamp[:10]}.csv"
    rows = read_csv(path)
    state = load_state(data_dir, stamp[:10])
    done = {row["prefix"] for row in rows} | set(state["empty"])
    done |= {prefix for prefix, tries in state["failed"].items() if tries >= config.SEARCH_PREFIX_TRIES}
    todo = [prefix for prefix in prefixes() if prefix not in done]
    if not todo or backing_off(state, now):
        return 0, 0

    def ask(prefix):
        return fetch(SUGGEST_URL.format(quote(prefix, safe="")))
    asked, fresh = 0, []
    try:
        for prefix, payload in paced(todo, ask, pause, config.SEARCH_DEMAND_DELAY, config.SEARCH_DEMAND_SECONDS, clock):
            asked += 1
            found = suggestion_rows(prefix, payload)
            if found is None:
                state["failed"][prefix] = state["failed"].get(prefix, 0) + 1
            elif not found:
                state["empty"].append(prefix)
            fresh += found or []
    finally:
        # Fewer answers than prefixes means the time budget, a failure streak or an error ended it.
        state["stopped_at"] = stamp if asked < len(todo) else None
        save_state(data_dir, state)
    if fresh:
        order = {prefix: index for index, prefix in enumerate(prefixes())}
        merged = sorted(rows + fresh, key=lambda row: (order.get(row["prefix"], len(order)), int(row["position"])))
        atomic_write(path, csv_text(SUGGESTION_FIELDS, merged))
    return asked, len(fresh)


def latest_suggestions(data_dir, today):
    """(date, rows) of the newest suggestion file up to `today`, or (None, [])."""
    paths = sorted(path for path in (Path(data_dir) / "search").glob("*.csv") if path.stem <= today)
    return (paths[-1].stem, read_csv(paths[-1])) if paths else (None, [])


def best_game(payload):
    """The first organic game in a search answer, {} for no game, None for an unexpected shape.

    Sponsored results are paid placement, not what search thinks best matches the query.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("searchResults"), list):
        return None
    for group in payload["searchResults"]:
        for game in (group or {}).get("contents") or []:
            if game.get("isSponsored") or game.get("contentType", "Game") != "Game":
                continue
            if game.get("rootPlaceId") and str(game.get("universeId", "")).isdigit():
                return game
    return {}


def fetch_created(universe_ids, fetch, pause, clock=time.monotonic):
    """Release dates of newly matched games, {universe_id: created}. Missing ones stay blank."""
    created = {}

    def read(batch):
        return fetch(GAMES_URL.format(",".join(batch)))
    for _, payload in paced(list(batches(universe_ids, config.ENRICH_BATCH)), read, pause,
                            config.ENRICH_REQUEST_DELAY, CREATED_SECONDS, clock):
        for item in (payload or {}).get("data", []) if isinstance(payload, dict) else []:
            if item.get("created"):
                created[str(item["id"])] = item["created"][:19] + "Z"
    return created


def is_gap(match):
    """A match whose best game was small, or missing, when it was looked up."""
    players = str(match.get("players") or "0")
    return not match.get("root_place_id") or not players.isdigit() or int(players) < config.SEARCH_GAP_PLAYERS


def resolve(now, data_dir, fetch, pause, clock=time.monotonic):
    """Find the best game for today's suggestions. Returns how many were looked up.

    New queries come first, best ranked first, and a query with no game is recorded too, so it
    is not asked about as new again. Lookups left over re-check matches older than
    SEARCH_REFRESH_DAYS for queries still suggested, gaps first, because a gap closes once a big
    game answers it. Every lookup asked counts against SEARCH_RESOLVE_PER_DAY, failed ones too,
    so a broken endpoint spends the day's quota once, not on every run. A failed lookup records
    nothing, so that query is tried again later.
    """
    data_dir = Path(data_dir)
    stamp = utc_text(now)
    path = data_dir / MATCHES_FILE
    matches = {row["query"]: row for row in read_csv(path)}
    state = load_state(data_dir, stamp[:10])
    # Matches resolved today also count, for a day begun before the state file existed.
    used = max(state["lookups"], sum(row["resolved_at"][:10] == stamp[:10] for row in matches.values()))
    _, rows = latest_suggestions(data_dir, stamp[:10])
    ranked = ranked_queries(rows)
    stale_before = utc_text(now - timedelta(days=config.SEARCH_REFRESH_DAYS))
    stale = [query for query in ranked if query in matches and matches[query]["resolved_at"] < stale_before]
    stale.sort(key=lambda query: not is_gap(matches[query]))  # Stable, so rank order holds within each group.
    todo = ([query for query in ranked if query not in matches] + stale)[:max(0, config.SEARCH_RESOLVE_PER_DAY - used)]
    if not todo:
        return 0
    session = uuid4()
    attempted = set()

    def ask(query):
        attempted.add(query)
        return fetch(SEARCH_URL.format(quote(query, safe=""), session))
    fresh = []
    try:
        for query, payload in paced(todo, ask, pause, config.SEARCH_RESOLVE_DELAY, config.SEARCH_RESOLVE_SECONDS, clock):
            game = best_game(payload)
            if game is None:
                continue
            fresh.append(dict(query=query, resolved_at=stamp, universe_id=str(game.get("universeId") or ""),
                              root_place_id=str(game.get("rootPlaceId") or ""), name=game.get("name") or "",
                              players=game.get("playerCount") or 0, created=""))
    finally:
        state["lookups"] = used + len(attempted)
        save_state(data_dir, state)
    if not fresh:
        return 0
    # A release date never changes, so only games not matched before are asked about.
    known = {row["universe_id"]: row["created"] for row in matches.values() if row["universe_id"] and row["created"]}
    created = fetch_created(list(dict.fromkeys(row["universe_id"] for row in fresh
                                               if row["universe_id"] and row["universe_id"] not in known)),
                            fetch, pause, clock)
    for row in fresh:
        row["created"] = created.get(row["universe_id"]) or known.get(row["universe_id"], "")
        matches[row["query"]] = row
    atomic_write(path, csv_text(MATCH_FIELDS, sorted(matches.values(), key=lambda row: row["query"])))
    return len(fresh)


def run(now, data_dir=config.DATA_DIR, fetch=fetch_once, pause=time.sleep, clock=time.monotonic):
    """Snapshot suggestions, then look up new ones and re-check old ones. Never raises; returns what was done.

    The steps are separate so suggestions saved on an earlier run are still looked up when
    the suggestion endpoint is down.
    """
    counts = dict(asked=0, suggestions=0, resolved=0)
    try:
        counts["asked"], counts["suggestions"] = snapshot(now, data_dir, fetch, pause, clock)
    except Exception as error:  # Deliberately broad: search demand is an extra, never a blocker.
        counts["snapshot_error"] = f"{type(error).__name__}: {error}"
    try:
        counts["resolved"] = resolve(now, data_dir, fetch, pause, clock)
    except Exception as error:  # Deliberately broad, for the same reason.
        counts["resolve_error"] = f"{type(error).__name__}: {error}"
    return counts


def players_now(match, peaks, latest):
    """The best game's players: its tracked peak on the latest day, else the count at lookup.

    The lookup count can be weeks old, so a game the tracker still stores is read from there.
    """
    tracked = peaks.get(match["root_place_id"], {}).get(latest) if latest else None
    return tracked if tracked is not None else int(match["players"] or 0)


def summary(data_dir, today, details, daily=None):
    """The dashboard's "search" block for the newest suggestions up to `today` (YYYY-MM-DD).

    details is {game_id: details.csv row}; daily is rollup.read_daily()'s (dates, peaks), read
    here when not given. new_young lists suggested games created within SEARCH_YOUNG_DAYS, one
    entry per game; gaps lists suggestions whose best game has under SEARCH_GAP_PLAYERS
    players. Both are in suggestion rank order. gap_count is for summary.search_gaps.
    """
    day, rows = latest_suggestions(data_dir, today)
    if day is None:
        return dict(date=None, new_young=[], gaps=[], gap_count=0)
    dates, peaks = daily if daily is not None else read_daily(data_dir)
    latest = max(dates) if dates else None
    matches = {row["query"]: row for row in read_csv(Path(data_dir) / MATCHES_FILE)}
    young_from = (date.fromisoformat(day) - timedelta(days=config.SEARCH_YOUNG_DAYS)).isoformat()
    new_young, gaps, listed = [], [], set()
    for query in ranked_queries(rows):
        match = matches.get(query)
        if not match:
            continue  # Not looked up yet.
        game_id = match["root_place_id"]
        if game_id and game_id not in listed:
            created = ((details.get(game_id) or {}).get("created") or match["created"])[:10]
            if created and created >= young_from:
                listed.add(game_id)
                history = peaks.get(game_id)
                new_young.append(dict(query=query, game_id=game_id, name=match["name"], created=created,
                                      peak=max(history.values()) if history else None))
        players = players_now(match, peaks, latest)
        if players < config.SEARCH_GAP_PLAYERS:
            gaps.append(dict(query=query, best_name=match["name"] or None, best_players=players))
    return dict(date=day, new_young=new_young, gaps=gaps, gap_count=len(gaps))


def main():
    print(f"search demand: {run(datetime.now(timezone.utc))}")


if __name__ == "__main__":
    main()
