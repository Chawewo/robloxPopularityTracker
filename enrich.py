"""Add release dates, genres and engagement from Roblox's public game APIs.

Rolimons supplies only a name, a player count and an icon. Everything that needs a
release date comes from here. This step is best effort: a Roblox outage or rate limit
must never stop player-count collection, so main() reports failures and exits cleanly.
"""
import json
import sys
import time
from http.client import HTTPException
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import config
from collect import append_rows, atomic_write, csv_text, read_csv, utc_text

UNIVERSE_URL = "https://apis.roblox.com/universes/v1/places/{}/universe"
GAMES_URL = "https://games.roblox.com/v1/games?universeIds={}"
VOTES_URL = "https://games.roblox.com/v1/games/votes?universeIds={}"
BADGES_URL = "https://badges.roblox.com/v1/universes/{}/badges?limit=100&sortOrder=Asc"
GROUP_URL = "https://groups.roblox.com/v1/groups/{}"
UNIVERSE_FIELDS = ["game_id", "universe_id"]
DETAIL_FIELDS = ["game_id", "universe_id", "created", "updated", "genre", "subgenre", "creator",
                 "creator_type", "verified", "max_players", "visits", "favorites",
                 "up_votes", "down_votes", "fetched_at", "creator_id"]
UPDATE_FIELDS = ["game_id", "updated"]
BADGE_FIELDS = ["date", "game_id", "badges", "daily_awards"]
GROUP_FIELDS = ["date", "group_id", "members"]
ENGAGEMENT_FIELDS = ["fetched_at", "game_id", "visits", "favorites", "up_votes", "down_votes"]


def fetch_json(url, retries=2, pause=time.sleep):
    request = Request(url, headers={"User-Agent": "RobloxRisingTracker/1.0", "Accept": "application/json"})
    for attempt in range(retries + 1):
        try:
            with urlopen(request, timeout=config.FETCH_TIMEOUT) as response:
                return json.load(response)
        except HTTPError as error:
            # A 4xx other than rate limiting means this id will never resolve.
            if error.code == 404 or error.code == 400:
                return None
            if error.code not in (429, 500, 502, 503, 504) or attempt == retries:
                raise
            retry_after = error.headers.get("Retry-After", "") if error.headers else ""
            pause(min(int(retry_after), config.RATE_LIMIT_WAIT) if retry_after.isdigit() else 2 ** (attempt + 2))
        except (URLError, TimeoutError, HTTPException):
            if attempt == retries:
                raise
            pause(2 ** (attempt + 2))
    return None


def fetch_once(url):
    """One attempt only, for loops that handle rate limits and time budgets themselves."""
    return fetch_json(url, retries=0)


class OutOfTime(Exception):
    """A step's time budget ran out, usually while Roblox was rate-limiting."""


def patient(call, pause, deadline, clock=time.monotonic):
    """Make one request, waiting out rate limits. Any other failure returns None.

    Gives up with OutOfTime at the deadline, or after RATE_LIMIT_TRIES limits in a row, so a
    blocked endpoint costs one step a few minutes at most, never the whole run.
    """
    for _ in range(config.RATE_LIMIT_TRIES + 1):
        if clock() >= deadline:
            raise OutOfTime
        try:
            return call()
        except HTTPError as error:
            if error.code != 429:
                return None
        except (URLError, TimeoutError, ValueError, OSError, HTTPException):
            return None
        wait = min(config.RATE_LIMIT_WAIT, deadline - clock())
        if wait <= 0:
            break
        pause(wait)
    raise OutOfTime


def paced(items, call, pause, delay, seconds, clock=time.monotonic, failure_streak=None):
    """Yield (item, payload) for each item in order, pacing requests, until the budget runs out.

    A payload is None when that one request failed for a reason other than a rate limit. After
    FAILURE_STREAK such failures in a row the endpoint is treated as down for this run.
    """
    deadline = clock() + seconds
    failures, streak = 0, failure_streak or config.FAILURE_STREAK
    for item in items:
        try:
            payload = patient(lambda: call(item), pause, deadline, clock)
        except OutOfTime:
            return
        failures = failures + 1 if payload is None else 0
        yield item, payload
        if failures >= streak:
            return
        pause(delay)


def resolve_universes(place_ids, known, budget, fetch=fetch_once, pause=time.sleep, clock=time.monotonic):
    """Map new place ids to universes. Universe ids never change, so this cache is permanent."""
    found = {}
    todo = [place_id for place_id in place_ids if place_id not in known]

    def ask(place_id):
        return fetch(UNIVERSE_URL.format(place_id))
    # A place that never resolves (deleted, say) answers 404 every time, so failures must not
    # stop the queue behind it; only the time budget and the success budget do.
    for place_id, payload in paced(todo, ask, pause, config.ENRICH_RESOLVE_DELAY, config.RESOLVE_SECONDS, clock,
                                   failure_streak=float("inf")):
        if payload and payload.get("universeId"):
            found[place_id] = str(payload["universeId"])
            if len(found) >= budget:
                break
    return found


def batches(values, size):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def fetch_details(universe_ids, fetch=fetch_once, pause=time.sleep, clock=time.monotonic):
    """Return (details, votes, unavailable universe ids), keeping whatever arrived in time.

    Roblox answers a deleted or private game with a placeholder that has no id, so a universe
    asked about but missing from a good answer is unavailable, and is not asked about again.
    """
    details, votes, unavailable = {}, {}, set()

    def read(batch):
        return fetch(GAMES_URL.format(",".join(batch)))
    for batch, payload in paced(list(batches(universe_ids, config.ENRICH_BATCH)), read, pause,
                                config.ENRICH_REQUEST_DELAY, config.ENRICH_SECONDS, clock):
        if payload is None:
            continue
        for item in payload.get("data", []):
            details[str(item["id"])] = item
        unavailable.update(universe for universe in batch if universe not in details)
        try:
            for item in (fetch(VOTES_URL.format(",".join(batch))) or {}).get("data", []):
                votes[str(item["id"])] = item
        except (HTTPError, URLError, TimeoutError, ValueError, OSError, HTTPException):
            pass  # Likes are a nice extra; the release date is what matters.
    return details, votes, unavailable


def detail_row(game_id, universe_id, item, vote, stamp):
    creator = item.get("creator") or {}
    stamp_of = lambda key: item[key][:19] + "Z" if item.get(key) else ""
    return dict(game_id=game_id, universe_id=universe_id, created=stamp_of("created"),
        updated=stamp_of("updated"), genre=item.get("genre_l1") or item.get("genre") or "",
        subgenre=item.get("genre_l2") or "", creator=creator.get("name", ""),
        creator_type=creator.get("type", ""), verified=int(bool(creator.get("hasVerifiedBadge"))),
        max_players=item.get("maxPlayers", ""), visits=item.get("visits", ""),
        favorites=item.get("favoritedCount", ""), up_votes=(vote or {}).get("upVotes", ""),
        down_votes=(vote or {}).get("downVotes", ""), fetched_at=stamp, creator_id=creator.get("id", ""))


def current_game_ids(data_dir):
    """Games in the newest completed snapshot, read from the end of the latest partition."""
    snapshots = sorted((Path(data_dir) / "snapshots").glob("*.csv"), key=lambda p: (p.stem[:7], p.stem))
    manifest = read_csv(Path(data_dir) / "collections.csv")
    if not snapshots or not manifest:
        return []
    latest = max(row["timestamp"] for row in manifest)
    for path in reversed(snapshots):
        ids = [row["game_id"] for row in read_csv(path) if row["timestamp"] == latest]
        if ids:
            return ids
    return []


def enrich(now, data_dir=config.DATA_DIR, fetch=fetch_once, pause=time.sleep):
    data_dir = Path(data_dir)
    stamp = utc_text(now)
    metadata = read_csv(data_dir / "games.csv")
    universes = {row["game_id"]: row["universe_id"] for row in read_csv(data_dir / "universes.csv")}
    details = {row["game_id"]: row for row in read_csv(data_dir / "details.csv")}
    current = current_game_ids(data_dir)
    # Roblox's lists also reveal universe ids, which saves rate-limited lookups for those games.
    known_before = len(universes)
    universes.update({row["game_id"]: row["universe_id"] for row in read_csv(data_dir / "discovered.csv")
                      if row["universe_id"] and row["game_id"] not in universes})
    charted = len(universes) - known_before
    # Newest place ids first within listed games: a new riser needs its release date most urgently.
    # Small games come last, largest first: a release date is what makes them worth storing.
    order = (sorted(current, key=int, reverse=True) + [row["game_id"] for row in metadata]
             + [row["game_id"] for row in read_csv(data_dir / "below_floor.csv")])
    found = resolve_universes(list(dict.fromkeys(order)), universes, config.ENRICH_RESOLVE_BUDGET, fetch, pause)
    if found or charted:
        universes.update(found)
        atomic_write(data_dir / "universes.csv", csv_text(UNIVERSE_FIELDS,
            [dict(game_id=key, universe_id=universes[key]) for key in sorted(universes, key=int)]))
    # New games first, listed ones before the rest: a release date is what puts a game on the
    # New & trending view. Then refreshes, oldest first, a slice per run.
    listed_now = set(current)
    wanted = sorted((key for key in universes if key not in details), key=lambda key: (key not in listed_now, -int(key)))
    # Roblox briefly reports a game as unavailable while it is private or under review, so
    # those are asked about again once a day rather than given up on.
    retry_from = utc_text(now - timedelta(hours=config.PLACEHOLDER_RETRY_HOURS))
    wanted += [key for key in universes if key in details and not details[key]["created"] and details[key]["fetched_at"] < retry_from]
    stale_from = utc_text(now - timedelta(hours=config.ENRICH_REFRESH_HOURS))
    due = sorted((key for key in current if key in universes and key in details and details[key]["fetched_at"] < stale_from),
                 key=lambda key: details[key]["fetched_at"])
    wanted = list(dict.fromkeys(wanted + due[:config.ENRICH_REFRESH_PER_RUN]))
    if not wanted:
        return dict(resolved=len(found) + charted, refreshed=0)
    items, votes, unavailable = fetch_details([universes[key] for key in wanted], fetch, pause)
    written, updates = [], []
    for key in wanted:
        universe = universes[key]
        if universe in unavailable and not details.get(key, {}).get("created"):
            details[key] = dict.fromkeys(DETAIL_FIELDS, "") | dict(game_id=key, universe_id=universe, fetched_at=stamp)
            written.append(details[key])
        if universe in items:
            previous = details.get(key, {}).get("updated")
            details[key] = detail_row(key, universe, items[universe], votes.get(universe), stamp)
            written.append(details[key])
            if previous and previous != details[key]["updated"]:
                updates.append(dict(game_id=key, updated=details[key]["updated"]))
    if written:
        atomic_write(data_dir / "details.csv", csv_text(DETAIL_FIELDS,
            [details[key] for key in sorted(details, key=int)]))
    if updates:
        append_rows(data_dir / "updates.csv", UPDATE_FIELDS, updates)
    if written:
        append_engagement(written, stamp, data_dir)
    return dict(resolved=len(found) + charted, refreshed=len(written))


def sampled_today(path, key, today):
    return {row[key] for row in read_csv(path) if row["date"] == today}


def sample_badges(now, data_dir=config.DATA_DIR, fetch=fetch_once, pause=time.sleep):
    """Daily awards of a game's most-earned badge, a rough count of new players.

    Many games award a badge on first join, so that badge's daily count tracks arrivals. It is
    a proxy: a game without one reports its next most common badge. Sampled once a day per
    game, newest games first, spread across runs to stay inside the rate limit.
    """
    data_dir = Path(data_dir)
    today = utc_text(now)[:10]
    path = data_dir / "badges" / f"{today[:7]}.csv"
    done = sampled_today(path, "game_id", today)
    universes = {row["game_id"]: row["universe_id"] for row in read_csv(data_dir / "universes.csv")}
    queue = [key for key in sorted(current_game_ids(data_dir), key=int, reverse=True)
             if key in universes and key not in done][:config.ENRICH_BADGE_BUDGET]
    rows = []
    deadline = time.monotonic() + config.BADGE_SECONDS
    for game_id in queue:
        if time.monotonic() > deadline:
            break  # The rest are sampled on a later run today.
        try:
            payload = fetch(BADGES_URL.format(universes[game_id]))
        except HTTPError as error:
            if error.code == 429:
                break
            raise
        badges = (payload or {}).get("data", [])
        awards = [badge.get("statistics", {}).get("pastDayAwardedCount", 0) for badge in badges]
        rows.append(dict(date=today, game_id=game_id, badges=len(badges), daily_awards=max(awards, default=0)))
        pause(config.ENRICH_BADGE_DELAY)
    if rows:
        append_rows(path, BADGE_FIELDS, rows)
    return len(rows)


def sample_groups(now, data_dir=config.DATA_DIR, fetch=fetch_once):
    """Member counts for the groups behind listed games, a measure of community growth."""
    data_dir = Path(data_dir)
    today = utc_text(now)[:10]
    path = data_dir / "groups" / f"{today[:7]}.csv"
    done = sampled_today(path, "group_id", today)
    listed = set(current_game_ids(data_dir))
    groups = dict.fromkeys(row["creator_id"] for row in read_csv(data_dir / "details.csv")
                           if row.get("creator_type") == "Group" and row.get("creator_id") and row["game_id"] in listed)
    queue = sorted(set(groups) - done, key=int, reverse=True)[:config.ENRICH_GROUP_BUDGET]
    rows = []
    deadline = time.monotonic() + config.GROUP_SECONDS
    for group_id in queue:
        if time.monotonic() > deadline:
            break
        try:
            payload = fetch(GROUP_URL.format(group_id))
        except HTTPError as error:
            if error.code == 429:
                break
            raise
        if payload and "memberCount" in payload:
            rows.append(dict(date=today, group_id=group_id, members=payload["memberCount"]))
    if rows:
        append_rows(path, GROUP_FIELDS, rows)
    return len(rows)


def append_engagement(rows, stamp, data_dir):
    """Keep a small, permanent visits/favorites/likes history. Only currently listed games matter."""
    path = Path(data_dir) / "engagement" / f"{stamp[:7]}.csv"
    existing = read_csv(path)
    # One sample per game per UTC day is enough for velocity and keeps the file small.
    sampled = {row["game_id"] for row in existing if row["fetched_at"][:10] == stamp[:10]}
    fresh = [{field: row[field] if field != "fetched_at" else stamp for field in ENGAGEMENT_FIELDS}
             for row in rows if row["visits"] != "" and row["game_id"] not in sampled]
    if fresh:
        atomic_write(path, csv_text(ENGAGEMENT_FIELDS, existing + fresh))


def main():
    now = datetime.now(timezone.utc)
    # Separate steps: losing one source should not cost the others.
    import search_demand  # It uses this module's request helpers, so it is imported here.
    for name, step in (("enrich", enrich), ("badges", sample_badges), ("groups", sample_groups),
                       ("search", search_demand.run)):
        try:
            print(f"{name}: {step(now)}")
        except Exception as error:  # Deliberately broad: enrichment must not fail the collection run.
            print(f"{name} skipped: {type(error).__name__}: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
