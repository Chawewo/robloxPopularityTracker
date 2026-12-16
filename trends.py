"""Which title words and templates are winning among newly arrived games.

Roblox trends spread through titles: one hit, then a wave of games copying its wording. This
follows each keyword among new arrivals: how many games launch with it, how many of those
become hits against what an average new game managed that week, and whether its games start
bigger or keep growing. It also raises an alert when a young game with a keyword takes off
while several creators are already copying it, the rule that warned earliest in the backtest.

Titles are read as they were when a game was first seen. Winners often add tags and
subtitles later, so current names would credit words that arrived after the success.
"""
import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from math import log, sqrt
from pathlib import Path
from statistics import mean, pvariance

import clones
import config
from collect import append_rows, atomic_write, read_csv
from rollup import read_daily

# First sightings at these moments were already-public games appearing all at once, not launches:
# tracking starting (on or before Sep 12), the floor dropping to 100 (Nov 6, 21:08), Roblox's own
# lists being read for the first time (Nov 7) and scanning widening to every device and country (Dec 16).
BULK_UNTIL = "2026-09-12"
BULK_PREFIXES = ("2026-11-06T21:08", "2026-11-07", "2026-12-16")
# From here first sightings also come from Roblox's lists, so recent windows compare like with like.
# All-time figures use every arrival.
ACCURATE_FROM = "2026-11-07"
# A first sighting counts as a launch only within this many days of the game's release date. An
# older game seen for the first time later merely crossed the floor or turned up on one of Roblox's
# lists, and counting it would credit its keywords with a success that came long before.
ARRIVAL_MAX_AGE_DAYS = 60

HIT_PLAYERS = 5_000  # A hit: a 3-day level this high within HIT_DAYS of first sighting.
HIT_DAYS = 7
GROWTH_DAYS = 14  # Start size and growth need this many days of data.
WINDOW_DAYS = 14
ABSENT_LEVEL = config.YOUNG_FLOOR * 0.8  # A game that vanished was below the floor, not at zero.
WEEK_START = date(2026, 9, 12).toordinal()  # A Saturday, so a week starts with list scanning on Nov 7.
WEEKLY_WEEKS = 8

# A keyword reaches the table only with this much history, so it is not noise.
MIN_GAMES = 8
MIN_CREATORS = 5
SAME_GAMES = 0.9  # A word sharing this share of its games with a template is that template.

# starts_big and keeps_growing: the shrunk effect must sit this many standard deviations above zero.
EFFECT_MIN_GAMES = 15
# About 180 keywords are tested at once, so a one-sided z of 1.645 would flag about nine by
# chance. At 2.5 about one false flag is expected.
EFFECT_Z = 2.5

# Status thresholds. Hits are always compared with expected hits, so a busy week does not look like a trend.
DEAD_GAMES = 15  # Dead: this many games, no hit ever, although DEAD_EXPECTED were expected.
DEAD_EXPECTED = 3
TOO_FEW = 3  # Fewer new games than this in the last 14 days is too little to call.
MIN_EXPECTED = 1.0  # Hits against expected is judged only once a single hit was expected.
SATURATING_SUPPLY = 1.3  # Saturating: share of new games up this much while hits fall short of expected.
RISING_RATIO = 1.3  # Rising: hits this far above expected, with at least RISING_HITS of them,
RISING_HITS = 3
RISING_CHANCE = 0.1  # and no more than this chance of that many hits if the keyword were average,
RISING_SHARE = 1.2  # or share of new games and of their players both up this much,
RISING_SHARE_GAMES = 8  # among at least this many new games, so two launches are not a trend.
# Title filler that clones.py keeps but that names no idea.
FILLER_WORDS = frozenset({"but", "one", "dont", "every", "new", "the", "your", "get", "can", "not", "just", "how"})
FADING_RATIO = 0.6  # Fading: share of new games, or hits against expected, down to this fraction.
LAGGING_RATIO = 0.4  # Also fading: hits this far below expected, once LAGGING_EXPECTED were due,
LAGGING_EXPECTED = 4.0  # so a crowded keyword that keeps losing is not called stable.

# Alerts: a young game at ALERT_PLAYERS growing ALERT_GROWTH times in a week, while ALERT_CREATORS
# creators launched games with its keyword in the past 7 days. Once per keyword per ALERT_GAP_DAYS.
ALERT_PLAYERS = 10_000
ALERT_GROWTH = 1.5
ALERT_CREATORS = 3
ALERT_GAP_DAYS = 7
ALERT_KEEP_DAYS = 14
ALERTS_FROM = "2026-09-27"  # Two weeks after tracking began, so the week-earlier level exists.
ALERT_FIELDS = ["date", "keyword", "leader_game_id", "leader_name", "creators_7d"]
ALERTS_FILE = "trend_alerts.csv"
CHECKED_FILE = "trend_alerts_checked.txt"  # The last day checked, so quiet days are not checked again.

# Verbs that open "Verb a ___" titles, from the keyword analysis.
VERBS = frozenset("""steal build throw survive find make climb draw run guess ride clean become paint get roll
    break grow eat escape jump drive dig raise feed slap shoot save destroy bike hide create merge hatch sell
    fish defend kick collect smash cut fix punch take play bite catch fling spot chop kill fly mine snipe tap
    hunt cook swim pull spin push launch fight protect train lift carry stack sort pop crush flip drop rob buy
    open wash mow plant harvest chase dodge avoid help rescue explore craft upgrade evolve hit swing slide toss
    fire blast bake trade click pick dance sing unbox shrink sail glide skate surf race walk crawl roast tame
    breed own manage defeat beat outrun hold shake squish bounce grab""".split())

# (id, label, pattern on the cleaned title, the plain words it stands for, the text to type into the
# watchlist search to find its games). A template standing for a word replaces that word as a keyword,
# so the table and alerts do not list the same idea twice. The search text is None when no single
# phrase finds the template's games, as with 'Verb a/an ___'.
TEMPLATES = (
    ("T:build_a", "Build a ___", r"^\W*build an?\b", (), "build a"),
    ("T:verb_a", "Verb a/an ___", r"^\W*(?:" + "|".join(sorted(VERBS)) + r") an?\b", (), None),
    ("T:steal_a", "Steal a ___", r"^\W*steal (?:an?|the|your)\b", (), "steal a"),
    ("T:grow_a", "Grow a ___", r"^\W*grow (?:an?|the|your)\b", (), "grow a"),
    ("T:be_a", "Be a ___", r"^\W*be (?:an?|the)\b", (), "be a"),
    ("T:for_animals", "___ For Animals", r"\bfor (?:\w+ )?animals?\b", (), "for animals"),
    ("T:realistic", "Realistic ___", r"^\W*realistic\b", (), "realistic"),
    ("T:plus_one", "+1 ___", r"\+\s?1\b", (), "+1"),
    ("T:evolution", "___ Evolution", r"\bevolution", ("evolution",), "evolution"),
    ("T:tycoon", "___ Tycoon", r"\btycoon", ("tycoon",), "tycoon"),
    ("T:simulator", "___ Simulator", r"\bsimulator|\bsim\b", ("simulator", "sim"), "simulator"),
    ("T:obby", "___ Obby", r"\bobb(?:y|ies)\b", ("obby",), "obby"),
    ("T:tower_defense", "Tower Defense", r"\btower defen[cs]e|\btd\b", (), "tower defense"),
    ("T:anime", "Anime ___", r"\banime", ("anime",), "anime"),
    ("T:ragdoll", "Ragdoll", r"\bragdoll", ("ragdoll",), "ragdoll"),
    ("T:egg", "Egg", r"\beggs?\b", ("egg",), "egg"),
    ("T:brainrot", "Brainrot", r"brainrot", ("brainrot",), "brainrot"),
)
PATTERNS = [(keyword, re.compile(pattern)) for keyword, _, pattern, _, _ in TEMPLATES]
LABELS = {keyword: label for keyword, label, _, _, _ in TEMPLATES}
REPLACED_WORDS = frozenset(word for _, _, _, words, _ in TEMPLATES for word in words)
SEARCH_PHRASES = {keyword: phrase for keyword, _, _, _, phrase in TEMPLATES}


def is_bulk(stamp):
    """True for a first sighting that was a known bulk event rather than a launch."""
    return stamp[:10] <= BULK_UNTIL or stamp.startswith(BULK_PREFIXES)


def day_number(text):
    return date.fromisoformat(text[:10]).toordinal()


def day_text(number):
    return date.fromordinal(number).isoformat()


def week_of(day):
    return day - (day - WEEK_START) % 7


def clean_title(title):
    """Lowercase ASCII text without [tags] or emoji. Digits and '+' stay, for templates like '+1 ___'."""
    text = unicodedata.normalize("NFKD", clones.TAGS.sub(" ", title or ""))
    text = "".join(char if char.isascii() else " " for char in text).lower()
    return re.sub(r"\s+", " ", text).strip()


def title_words(title):
    """{word keyword: its spelling in the title}, reading words exactly as clones.tokens does.

    Keywords are stems, so 'zombie' and 'zombies' count as one, but a stem such as 'zomby' is
    often a word no title uses: searching for it finds nothing. The spelling is what to show.
    """
    text = unicodedata.normalize("NFKD", clones.TAGS.sub(" ", title or ""))
    text = "".join(char if char.isascii() else " " for char in text).lower()
    words = {}
    for word in re.findall(r"[a-z][a-z0-9']*", text):
        if word in clones.STOP_WORDS or len(word) <= 2:
            continue
        stem = clones.stem(word.replace("'", ""))
        if stem not in REPLACED_WORDS and stem not in FILLER_WORDS:
            words.setdefault(stem, word)
    return words


def keywords(title):
    """Word tokens and matching templates of a title."""
    text = clean_title(title)
    return set(title_words(title)) | {keyword for keyword, pattern in PATTERNS if pattern.search(text)}


def spelling(keyword, members):
    """The most common spelling of a word keyword among its games' first-seen titles, or None."""
    counts = Counter(game["spellings"][keyword] for game in members if keyword in game.get("spellings", {}))
    return min(counts.items(), key=lambda item: (-item[1], item[0]))[0] if counts else None


def label(keyword, spelled=None):
    return LABELS.get(keyword) or (spelled or keyword).capitalize()


def search_text(keyword, spelled=None):
    """What to type into the watchlist search to find a keyword's games; None when no phrase does."""
    if keyword in LABELS:
        return SEARCH_PHRASES[keyword]
    return spelled or keyword


def first_seen_title(name, first_seen, renames):
    """The title in force when a game was first seen.

    renames is a time-ordered list of (timestamp, old, new). The first rename after the sighting
    replaced the title the game had then, so its old value is that title. With no later rename,
    the current name has been in force all along.
    """
    original = next((old for stamp, old, new in renames if stamp > first_seen), None)
    return original or name


def title_on(name, renames, day):
    """The title in force at the end of a day."""
    original = next((old for stamp, old, new in renames if stamp[:10] > day), None)
    return original or name


def best_level(peaks, start, days):
    """The best 3-day median of daily peaks within `days` days of start.

    A missing day is skipped and two readings of three are enough, so a collection gap does not
    hide a hit; with two, the lower counts. Either way a one-day spike, which is mostly a game
    that fades straight away, cannot make a level on its own.
    """
    best = 0
    for first in range(start, start + days - 1):
        values = sorted(peaks[day] for day in range(first, first + 3) if day in peaks)
        if len(values) >= 2:
            best = max(best, values[(len(values) - 1) // 2])
    return best


def level_on(peaks, day):
    """A game's 3-day level on a day, counting a missing day as nothing."""
    return sorted(peaks.get(day - offset, 0) for offset in range(3))[1]


def read_games(data_dir, through):
    """Every game seen by the end of `through`, with its renames, creator and daily peaks up to then."""
    data_dir = Path(data_dir)
    last = day_text(through)
    renames = defaultdict(list)
    for row in read_csv(data_dir / "changes.csv"):
        if row["field"] == "name":
            renames[row["game_id"]].append((row["timestamp"], row["old"], row["new"]))
    for history in renames.values():
        history.sort()
    details = {row["game_id"]: row for row in read_csv(data_dir / "details.csv")}
    _, daily = read_daily(data_dir)
    games = {}
    for row in read_csv(data_dir / "games.csv"):
        game_id, first_seen = row["game_id"], row["first_seen"]
        if not first_seen or first_seen[:10] > last:
            continue
        detail = details.get(game_id, {})
        day = day_number(first_seen)
        created = day_number(detail["created"]) if detail.get("created") else None
        # A launch is a first sighting that was no bulk event, of a game released shortly before.
        arrival = not is_bulk(first_seen) and (created is None or day - created <= ARRIVAL_MAX_AGE_DAYS)
        games[game_id] = dict(game_id=game_id, name=row["name"], renames=renames.get(game_id, []),
            first_seen=first_seen, day=day, arrival=arrival, created=created,
            # One studio's many copies are one source of evidence, not many.
            creator=detail.get("creator_id") or detail.get("creator") or f"game:{game_id}",
            peaks={day_number(day): peak for day, peak in daily.get(game_id, {}).items() if day <= last})
    return games


def describe_arrivals(games, through):
    """New arrivals with their first-seen keywords, hit outcome, start size and growth.

    hit is None until a game's first week has completed, so recent games never count as misses.
    """
    arrivals = []
    cache = {}
    for game in games.values():
        if not game["arrival"]:
            continue
        start, peaks = game["day"], game["peaks"]
        title = first_seen_title(game["name"], game["first_seen"], game["renames"])
        if title not in cache:
            cache[title] = (frozenset(keywords(title)), title_words(title))
        game.update(title=title, keywords=cache[title][0], spellings=cache[title][1], week=week_of(start),
                    hit=best_level(peaks, start, HIT_DAYS) >= HIT_PLAYERS if start + HIT_DAYS <= through else None)
        first = next((peaks[day] for day in range(start, start + 3) if day in peaks), None)
        if first and start + GROWTH_DAYS <= through:
            game["start_log"] = log(first)
            game["grow_log"] = log(max(best_level(peaks, start, GROWTH_DAYS), ABSENT_LEVEL))
        arrivals.append(game)
    return arrivals


def hit_rates(arrivals):
    """The share of each week's arrivals that became hits: what an average new game managed."""
    counts = defaultdict(lambda: [0, 0])
    for game in arrivals:
        if game["hit"] is not None:
            counts[game["week"]][0] += game["hit"]
            counts[game["week"]][1] += 1
    return {week: hits / total for week, (hits, total) in counts.items()}


def residuals(arrivals):
    """Each mature game's (start size, growth) against games arriving the same week, in logs.

    Growth is what remains of the sustained level once start size is accounted for, from a
    within-week fit with one shared slope: a game that starts big usually stays big, and that
    alone is not growth.
    """
    weeks = defaultdict(list)
    for game in arrivals:
        if "start_log" in game:
            weeks[game["week"]].append(game)
    centred = []
    for group in weeks.values():
        start_mean = mean(game["start_log"] for game in group)
        grow_mean = mean(game["grow_log"] for game in group)
        centred += [(game, game["start_log"] - start_mean, game["grow_log"] - grow_mean) for game in group]
    spread = sum(start * start for _, start, _ in centred)
    slope = sum(start * grow for _, start, grow in centred) / spread if spread else 0.0
    return {game["game_id"]: (start, grow - slope * start) for game, start, grow in centred}


def clustered_mean(samples):
    """Mean of (creator, value) samples and its variance, with each creator's games as one cluster."""
    values = [value for _, value in samples]
    average = mean(values)
    totals = defaultdict(float)
    for creator, value in samples:
        totals[creator] += value - average
    if len(totals) < 2:
        return average, pvariance(values) / len(values)
    return average, sum(total * total for total in totals.values()) / len(values) ** 2 * len(totals) / (len(totals) - 1)


def effect_flags(samples):
    """{keyword: True/False} for keywords with EFFECT_MIN_GAMES samples; others are left out (unknown).

    Each keyword's mean is shrunk towards zero by how noisy it is compared with the real spread
    between keywords (normal-normal empirical Bayes). A flag needs the shrunk effect to sit
    EFFECT_Z posterior standard deviations above zero, so a few lucky games cannot set it.
    """
    stats = {keyword: clustered_mean(values) for keyword, values in samples.items() if len(values) >= EFFECT_MIN_GAMES}
    if len(stats) < 2:
        return {keyword: False for keyword in stats}
    spread = max(0.0, pvariance([average for average, _ in stats.values()])
                 - mean(variance for _, variance in stats.values()))
    flags = {}
    for keyword, (average, variance) in stats.items():
        variance = max(variance, 1e-12)
        weight = spread / (spread + variance)
        flags[keyword] = weight > 0 and weight * average / sqrt(weight * variance) >= EFFECT_Z
    return flags


def ratio(top, bottom):
    return top / bottom if bottom else None


def status(facts):
    """Label a keyword's state. Checked in order, so a keyword gets the first label that fits.

    facts holds alltime_games, alltime_hits, alltime_expected, new_games (last 14 days),
    supply_change and players_change (this 14 days' share of new games and of their players
    against the 14 before, None when there was none before), and hits, expected, hits_before,
    expected_before for the latest completed 14-day window and the one before it.
    """
    hits, expected = facts["hits"], facts["expected"]
    supply, players = facts["supply_change"], facts["players_change"]
    if (facts["alltime_games"] >= DEAD_GAMES and facts["alltime_hits"] == 0
            and facts["alltime_expected"] >= DEAD_EXPECTED):
        return "dead"
    if facts["new_games"] < TOO_FEW:
        return "too_few"
    # More creators piling in while their games win less often than average.
    if supply is not None and supply >= SATURATING_SUPPLY and expected >= MIN_EXPECTED and hits < expected:
        return "saturating"
    if hits >= RISING_HITS and hits >= RISING_RATIO * expected and chance_of_at_least(hits, expected) <= RISING_CHANCE:
        return "rising"
    # More creators and more players moving in, as long as its new games are not losing.
    if (supply is not None and players is not None and supply >= RISING_SHARE and players >= RISING_SHARE
            and facts["new_games"] >= RISING_SHARE_GAMES and hits >= expected):
        return "rising"
    now = hits / expected if expected >= MIN_EXPECTED else None
    before = facts["hits_before"] / facts["expected_before"] if facts["expected_before"] >= MIN_EXPECTED else None
    # Fewer copies alone is not fading: a quieter keyword can be a better one to launch into.
    # Fading needs results to fall too.
    results_falling = now is not None and before is not None and before >= 1 and now <= FADING_RATIO * before
    lagging = expected >= LAGGING_EXPECTED and hits <= LAGGING_RATIO * expected
    if results_falling or lagging or (supply is not None and supply <= FADING_RATIO and now is not None and now < 1):
        return "fading"
    return "stable"


def chance_of_at_least(hits, expected):
    """Poisson chance of `hits` or more when `expected` were due: small means not luck.

    With about one game in five becoming a hit, two hits against one expected happens by
    chance a quarter of the time, so a ratio alone calls noise a trend.
    """
    if expected <= 0:
        return 0.0 if hits > 0 else 1.0
    term = total = math.exp(-expected)
    for count in range(1, hits):
        term *= expected / count
        total += term
    return max(0.0, 1.0 - total)


def group_alerts(alerts):
    """One alert per leading game: a takeoff matches several of its title's keywords at once.

    Alerts are newest first. The entry kept for a leader is the one with the most creators;
    the other keywords are listed under `also`.
    """
    grouped, by_leader = [], {}
    for alert in alerts:
        key = alert["leader_game_id"]
        kept = by_leader.get(key)
        if kept and day_number(kept["date"]) - day_number(alert["date"]) < ALERT_GAP_DAYS:
            if alert["creators_7d"] > kept["creators_7d"]:
                kept["also"].append(kept["label"])
                kept.update({k: v for k, v in alert.items() if k != "also"})
            else:
                kept["also"].append(alert["label"])
            continue
        by_leader[key] = dict(alert, also=[])
        grouped.append(by_leader[key])
    return grouped


def windows(through):
    """(first, last) days of the windows the table compares. Hit windows end a week back, so every game counted is judged."""
    accurate = day_number(ACCURATE_FROM)
    span = lambda end: (max(end - WINDOW_DAYS + 1, accurate), end)
    return dict(recent=span(through), previous=span(through - WINDOW_DAYS),
                hits=span(through - HIT_DAYS), hits_before=span(through - HIT_DAYS - WINDOW_DAYS))


def inside(day, window):
    return window[0] <= day <= window[1]


def market(arrivals, through):
    """New games and their players in the recent and previous windows, across all arrivals."""
    spans = windows(through)
    totals = dict(recent=0, previous=0, recent_players=0, previous_players=0)
    players = {}
    for game in arrivals:
        for name in ("recent", "previous"):
            totals[name] += inside(game["day"], spans[name])
        recent = sum(peak for day, peak in game["peaks"].items() if inside(day, spans["recent"]))
        previous = sum(peak for day, peak in game["peaks"].items() if inside(day, spans["previous"]))
        players[game["game_id"]] = (recent, previous)
        totals["recent_players"] += recent
        totals["previous_players"] += previous
    return totals, players


def keyword_row(keyword, members, context):
    """The table row for one keyword, with its status worked out from the windows above."""
    through, rates, totals, players = context["through"], context["rates"], context["totals"], context["players"]
    spans = windows(through)
    count = lambda name: sum(inside(game["day"], spans[name]) for game in members)
    new_games, new_before = count("recent"), count("previous")
    judged = lambda name: [game for game in members if inside(game["day"], spans[name])]
    hits = sum(game["hit"] for game in judged("hits"))
    expected = sum(rates.get(game["week"], 0.0) for game in judged("hits"))
    hits_before = sum(game["hit"] for game in judged("hits_before"))
    expected_before = sum(rates.get(game["week"], 0.0) for game in judged("hits_before"))
    completed = [game for game in members if game["hit"] is not None]
    alltime_hits = sum(game["hit"] for game in completed)
    share_now = ratio(new_games, totals["recent"])
    share_before = ratio(new_before, totals["previous"])
    played_now = ratio(sum(players[game["game_id"]][0] for game in members), totals["recent_players"])
    played_before = ratio(sum(players[game["game_id"]][1] for game in members), totals["previous_players"])
    facts = dict(alltime_games=len(members), alltime_hits=alltime_hits,
                 alltime_expected=sum(rates.get(game["week"], 0.0) for game in completed),
                 new_games=new_games, hits=hits, expected=expected,
                 hits_before=hits_before, expected_before=expected_before,
                 supply_change=ratio(share_now, share_before) if share_now is not None else None,
                 players_change=ratio(played_now, played_before) if played_now is not None else None)
    last_week = week_of(through)
    first_week = max(week_of(day_number(ACCURATE_FROM)), last_week - 7 * (WEEKLY_WEEKS - 1))
    weekly = [dict(week=day_text(week), new_games=sum(game["week"] == week for game in members),
                   hits=sum(game["week"] == week and game["hit"] is True for game in members))
              for week in range(first_week, last_week + 1, 7)]
    flag = lambda name: context[name].get(keyword)
    spelled = spelling(keyword, members)
    row = dict(keyword=keyword, label=label(keyword, spelled), search=search_text(keyword, spelled),
        kind="template" if keyword in LABELS else "word",
        new_games_14d=new_games, new_games_prev_14d=new_before,
        share_new_pct=round((share_now or 0.0) * 100, 1), hits_14d=hits, expected_14d=round(expected, 2),
        starts_big=flag("starts_big"), keeps_growing=flag("keeps_growing"),
        alltime_games=len(members), alltime_hit_pct=round(alltime_hits / len(completed) * 100, 1) if completed else None,
        status=status(facts), weekly=weekly)
    return row


def table_keywords(members):
    """Keywords with enough games and creators, without words that merely repeat a template."""
    kept = {keyword: games for keyword, games in members.items()
            if len(games) >= MIN_GAMES and len({game["creator"] for game in games}) >= MIN_CREATORS}
    templates = [{game["game_id"] for game in games} for keyword, games in kept.items() if keyword in LABELS]
    result = []
    for keyword, games in kept.items():
        ids = {game["game_id"] for game in games}
        if keyword not in LABELS and any(len(ids & other) / len(ids | other) >= SAME_GAMES for other in templates):
            continue
        result.append(keyword)
    return result


def find_alerts(games, arrivals, days, previous):
    """Alerts for the given days, each using only what was known by the end of that day.

    previous holds alerts already recorded, so the once-a-week rule holds across runs.
    """
    last_alert = {}
    for row in previous:
        last_alert[row["keyword"]] = max(last_alert.get(row["keyword"], 0), day_number(row["date"]))
    launches = defaultdict(list)
    for game in arrivals:
        launches[game["day"]].append(game)
    big = [game for game in games.values() if game["peaks"] and max(game["peaks"].values()) >= ALERT_PLAYERS]
    cache = {}
    alerts = []
    for day in days:
        leaders = defaultdict(list)
        for game in big:
            level = level_on(game["peaks"], day)
            if level < ALERT_PLAYERS or level < ALERT_GROWTH * max(level_on(game["peaks"], day - 7), 1):
                continue
            # The release date decides when it is known: an old game first seen lately is not young.
            if game["created"] is not None:
                young = 0 <= day - game["created"] <= config.YOUNG_DAYS
            else:
                young = game["arrival"] and 0 <= day - game["day"] <= config.YOUNG_DAYS
            if not young:
                continue
            title = title_on(game["name"], game["renames"], day_text(day))
            if title not in cache:
                cache[title] = keywords(title)
            for keyword in cache[title]:
                leaders[keyword].append((level, game["game_id"], title))
        for keyword, candidates in sorted(leaders.items()):
            if keyword in last_alert and day - last_alert[keyword] < ALERT_GAP_DAYS:
                continue
            creators = {game["creator"] for launch in range(day - 6, day + 1) for game in launches.get(launch, ())
                        if keyword in game["keywords"]}
            if len(creators) < ALERT_CREATORS:
                continue
            level, game_id, title = max(candidates)
            alerts.append(dict(date=day_text(day), keyword=keyword, leader_game_id=game_id,
                               leader_name=title.strip(), creators_7d=len(creators)))
            last_alert[keyword] = day
    return alerts


def update_alerts(data_dir, games, arrivals, through):
    """Check the days not checked before, append their alerts, and return every recorded alert.

    An alert already recorded is never appended again, so a run that stopped between writing
    alerts and the marker cannot double them.
    """
    path = Path(data_dir) / ALERTS_FILE
    marker = Path(data_dir) / CHECKED_FILE
    recorded = read_csv(path)
    checked = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    if not checked and recorded:
        checked = max(row["date"] for row in recorded)  # Without the marker, never repeat a recorded day.
    first = max(day_number(ALERTS_FROM), day_number(checked) + 1 if checked else 0)
    if first <= through:
        known = [row for row in recorded if row["date"] < day_text(first)]
        seen = {(row["date"], row["keyword"]) for row in recorded}
        added = [row for row in find_alerts(games, arrivals, range(first, through + 1), known)
                 if (row["date"], row["keyword"]) not in seen]
        if added:
            append_rows(path, ALERT_FIELDS, added)
            recorded += added
        atomic_write(marker, day_text(through) + "\n")
    return [row for row in recorded if row["date"] <= day_text(through)]


def latest_peak(game):
    return game["peaks"][max(game["peaks"])] if game and game["peaks"] else None


def build(data_dir=config.DATA_DIR, now=None):
    """Keyword table, recent alerts and summary counts through the last complete day before `now`.

    Appends new alerts to data/trend_alerts.csv. summary["search_gaps"] is left to the caller.
    hits_window gives the first-seen dates of the games counted in hits_14d and expected_14d,
    which end a week before `through` so every game counted has had its week.
    """
    now = now or datetime.now(timezone.utc)
    dates, _ = read_daily(data_dir)
    complete = [day for day in dates if day < now.astimezone(timezone.utc).date().isoformat()]
    summary = dict(alerts_7d=0, rising=0, saturating=0, fading=0, dead=0)
    if not complete:
        return dict(through=None, hits_window=None, summary=summary, alerts=[], keywords=[])
    through = day_number(complete[-1])
    hits_from, hits_to = windows(through)["hits"]
    games = read_games(data_dir, through)
    arrivals = describe_arrivals(games, through)
    members = defaultdict(list)
    for game in arrivals:
        for keyword in game["keywords"]:
            members[keyword].append(game)
    effects = residuals(arrivals)
    starts, growth = defaultdict(list), defaultdict(list)
    for keyword, group in members.items():
        for game in group:
            if game["game_id"] in effects:
                start, grow = effects[game["game_id"]]
                starts[keyword].append((game["creator"], start))
                growth[keyword].append((game["creator"], grow))
    totals, players = market(arrivals, through)
    context = dict(through=through, rates=hit_rates(arrivals), totals=totals, players=players,
                   starts_big=effect_flags(starts), keeps_growing=effect_flags(growth))
    rows = [keyword_row(keyword, members[keyword], context) for keyword in table_keywords(members)]
    rows.sort(key=lambda row: (row["status"] != "rising", -row["new_games_14d"], row["keyword"]))
    statuses = {row["keyword"]: row["status"] for row in rows}
    recent = []
    for row in reversed(update_alerts(data_dir, games, arrivals, through)):
        if day_number(row["date"]) <= through - ALERT_KEEP_DAYS:
            continue
        keyword = row["keyword"]
        if keyword not in statuses:
            statuses[keyword] = keyword_row(keyword, members.get(keyword, []), context)["status"] if members.get(keyword) else "too_few"
        # Spelled as most of its games were; a keyword with no arrivals is spelled as the leader's title.
        spelled = spelling(keyword, members.get(keyword, [])) or title_words(row["leader_name"]).get(keyword)
        recent.append(dict(date=row["date"], keyword=keyword, label=label(keyword, spelled),
            search=search_text(keyword, spelled),
            leader_game_id=row["leader_game_id"], leader_name=row["leader_name"],
            players=latest_peak(games.get(row["leader_game_id"])), creators_7d=int(row["creators_7d"]),
            status=statuses[keyword]))
    recent.sort(key=lambda row: (row["date"], row["creators_7d"]), reverse=True)
    recent = group_alerts(recent)
    summary["alerts_7d"] = sum(day_number(row["date"]) > through - 7 for row in recent)
    for name in ("rising", "saturating", "fading", "dead"):
        summary[name] = sum(row["status"] == name for row in rows)
    return dict(through=day_text(through), hits_window={"from": day_text(hits_from), "to": day_text(hits_to)},
                summary=summary, alerts=recent, keywords=rows)
