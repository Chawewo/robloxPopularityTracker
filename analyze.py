"""Compare real observations around each target time; never impute missing counts."""
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import csv
import json
from pathlib import Path

import backtest
import charts
import clones
import config
import picks
import search_demand
import trends
from collect import atomic_write, read_csv, utc_text
from rollup import LEGACY_FLOOR, read_daily, read_floors, read_late_games
from signals import fill_unseen, level, market_index, score, step_up


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def compare(points, latest, hours):
    target = latest - timedelta(hours=hours)
    times = [point[0] for point in points]
    index = bisect_left(times, target)
    candidates = [points[i] for i in (index - 1, index) if 0 <= i < len(points)
                  and points[i][0] < latest]
    if not candidates:
        return None
    match = min(candidates, key=lambda point: (abs(point[0] - target), point[0]))
    if abs(match[0] - target) > timedelta(minutes=config.WINDOW_TOLERANCE_MINUTES.get(hours, config.TOLERANCE_MINUTES)):
        return None
    return match


def describe(detail, latest):
    """Release and engagement facts from Roblox. Everything is None until a game is enriched."""
    fields = dict(created=None, updated=None, age_days=None, updated_days=None, genre=None,
                  subgenre=None, creator=None, verified=False, visits=None, favorites=None, like_pct=None)
    if not detail or not detail.get("created"):
        return fields
    number = lambda key: int(detail[key]) if detail.get(key) else None
    up, down = number("up_votes"), number("down_votes")
    days_since = lambda stamp: max(0, (latest - parse_time(stamp)).days) if stamp else None
    return dict(fields, created=detail["created"], updated=detail["updated"] or None,
        age_days=days_since(detail["created"]), updated_days=days_since(detail["updated"]),
        genre=detail["genre"] or None, subgenre=detail["subgenre"] or None,
        creator=detail["creator"] or None, verified=detail["verified"] == "1",
        visits=number("visits"), favorites=number("favorites"),
        like_pct=round(up / (up + down) * 100, 1) if up is not None and down is not None and up + down else None)


def engagement_samples(data_dir, latest):
    """Each game's daily visits/favorites/likes samples from the past week, oldest first."""
    cutoff = utc_text(latest - timedelta(days=8))
    samples = defaultdict(list)
    for path in sorted((Path(data_dir) / "engagement").glob("*.csv"))[-2:]:
        for row in read_csv(path):
            if row["fetched_at"] >= cutoff and row["visits"]:
                samples[row["game_id"]].append(row)
    for rows in samples.values():
        rows.sort(key=lambda row: row["fetched_at"])
    return samples


def engagement_rates(samples):
    """Visits and favorites per day from the first and last sample in the past week."""
    rates = {}
    for game_id, rows in samples.items():
        first, last = rows[0], rows[-1]
        days = (parse_time(last["fetched_at"]) - parse_time(first["fetched_at"])).total_seconds() / 86400
        if days >= 0.5:
            rates[game_id] = dict(
                visits_per_day=round((int(last["visits"]) - int(first["visits"])) / days),
                favorites_per_day=round((int(last["favorites"] or 0) - int(first["favorites"] or 0)) / days),
                visits_accel_pct=visits_acceleration(rows), like_change=like_change(first, last))
    return rates


def minutes_per_visit(rows, readings):
    """Average minutes a visit lasts: player-minutes divided by visits over the same stretch of time.

    Little's law. Both sides must cover the same hours: a week's average player count set against
    a day's visits nearly doubled the figure for a game that was growing fast.
    """
    slack = timedelta(hours=1)
    if not readings:
        return None
    seen_from, seen_to = readings[0][0] - slack, readings[-1][0] + slack
    visits = [(stamp, int(row["visits"])) for stamp, row in ((parse_time(row["fetched_at"]), row) for row in rows)
              if seen_from <= stamp <= seen_to]
    if len(visits) < 2:
        return None
    (start, before), (end, after) = visits[0], visits[-1]
    inside = [(stamp, players) for stamp, players in readings if start <= stamp <= end]
    if after <= before or end - start < timedelta(hours=12) or len(inside) < config.PLAY_TIME_MIN_READINGS:
        return None
    covered = (inside[-1][0] - inside[0][0]).total_seconds()
    if covered < (end - start).total_seconds() * 0.75:
        return None
    # Weighted by time, so an hour with many readings counts no more than an hour with few.
    area = sum((left + right) / 2 * (later - earlier).total_seconds()
               for (earlier, left), (later, right) in zip(inside, inside[1:]))
    minutes = area / covered * (end - start).total_seconds() / 60 / (after - before)
    return round(minutes, 1) if minutes <= config.PLAY_TIME_MAX_MINUTES else None


def visits_acceleration(rows):
    """Percentage change in visits per day between the older and newer half of the samples."""
    if len(rows) < 3:
        return None
    middle = rows[len(rows) // 2]
    rate = lambda start, end: (int(end["visits"]) - int(start["visits"])) / max(
        (parse_time(end["fetched_at"]) - parse_time(start["fetched_at"])).total_seconds(), 1)
    early, late = rate(rows[0], middle), rate(middle, rows[-1])
    return round((late - early) / early * 100, 1) if early > 0 else None


def like_change(first, last):
    """Change in like percentage across the samples, in percentage points."""
    def share(row):
        up, down = int(row["up_votes"] or 0), int(row["down_votes"] or 0)
        return up / (up + down) * 100 if up + down else None
    before, after = share(first), share(last)
    return round(after - before, 2) if before is not None and after is not None else None


def daily_change(data_dir, folder, key, value, latest):
    """Latest value and its change over the past week from a dated daily sample file."""
    cutoff = utc_text(latest - timedelta(days=8))[:10]
    history = defaultdict(list)
    for path in sorted((Path(data_dir) / folder).glob("*.csv"))[-2:]:
        for row in read_csv(path):
            if row["date"] >= cutoff and row[value]:
                history[row[key]].append((row["date"], int(row[value])))
    result = {}
    for item, samples in history.items():
        samples.sort()
        now, before = samples[-1][1], samples[0][1]
        spread = samples[-1][0] > samples[0][0] and before > 0
        result[item] = (now, round((now - before) / before * 100, 1) if spread else None)
    return result


def recent_updates(data_dir, latest):
    """How many times each game was published in the past 30 days."""
    cutoff = utc_text(latest - timedelta(days=30))
    counts = defaultdict(int)
    for row in read_csv(Path(data_dir) / "updates.csv"):
        if row["updated"] >= cutoff:
            counts[row["game_id"]] += 1
    return counts


def chart_positions(data_dir):
    """Current chart ranks, plus how long each game has been on Up-and-Coming.

    A day's file keeps every game charted at any point that day, so current ranks come only
    from the newest scan in it, and a game that has left a chart drops off.
    """
    days = charts.read_recent(data_dir, 8)
    ranks, rising = defaultdict(dict), defaultdict(set)
    # Per chart, so a scan cut short by a rate limit leaves the charts it missed as they were.
    newest = defaultdict(str)
    for row in days[-1][1] if days else []:
        newest[row["chart"]] = max(newest[row["chart"]], row.get("last_seen") or "")
    for position, (date, rows) in enumerate(days):
        for row in rows:
            if position == len(days) - 1 and (row.get("last_seen") or "") == newest[row["chart"]]:
                ranks[row["game_id"]][row["chart"]] = int(row["last_rank"])
            if row["chart"] == "up-and-coming":
                rising[row["game_id"]].add(date)
    return ranks, rising, len(days)


def public_window(row, first_seen):
    """What we can say about when a game went public, as (earliest, latest) dates.

    Roblox publishes only Created and Updated. The first sighting anywhere is the latest it
    can have gone public. Roblox says Up-and-Coming covers games published in the past 28 days,
    which gives an earliest date when a game appears there.
    """
    sightings = [value[:10] for value in (first_seen, row.get("first_chart")) if value]
    latest = min(sightings) if sightings else None
    first_up = row.get("first_up_and_coming")
    earliest = (parse_time(first_up + "T00:00:00Z") - timedelta(days=config.UP_AND_COMING_DAYS)).date().isoformat() if first_up else None
    return earliest, latest


def launch_estimate(found, first_seen=None):
    """The first day on Up-and-Coming, when that is fair evidence of a launch, else None.

    Roblox limits Up-and-Coming to games published in the past 28 days. It counts only when that
    was the first time the game was seen anywhere: a game the tracker already knew was public
    before it reached the chart. A game first seen on a list added when scanning widened may
    have been there for weeks, so its sighting counts only once every list has been read.
    """
    first_up = found.get("first_up_and_coming")
    if not first_up:
        return None
    earlier = [value[:10] for value in (found.get("first_chart"), first_seen) if value]
    if earlier and min(earlier) < first_up:
        return None
    settled = config.SCAN_SETTLED if found.get("found_on", "") in ("", "core") else config.WIDE_SCAN_SETTLED
    return first_up if first_up >= settled else None


def launch_days(age_days, found, latest, first_seen=None):
    """Best estimate of days since a game went public: Created, or a later launch on Up-and-Coming.

    Up-and-Coming only says a game went public at most 28 days before it appeared there. A game
    created inside that span may have gone public any day since, so its created date is the
    better guess; the sighting only replaces Created for a game made well before it.
    """
    launched = launch_estimate(found, first_seen)
    if launched:
        since = max(0, (latest.date() - datetime.fromisoformat(launched).date()).days)
        if age_days is None or age_days > since + config.UP_AND_COMING_DAYS:
            return since
    return age_days


def is_frozen(daily_peaks, current):
    """True when the count has not moved for FROZEN_DAYS days, which real games never do."""
    recent = daily_peaks[-config.FROZEN_DAYS:]
    return len(recent) == config.FROZEN_DAYS and None not in recent and len(set(recent)) == 1 and recent[0] == current


def read_model(data_dir):
    """The shadow model's latest chances, as ({game_id: row}, date). Empty until it has run."""
    rows = read_csv(Path(data_dir) / "model" / "latest.csv")
    return {row["game_id"]: row for row in rows}, rows[0]["date"] if rows else None


def since_update(peaks, dates, updated, floors):
    """Percentage change since the day before a game's latest update, within 30 days."""
    day = updated[:10] if updated else None
    if day not in dates or dates.index(day) == 0:
        return None
    before = level(peaks, dates.index(day) - 1, floors=floors)
    return round((level(peaks, len(peaks) - 1, floors=floors) - before) / before * 100, 1)


def build(data_dir=config.DATA_DIR, now=None):
    """Return the leaderboard and the daily-peak history that dashboard period filters read."""
    now = now or datetime.now(timezone.utc)
    data_dir = Path(data_dir)
    manifest = read_csv(data_dir / "collections.csv")
    complete = {parse_time(row["timestamp"]): int(row["games"]) for row in manifest}
    current_floor = int(manifest[-1].get("floor") or LEGACY_FLOOR) if manifest else config.COLLECT_FLOOR
    # Lowering the floor reveals many old games at once; they are not new games.
    floor_lowered_at = None
    for earlier, later in zip(manifest, manifest[1:]):
        if int(later.get("floor") or LEGACY_FLOOR) < int(earlier.get("floor") or LEGACY_FLOOR):
            floor_lowered_at = later["timestamp"]
    # The same goes for the first run that reads Roblox's own lists.
    discovery_began_at = next((row["timestamp"] for row in manifest if int(row.get("discovered") or 0) > 0), None)
    latest = max(complete) if complete else None
    earliest = min(complete) if complete else None
    previous_snapshot = sorted(complete)[-2] if len(complete) >= 2 else None
    cutoff = latest - timedelta(hours=max(config.WINDOWS), minutes=max(config.WINDOW_TOLERANCE_MINUTES.values())) if latest else now
    if previous_snapshot:
        cutoff = min(cutoff, previous_snapshot)
    cutoff_text = utc_text(cutoff)
    recent = {stamp: count for stamp, count in complete.items() if stamp >= cutoff}
    metadata = {row["game_id"]: row for row in read_csv(data_dir / "games.csv")}
    points = defaultdict(dict)
    snapshot_counts = defaultdict(int)
    for path in sorted((data_dir / "snapshots").glob("*.csv")):
        if path.stem[:7] < cutoff_text[:7]:
            continue
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                if row["timestamp"] < cutoff_text:
                    continue
                timestamp = parse_time(row["timestamp"])
                if timestamp in recent:
                    points[row["game_id"]][timestamp] = int(row["players"])
    for history in points.values():
        for timestamp in history:
            snapshot_counts[timestamp] += 1
    if any(snapshot_counts[stamp] != count for stamp, count in recent.items()):
        raise ValueError("Snapshot rows do not match the completed collection manifest")
    details = {row["game_id"]: row for row in read_csv(data_dir / "details.csv")}
    engagement = engagement_samples(data_dir, latest) if latest else {}
    rates = engagement_rates(engagement)
    dates, daily = read_daily(data_dir)
    floors = read_floors(data_dir) + [current_floor]
    new_players = daily_change(data_dir, "badges", "game_id", "daily_awards", latest) if latest else {}
    group_sizes = daily_change(data_dir, "groups", "group_id", "members", latest) if latest else {}
    update_counts = recent_updates(data_dir, latest) if latest else {}
    chart_ranks, up_and_coming, chart_days = chart_positions(data_dir)
    discovered = {row["game_id"]: row for row in read_csv(data_dir / "discovered.csv")}
    model, model_date = read_model(data_dir)
    coverage_log = read_csv(data_dir / "coverage.csv")
    # The final entry is a rolling 24h peak, so a riser shows up before its day has closed.
    rolling = {game_id: max((count for stamp, count in history.items() if stamp > latest - timedelta(hours=24)),
                            default=None) for game_id, history in points.items()} if latest else {}
    series = {game_id: [daily.get(game_id, {}).get(date) for date in dates] + [rolling.get(game_id)]
              for game_id in set(daily) | set(points)}
    market = market_index(list(series.values()), len(dates) + 1)
    final = len(dates)
    late_games = read_late_games(data_dir)
    # Published history keeps real gaps; only the scoring treats a late find's early days as flat.
    scored = {game_id: fill_unseen(peaks) if game_id in late_games else peaks for game_id, peaks in series.items()}
    family_input = []
    for game_id, peaks in scored.items():
        created = details.get(game_id, {}).get("created")
        if created and game_id in metadata and latest and any(value is not None for value in peaks):
            family_input.append(dict(game_id=game_id, name=metadata[game_id]["name"],
                age_days=max(0, (latest - parse_time(created)).days), creator=details[game_id].get("creator"),
                level=level(peaks, final, floors=floors), level_before=level(peaks, max(final - 7, 0), floors=floors)))
    families, family_of = clones.find_families(family_input)
    number = lambda row, key: float(row[key]) if row and row.get(key) else None
    family_games = {game["game_id"]: game for game in family_input}
    rows = []
    for game_id, history in points.items():
        # Rolimons lists every game, so a listed game missing from a run fell under the floor.
        # A game only Roblox reports can be missing because its read was rate-limited, so it
        # stays listed for a day with its last reading, marked as older, instead of vanishing.
        found = discovered.get(game_id, {})
        unlisted = bool(found) and not found.get("listed")
        seen_at = max(history)
        if seen_at != latest and (not unlisted or seen_at <= latest - timedelta(hours=config.LISTED_HOURS)
                                  or not found.get("last_read")
                                  or (found.get("last_excluded") or "") > utc_text(seen_at)):
            continue  # Gone for a day, never read under the current rules, or a later reading left it out.
        in_latest = seen_at == latest
        current = history[seen_at]
        previous_players = history.get(previous_snapshot) if in_latest else None
        since_last = (dict(delta=current - previous_players,
            pct=round((current - previous_players) / max(previous_players, 1) * 100, 2),
            baseline_players=previous_players, baseline_at=utc_text(previous_snapshot),
            elapsed_minutes=round((latest - previous_snapshot).total_seconds() / 60, 2))
            if previous_players is not None else None)
        ordered = sorted(history.items())
        windows = {}
        for hours in config.WINDOWS:
            previous = compare(ordered, latest, hours) if in_latest else None
            windows[str(hours)] = (dict(delta=current - previous[1],
                pct=round((current - previous[1]) / max(previous[1], 1) * 100, 2),
                baseline_players=previous[1], baseline_at=utc_text(previous[0]),
                elapsed_hours=round((latest - previous[0]).total_seconds() / 3600, 2),
                approximate=abs((latest - previous[0]).total_seconds() / 60 - hours * 60) > config.TOLERANCE_MINUTES)
                if previous else None)
            if previous:
                samples = [count for stamp, count in ordered if previous[0] <= stamp <= latest]
                peak = max(samples)
                windows[str(hours)].update(observed_peak=peak,
                    below_peak_pct=round((peak - current) / max(peak, 1) * 100, 2),
                    observation_count=len(samples))
        meta = metadata[game_id]
        cutoff = latest - timedelta(hours=24)
        first_seen = parse_time(meta["first_seen"])
        # A real crossing, not a game dipping under the floor overnight: it spent the prior week below it.
        crossed = (in_latest and current >= config.MIN_PLAYERS
                   and any(cutoff <= stamp < latest and value < config.MIN_PLAYERS for stamp, value in ordered)
                   and all(value < config.MIN_PLAYERS for stamp, value in ordered if stamp < cutoff))
        observed_new = (cutoff <= first_seen <= latest and current >= current_floor
                        and meta["first_seen"] not in (floor_lowered_at, discovery_began_at))
        # Preserve the short-term sustained signal independently of longer lookbacks.
        available = [windows[str(h)] for h in (1, 6, 24) if windows.get(str(h)) is not None]
        peaks = scored[game_id]
        record = max(value for value in peaks if value is not None)
        rate = rates.get(game_id)
        described = describe(details.get(game_id), latest)
        creator_id = details.get(game_id, {}).get("creator_id")
        public_from, public_by = public_window(found, meta["first_seen"])
        described_age = described["age_days"]
        chance = model.get(game_id)
        rows.append(dict(game_id=game_id, name=meta["name"], icon_url=meta["icon_url"],
            players=current, windows=windows, since_last=since_last, first_seen=meta["first_seen"],
            new_entrant=observed_new or crossed, crossed_floor=crossed,
            sustained=bool(available) and all(window["delta"] > 0 for window in available),
            available_windows=len(available), traction=current >= config.MIN_PLAYERS,
            peak_24h=rolling[game_id], tracked_peak=record,
            below_tracked_peak_pct=round((record - current) / record * 100, 1),
            tracked_days=(latest - first_seen).days, minutes_per_visit=minutes_per_visit(engagement.get(game_id, ()), ordered),
            **described, **(rate or dict(visits_per_day=None, favorites_per_day=None, visits_accel_pct=None, like_change=None)),
            favorites_per_1k=round(described["favorites"] / described["visits"] * 1000, 2) if described["visits"] and described["favorites"] is not None else None,
            new_players=new_players.get(game_id, (None, None))[0], new_players_change_pct=new_players.get(game_id, (None, None))[1],
            group_members=group_sizes.get(creator_id, (None, None))[0], group_change_pct=group_sizes.get(creator_id, (None, None))[1],
            updates_30d=update_counts.get(game_id, 0), since_update_pct=since_update(peaks, dates, described["updated"], floors),
            charts=chart_ranks.get(game_id, {}), up_and_coming_days=len(up_and_coming.get(game_id, ())),
            family=family_of.get(game_id), family_role=clones.role(family_games[game_id], families[family_of[game_id]]) if game_id in family_of else None,
            unlisted=unlisted, first_chart=found.get("first_chart") or None,
            known_from=meta["first_seen"][:10] if game_id in late_games else None,
            first_up_and_coming=found.get("first_up_and_coming") or None, maturity=found.get("maturity") or None,
            visits_at_first=int(found["visits_at_first"]) if found.get("visits_at_first") else None,
            public_from=public_from, public_by=public_by, step_up=step_up(peaks, len(peaks) - 1),
            launch_days=launch_days(described_age, found, latest, meta["first_seen"]),
            launch_estimated=launch_estimate(found, meta["first_seen"]) is not None and (described_age is None or launch_days(described_age, found, latest, meta["first_seen"]) < described_age),
            in_latest=in_latest, last_seen_at=utc_text(seen_at), frozen=is_frozen(series[game_id][:-1], current),
            chance_double=number(chance, "double"), chance_triple=number(chance, "triple"),
            **score(peaks, len(peaks) - 1, market, floors)))
    rows.sort(key=lambda row: (-row["players"], row["game_id"]))
    coverage = {}
    for hours in config.WINDOWS:
        available = sum(row['windows'][str(hours)] is not None for row in rows)
        elapsed = (latest - earliest).total_seconds() / 3600 if latest else 0
        coverage[str(hours)] = dict(available=available,
            reason='available' if available else 'not_enough_history' if elapsed < hours else 'collection_gap')
    result = dict(generated_at=utc_text(now), latest_snapshot=utc_text(latest) if latest else None,
        previous_snapshot=utc_text(previous_snapshot) if previous_snapshot else None,
        last_interval_minutes=round((latest - previous_snapshot).total_seconds() / 60, 2) if previous_snapshot else None,
        history_hours=round((latest - earliest).total_seconds() / 3600, 2) if latest else 0,
        snapshot_count=len(complete), eligible_count=sum(row["traction"] for row in rows), min_players=config.MIN_PLAYERS,
        families=sorted(families.values(), key=lambda family: (-family["recent"], family["phrase"])),
        chart_days=chart_days, total_players=int(manifest[-1].get("total_players") or 0) if manifest else 0,
        coverage=coverage_log[-1] if coverage_log else None, model_date=model_date,
        young_floor=config.YOUNG_FLOOR, unlisted_count=sum(row["unlisted"] for row in rows),
        window_coverage=coverage,
        collect_floor=current_floor, top_n=config.TOP_N,
        tolerance_minutes=config.TOLERANCE_MINUTES, stale_minutes=config.STALE_MINUTES,
        details_as_of=max((row["fetched_at"] for row in details.values()), default=None),
        games=rows)
    keep = config.PUBLISHED_HISTORY_DAYS
    history = dict(dates=dates[-keep:], floor=current_floor, floors=floors[-keep - 1:],
        latest_snapshot=result["latest_snapshot"],
        market=[round(value, 4) for value in market[-keep - 1:]],
        games={row["game_id"]: series[row["game_id"]][-keep - 1:] for row in rows})
    return result, history


def analyze(data_dir=config.DATA_DIR, now=None):
    return build(data_dir, now)[0]


def refresh_backtest():
    """Backtests only change when a day completes, so this runs daily, not every 15 minutes."""
    index = read_csv(config.DATA_DIR / "daily_index.csv")
    try:
        through = json.loads(config.BACKTEST_OUTPUT.read_text(encoding="utf-8")).get("through")
    except (OSError, ValueError):
        through = None
    if index and index[-1]["date"] != through:
        atomic_write(config.BACKTEST_OUTPUT, json.dumps(backtest.run(), separators=(",", ":")) + "\n")


def trend_report(now=None):
    """The Trends tab: keyword scoreboard, trend alerts and search demand.

    Best effort: a fault here must never stop the watchlist from publishing.
    """
    now = now or datetime.now(timezone.utc)
    report = trends.build(config.DATA_DIR, now)
    details = {row["game_id"]: row for row in read_csv(config.DATA_DIR / "details.csv")}
    search = search_demand.summary(config.DATA_DIR, utc_text(now)[:10], details)
    report["summary"]["search_gaps"] = search.pop("gap_count")
    return dict(generated_at=utc_text(now), **report, search=search)


def main():
    result, history = build()
    atomic_write(config.OUTPUT, json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n")
    atomic_write(config.HISTORY_OUTPUT, json.dumps(history, separators=(",", ":")) + "\n")
    # Open dashboards poll this tiny file and download the large ones only when it changes.
    atomic_write(config.STATUS_OUTPUT, json.dumps(dict(latest_snapshot=result["latest_snapshot"])) + "\n")
    refresh_backtest()
    try:
        atomic_write(config.TRENDS_OUTPUT, json.dumps(trend_report(), ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception as error:  # Deliberately broad, as in enrich.py.
        print(f"trends skipped: {type(error).__name__}: {error}")
    try:
        report = picks.build(config.DATA_DIR, datetime.now(timezone.utc), result["games"])
        atomic_write(config.PICKS_OUTPUT, json.dumps(report, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception as error:  # Deliberately broad: the Early picks tab must never stop the watchlist.
        print(f"picks skipped: {type(error).__name__}: {error}")
    print(f"Analyzed {result['eligible_count']} eligible games; {result['history_hours']}h history")


if __name__ == "__main__":
    main()
