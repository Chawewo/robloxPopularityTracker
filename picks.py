"""Early picks: young games judged on their first two days, plus a hand-checked list.

The rule comes from a study of past games. On the first UTC day the tracker sees a game, note its
best player count (day one). A game with 1,000 or more on day one is shortlisted. On the next full
UTC day (day two) it passes if its best is at least 1.25 times day one, and doubling is a strong
pass. Games under 1,000 on day one were outside the test; those that doubled are marked.

A best of a few readings is not comparable with a best of a hundred, so a day with fewer than
MIN_READINGS completed collections gives no verdict ("thin"). A game only the platform's own lists
report can be missing from a day because its read was rate-limited, so a missing day two gives no
verdict for it either ("unknown"); for a game in the index a missing day two means it fell under
the collection floor.

That rule misses games first seen small, since crossing the collection floor gives a day one of a
few hundred. The climbing list covers them: young games whose average over the last 3 hours is at
least CLIMB_RATIO times the same 3 hours a day earlier, whatever their day one was.

Every hand-made call and every climbing sighting is logged once in data/picks/log.csv, so the
scorecard can show later which calls and signals were right.

data/picks/curated.json is written by hand after checking games one by one, and is replaced when
a new check is done. Each candidate's title is also matched against Fortnite island titles, so a
reader can see whether the idea is already there. That is a title match only: it says nothing
about how the island plays or how many people play it.
"""
import csv
import io
import json
import re
import unicodedata
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import clones
import config
import trends
from collect import atomic_write, csv_text, read_csv, utc_text
from rollup import read_daily

SHORTLIST_PLAYERS = 1_000
PASS_RATIO = 1.25
STRONG_RATIO = 2.0
EARLY_TRACKED_DAYS = 7
EARLY_RELEASED_DAYS = 14
# A game first seen this week but released longer ago than this is an old game crossing the floor
# or turning up in a scan, not a launch (the same cut-off as trends.py).
EARLY_MAX_RELEASED_DAYS = trends.ARRIVAL_MAX_AGE_DAYS
# Completed collections a day needs before its best count is compared. Collection ran 1-4 times a
# day from Nov 23 to Dec 15 and about 100-140 times a day since, so 12 separates the two.
MIN_READINGS = 12
MIN_PLAYERS = 150
MAX_PLAYERS = 6_000
CANDIDATE_CAP = 150
# Climbing: checked at three cut-offs on Dec 18-21 data, where games at 1.5x or more usually kept
# growing 2-3 times as often as the rest. Averages of 3 hours, because single readings jump.
CLIMB_RATIO = 1.5
CLIMB_HOURS = 3
CLIMB_MIN_READINGS = 4
CLIMB_MIN_PLAYERS = 500
CLIMB_MAX_PLAYERS = 10_000
CLIMB_CAP = 100
SCORE_BIG = 5_000
CALLS = ("port", "port_if_cheap", "decide", "watch", "rejected")
GATE_ORDER = {"passed_strong": 0, "passed": 1, "waiting_big": 2, "small_doubled": 3}

PICKS_DIR = "picks"
CURATED_FILE = "curated.json"
MATCHES_FILE = "fortnite_matches.json"
STATE_FILE = "fortnite_state.json"
LOG_FILE = "log.csv"
LOG_FIELDS = ("logged_at", "game_id", "kind", "name", "players", "ratio")
CATALOG_URL = "https://chawewo.github.io/fortniteDiscoveryTracker/catalog.json"
# The catalog is crawled once a day, so it lacks the newest islands: exactly the fresh copies that
# matter here. This monthly list of new islands is added to it.
NEW_ISLANDS_URL = "https://raw.githubusercontent.com/Chawewo/fortniteDiscoveryTracker/main/data/islands/{}.csv"
NEW_ISLANDS_DAYS = 14
CATALOG_TIMEOUT = 60
CATALOG_EVERY_HOURS = 6
MATCH_KEEP_DAYS = 7  # A match for a game that left the list is kept this long, in case it returns.
# Stored matches are redone when this old, but only on a run that downloads the catalog anyway,
# so the matches file changes at most about twice a day per game.
MATCH_REFRESH_HOURS = 12
EXAMPLES = 3
USER_AGENT = "Mozilla/5.0 (compatible; discovery-tracker/1.0)"
# Words that name no premise. Tags in brackets are dropped before this; update and season words
# written outside brackets are dropped here.
STOP_WORDS = frozenset("""a an the to for of and your my in on with at by or is it be from vs our
    this that you me i update updated upd new xmas beta alpha release""".split())
APOSTROPHES = re.compile(r"['\u2019\u2018`´]")


def parse_time(value):
    """An aware datetime from an ISO text, or None for anything else, a time without a zone included."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def next_day(text):
    return (date.fromisoformat(text) + timedelta(days=1)).isoformat()


# Fortnite title matching ---------------------------------------------------------------------

def words(title):
    """Lower-case words of a title without bracket tags, emoji, punctuation or stop words.

    Accents are dropped so 'Café' matches 'Cafe', apostrophes are dropped so "Don't" matches
    'Dont', and plurals are made singular so 'Animals' matches 'Animal' and 'Obbies' matches
    'Obby'. Letters of any script and digits are kept, so '+1' gives '1'.
    """
    text = unicodedata.normalize("NFKD", clones.TAGS.sub(" ", title if isinstance(title, str) else ""))
    text = APOSTROPHES.sub("", "".join(char for char in text if not unicodedata.combining(char))).lower()
    result = []
    for word in re.findall(r"[^\W_]+", text):
        if word in STOP_WORDS:
            continue
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
            word = word[:-1]
        if word not in result:
            result.append(word)
    return result


def premise_words(title):
    """The words a matching island title must all contain."""
    return words(title)


def parse_catalog(payload):
    """Island titles from the catalog: a JSON list of [code, title, creator]. Bad rows are skipped."""
    titles = []
    for item in payload if isinstance(payload, list) else []:
        if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str):
            titles.append(item[1])
        elif isinstance(item, dict) and isinstance(item.get("title"), str):
            titles.append(item["title"])
    return titles


def parse_new_islands(text):
    """{code: (first seen, title)} from a monthly list of new islands. Bad rows are skipped."""
    islands = {}
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("code") and row.get("title") and parse_time(row.get("first_seen")):
            islands[row["code"]] = (row["first_seen"], row["title"])
    return islands


def fetch_new_islands(now, fetch):
    """New islands of the past NEW_ISLANDS_DAYS or more. A month that fails to load is left out."""
    islands = {}
    for month in sorted({(now - timedelta(days=days)).strftime("%Y-%m") for days in (0, NEW_ISLANDS_DAYS)}):
        try:
            islands.update(parse_new_islands(fetch(NEW_ISLANDS_URL.format(month), CATALOG_TIMEOUT).decode("utf-8")))
        except Exception as error:  # The catalog alone still gives a usable match.
            print(f"New islands {month} skipped: {type(error).__name__}: {error}")
    return islands


def join_islands(payload, islands):
    """(titles, dates): new islands first, newest at the front, then the rest of the catalog.

    dates holds the first sighting of the new ones, in the same order.
    """
    recent = sorted(islands.values(), reverse=True)
    rest = [item for item in payload if not (isinstance(item, (list, tuple)) and item and str(item[0]) in islands)]
    return [title for _, title in recent] + parse_catalog(rest), [seen for seen, _ in recent]


class TitleIndex:
    """An inverted index from title word to the islands using it, so a lookup only touches the
    islands that share the rarest word rather than scanning every title."""

    def __init__(self, titles, dates=()):
        self.titles = list(titles)
        self.dates = list(dates)
        self.postings = defaultdict(list)
        for number, title in enumerate(self.titles):
            for word in set(words(title)):
                self.postings[word].append(number)
        self.sets = {}

    def _set(self, word):
        if word not in self.sets:
            self.sets[word] = set(self.postings.get(word, ()))
        return self.sets[word]

    def match(self, premise):
        """(count, examples) of islands whose title has every premise word; None for no words."""
        found = self.find(premise)
        if found is None:
            return None, []
        examples = []
        for number in found:
            title = self.titles[number].strip()
            if title not in examples:
                examples.append(title)
            if len(examples) == EXAMPLES:
                break
        return len(found), examples

    def newest(self, premise):
        """When the newest dated match was first seen, or None."""
        found = self.find(premise)
        return self.dates[found[0]] if found and found[0] < len(self.dates) else None

    def find(self, premise):
        """The matching island numbers in order; None for no words."""
        if not premise:
            return None
        lists = sorted((self.postings.get(word, []) for word in premise), key=len)
        if not lists[0]:
            return []
        found = set(lists[0])
        for word in premise:
            if len(found) == 0:
                break
            found &= self._set(word)
        return sorted(found)


def default_fetch(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def read_json(path, fallback):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def write_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def needs_match(game, matches):
    """True when a game has no match result for its current title."""
    found = matches.get(game["game_id"])
    return not isinstance(found, dict) or found.get("words") != premise_words(game["name"])


def update_matches(data_dir, now, games, fetch, keep_ids=()):
    """Match titles against the Fortnite catalog when a game lacks a result. Returns the matches.

    The catalog is about 16 MB, so it is downloaded at most once every CATALOG_EVERY_HOURS, and
    only when needed. fetch(url, timeout) returns bytes; False turns downloading off. Any failure
    keeps the old results and logs one line.
    """
    folder = Path(data_dir) / PICKS_DIR
    matches = read_json(folder / MATCHES_FILE, {})
    if not isinstance(matches, dict):
        matches = {}
    if fetch is False or not any(needs_match(game, matches) for game in games):
        return matches
    state = read_json(folder / STATE_FILE, {})
    state = state if isinstance(state, dict) else {}
    last = parse_time(state.get("last_attempt"))
    # A time in the future (clock skew or a hand edit) is not recent, or it would block downloads.
    if last is not None and timedelta(0) <= now - last < timedelta(hours=CATALOG_EVERY_HOURS):
        return matches
    state["last_attempt"] = utc_text(now)
    write_json(folder / STATE_FILE, state)
    try:
        payload = json.loads((fetch or default_fetch)(CATALOG_URL, CATALOG_TIMEOUT))
        if not parse_catalog(payload):
            raise ValueError("no island titles in the catalog")
    except Exception as error:  # Best effort: the picks must publish without it.
        print(f"Fortnite catalog skipped: {type(error).__name__}: {error}")
        return matches
    titles, dates = join_islands(payload, fetch_new_islands(now, fetch or default_fetch))
    index = TitleIndex(titles, dates)
    checked = utc_text(now)
    refresh = utc_text(now - timedelta(hours=MATCH_REFRESH_HOURS))
    for game in games:
        found = matches.get(game["game_id"])
        if not needs_match(game, matches) and str(found.get("checked") or "") > refresh:
            continue  # A fresh result for this title: rewriting it would only churn the file.
        premise = premise_words(game["name"])
        count, examples = index.match(premise)
        matches[game["game_id"]] = dict(checked=checked, title=game["name"], words=premise,
                                        count=count, examples=examples, newest=index.newest(premise))
    cutoff = utc_text(now - timedelta(days=MATCH_KEEP_DAYS))
    keep = {game["game_id"] for game in games} | set(keep_ids)
    matches = {game_id: found for game_id, found in matches.items()
               if game_id in keep or (isinstance(found, dict) and str(found.get("checked") or "") >= cutoff)}
    state.update(last_success=checked, islands=len(titles))
    write_json(folder / MATCHES_FILE, matches)
    write_json(folder / STATE_FILE, state)
    return matches


# Daily best players -------------------------------------------------------------------------

def read_open_days(data_dir, after, valid=None):
    """{game_id: {date: best players}} for days after `after`, the last rolled-up day.

    Those days are not in data/daily yet, so they come from raw snapshots. Snapshot files are
    written in time order, so files are read newest first and reading stops at the first file
    that starts on or before `after`. valid holds the completed collection timestamps.
    """
    month = after[:7] if after else ""
    files = [path for path in snapshot_files(data_dir) if path.stem[:7] >= month]
    best = defaultdict(dict)
    for path in files:
        oldest = None
        with path.open(encoding="utf-8", newline="") as stream:
            reader = csv.reader(stream)
            header = next(reader, None)
            if not header:
                continue
            stamp_at, game_at, players_at = header.index("timestamp"), header.index("game_id"), header.index("players")
            for row in reader:
                stamp = row[stamp_at]
                day = stamp[:10]
                if oldest is None:
                    oldest = day
                if (after and day <= after) or (valid is not None and stamp not in valid):
                    continue
                players = int(row[players_at])
                if players > best[row[game_at]].get(day, -1):
                    best[row[game_at]][day] = players
        if after and oldest is not None and oldest <= after:
            break
    return best


def snapshot_files(data_dir):
    """Snapshot files, newest first."""
    def order(path):
        part = path.stem[8:]
        return path.stem[:7], int(part) if part.isdigit() else 1
    return sorted((Path(data_dir) / "snapshots").glob("*.csv"), key=order, reverse=True)


def same_hour(data_dir, now, valid=None):
    """{game_id: (average now, average a day earlier)}, each over CLIMB_HOURS hours.

    The two windows cover the same hours of the day, so the daily rise and fall does not show as
    growth. They end at the newest completed collection. A game needs CLIMB_MIN_READINGS readings
    in both. Files are read newest first and reading stops once one reaches back past the windows.
    """
    if not valid:
        return {}
    text = utc_text(now)
    newest = max((stamp for stamp in valid if stamp <= text), default=None)
    end = parse_time(newest)
    if end is None:
        return {}
    window = timedelta(hours=CLIMB_HOURS)
    day = timedelta(days=1)
    recent = utc_text(end - window)
    before, before_end = utc_text(end - day - window), utc_text(end - day)
    totals = defaultdict(lambda: [0, 0, 0, 0])
    for path in snapshot_files(data_dir):
        oldest = None
        with path.open(encoding="utf-8", newline="") as stream:
            reader = csv.reader(stream)
            header = next(reader, None)
            if not header:
                continue
            stamp_at, game_at, players_at = header.index("timestamp"), header.index("game_id"), header.index("players")
            for row in reader:
                stamp = row[stamp_at]
                if oldest is None:
                    oldest = stamp
                slot = 0 if recent < stamp <= newest else 2 if before < stamp <= before_end else None
                if slot is None or stamp not in valid:
                    continue
                total = totals[row[game_at]]
                total[slot] += int(row[players_at])
                total[slot + 1] += 1
        if oldest is not None and oldest <= before:
            break
    return {game_id: (total[0] / total[1], total[2] / total[3]) for game_id, total in totals.items()
            if min(total[1], total[3]) >= CLIMB_MIN_READINGS and total[2]}


def reading_counter(data_dir, valid):
    """count(day, since=None): completed collections on a UTC day, only those at or after `since`.

    collections.csv lists every completed collection with its time; days older than its first
    entry fall back to daily_index.csv, which has a count per day but no times. None when unknown.
    """
    by_day = defaultdict(list)
    for stamp in valid:
        by_day[stamp[:10]].append(stamp)
    start = min(by_day) if by_day else None
    index = {}
    for row in read_csv(Path(data_dir) / "daily_index.csv"):
        try:
            index[row["date"]] = int(row.get("snapshots") or 0)
        except (KeyError, ValueError):
            continue

    def count(day, since=None):
        if start is None or day < start:
            return index.get(day)
        stamps = by_day.get(day, ())
        return sum(stamp >= since for stamp in stamps) if since else len(stamps)
    return count


def gate(day_one, day_two, day_two_over, readings=(None, None), unlisted=False, day_one_over=True):
    """The day-two verdict; None without a day one.

    passed_strong, passed, failed, small_doubled or small once day two is over; waiting until then.
    thin when either day had fewer than MIN_READINGS collections (readings is (day one, day two),
    None for unknown). unknown when day two has no reading for a game outside the index.
    """
    if not day_one:
        return None
    one, two = readings
    if day_one_over and one is not None and one < MIN_READINGS:
        return "thin"
    if not day_two_over:
        return "waiting"
    if two is not None and two < MIN_READINGS:
        return "thin"
    if day_two is None and unlisted:
        return "unknown"
    ratio = (day_two or 0) / day_one
    if day_one >= SHORTLIST_PLAYERS:
        return "passed_strong" if ratio >= STRONG_RATIO else "passed" if ratio >= PASS_RATIO else "failed"
    return "small_doubled" if ratio >= STRONG_RATIO else "small"


def day_facts(first_seen, peaks, today, players=None, readings=None, unlisted=False):
    """Day one, day two and the gate for a game first seen at `first_seen`.

    peaks is {date: best players}, today's partial day included. Day two is None until it is
    over; day_two_so_far shows it meanwhile. readings is a reading_counter, or None when the
    collection counts are unknown. A finished day two with no reading means a game in the index
    fell below the collection floor, which fails it; for a game outside the index (unlisted) a
    missed read is as likely, so it gets no verdict.
    """
    empty = dict(first_day=None, day_one=None, day_one_so_far=False, day_two=None, day_two_so_far=None,
                 day_two_missing=False, ratio=None, ratio_so_far=None, best_since_first_seen=players,
                 day_one_readings=None, day_two_readings=None, unlisted=bool(unlisted), bulk=False, gate=None)
    if not isinstance(first_seen, str) or not first_seen:
        return empty
    first = first_seen[:10]
    second = next_day(first)
    over = second < today
    day_one = peaks.get(first)
    day_two = peaks.get(second)
    count_one = readings(first, first_seen) if readings else None
    count_two = readings(second) if readings and second <= today else None
    seen = [value for day, value in peaks.items() if day >= first] + ([players] if players is not None else [])
    facts = dict(empty, first_day=first, day_one=day_one, day_one_so_far=first >= today,
                 best_since_first_seen=max(seen) if seen else None, bulk=trends.is_bulk(first_seen),
                 day_one_readings=count_one, day_two_readings=count_two,
                 gate=gate(day_one, day_two, over, (count_one, count_two), unlisted, first < today))
    if over:
        # Without a day-two reading the ratio is 0 only when that means the game fell away.
        known = day_two is not None or facts["gate"] in ("failed", "small")
        facts.update(day_two=day_two, day_two_missing=day_two is None,
                     ratio=round((day_two or 0) / day_one, 2) if day_one and known else None)
    elif day_two is not None:
        facts.update(day_two_so_far=day_two, ratio_so_far=round(day_two / day_one, 2) if day_one else None)
    return facts


def released(game):
    value = game.get("launch_days")
    return value if value is not None else game.get("age_days")


def sort_key(row):
    """By gate, then a real launch before a bulk-scan sighting, then by players."""
    status = row["gate"]
    if status == "waiting" and (row["day_one"] or 0) >= SHORTLIST_PLAYERS:
        status = "waiting_big"
    return GATE_ORDER.get(status, len(GATE_ORDER)), bool(row.get("bulk")), -row["players"], row["game_id"]


def is_early(game):
    """Released in the past EARLY_RELEASED_DAYS, or tracked EARLY_TRACKED_DAYS or less.

    When the release is known, a game tracked briefly must also be younger than
    EARLY_MAX_RELEASED_DAYS: an older one first seen this week only crossed the floor or turned up
    in a scan. Tracked days decide alone only when the release is unknown.
    """
    days = released(game)
    tracked = game.get("tracked_days")
    if days is not None and days <= EARLY_RELEASED_DAYS:
        return True
    young = days is None or days <= EARLY_MAX_RELEASED_DAYS
    return tracked is not None and tracked <= EARLY_TRACKED_DAYS and young


def read_curated(data_dir):
    """The hand-checked list, or an empty one when the file is missing, empty or broken.

    It is written by hand, so odd values are tolerated: entries that are not a list give none,
    and the call, checked_at and note become text or None.
    """
    raw = read_json(Path(data_dir) / PICKS_DIR / CURATED_FILE, {})
    raw = raw if isinstance(raw, dict) else {}
    listed = raw.get("entries")
    entries = []
    for entry in listed if isinstance(listed, list) else []:
        if not isinstance(entry, dict) or entry.get("game_id") in (None, "") or isinstance(entry.get("game_id"), (dict, list)):
            continue
        call = entry.get("call")
        entries.append(dict(entry, game_id=str(entry["game_id"]),
                            call=call if call is None or isinstance(call, str) else str(call)))
    text = lambda value: value if isinstance(value, str) and value.strip() else None
    return text(raw.get("checked_at")), text(raw.get("note")), entries


def checked_rows(data_dir, entries, live, peaks, today, readings):
    """The hand-checked entries joined with the live watchlist, in call order."""
    first_seen, discovered = {}, {}
    if any(entry["game_id"] not in live for entry in entries):
        first_seen = {row["game_id"]: row["first_seen"] for row in read_csv(Path(data_dir) / "games.csv")}
        discovered = {row["game_id"]: row for row in read_csv(Path(data_dir) / "discovered.csv")}
    order = {call: number for number, call in enumerate(CALLS)}
    checked = []
    for position, entry in enumerate(entries):
        game = live.get(entry["game_id"])
        players = game["players"] if game else None
        seen = game["first_seen"] if game else first_seen.get(entry["game_id"])
        # The same test as analyze.py: found through the platform's lists but not in the index.
        found = discovered.get(entry["game_id"], {})
        unlisted = game.get("unlisted") if game else bool(found) and not found.get("listed")
        before = entry.get("checked_players")
        change = (round((players - before) / before * 100, 1)
                  if players is not None and isinstance(before, (int, float)) and before > 0 else None)
        checked.append(dict(entry, tracked=game is not None, not_tracked=game is None, players=players,
            name=game["name"] if game else entry.get("title"), change_pct=change,
            released_days=released(game) if game else None, days_tracked=game.get("tracked_days") if game else None,
            first_seen=seen, frozen=bool(game and game.get("frozen")),
            **day_facts(seen, peaks(entry["game_id"]), today, players, readings, unlisted),
            _order=(order.get(entry.get("call"), len(CALLS)), position)))
    checked.sort(key=lambda row: row.pop("_order"))
    return checked


def candidate_rows(games, curated_ids, peaks, today, readings):
    """Early games the hand-checked list has not covered, best first by the day-two rule."""
    candidates = []
    for game in games:
        if game["game_id"] in curated_ids or game.get("frozen") or not is_early(game):
            continue
        if not MIN_PLAYERS <= game["players"] <= MAX_PLAYERS:
            continue
        candidates.append(dict(game_id=game["game_id"], name=game["name"], players=game["players"],
            genre=game.get("subgenre") or game.get("genre"), like_pct=game.get("like_pct"),
            first_seen=game.get("first_seen"), released_days=released(game), days_tracked=game.get("tracked_days"),
            **day_facts(game.get("first_seen"), peaks(game["game_id"]), today, game["players"], readings,
                        game.get("unlisted"))))
    candidates.sort(key=sort_key)
    return candidates


def climbing_rows(games, calls, hours):
    """Young games well up on the same hours yesterday, fastest first.

    Hand-checked games stay in, with their call: a rejected game that climbs is the one to look at
    again.
    """
    rows = []
    for game in games:
        if game["game_id"] not in hours or game.get("frozen"):
            continue
        days, tracked = released(game), game.get("tracked_days")
        if not (days <= EARLY_MAX_RELEASED_DAYS if days is not None else tracked is not None and tracked <= EARLY_TRACKED_DAYS):
            continue
        average, before = hours[game["game_id"]]
        ratio = average / before
        if ratio < CLIMB_RATIO or not CLIMB_MIN_PLAYERS <= average <= CLIMB_MAX_PLAYERS:
            continue
        rows.append(dict(game_id=game["game_id"], name=game["name"], players=game["players"],
            average=round(average), average_before=round(before), growth=round(ratio, 2),
            genre=game.get("subgenre") or game.get("genre"), like_pct=game.get("like_pct"),
            released_days=days, days_tracked=tracked, call=calls.get(game["game_id"])))
    rows.sort(key=lambda row: (-row["growth"], row["game_id"]))
    return rows


# Scorecard ----------------------------------------------------------------------------------

def update_log(data_dir, now, checked_at, entries, climbing):
    """Add each new call and each first climbing sighting to the log. Returns every row.

    A call is logged once per check, so replacing curated.json does not lose the old calls.
    """
    path = Path(data_dir) / PICKS_DIR / LOG_FILE
    rows = [{field: row.get(field) or "" for field in LOG_FIELDS} for row in (read_csv(path) if path.exists() else [])]
    known = {(row["game_id"], row["kind"], row["logged_at"]) for row in rows}
    climbed = {row["game_id"] for row in rows if row["kind"] == "climbing"}
    added = []
    at = parse_time(checked_at)
    for entry in entries if at is not None else []:
        key = (entry["game_id"], entry.get("call"), utc_text(at))
        if entry.get("call") in CALLS and key not in known:
            known.add(key)
            added.append(dict(logged_at=key[2], game_id=key[0], kind=key[1], name=entry.get("title") or "",
                              players=entry.get("checked_players") if entry.get("checked_players") is not None else "", ratio=""))
    for row in climbing:
        if row["game_id"] not in climbed:
            added.append(dict(logged_at=utc_text(now), game_id=row["game_id"], kind="climbing", name=row["name"],
                              players=row["players"], ratio=row["growth"]))
    if added:
        rows += [{field: str(row[field]) for field in LOG_FIELDS} for row in added]
        atomic_write(path, csv_text(list(LOG_FIELDS), rows))
    return rows


def scorecard(rows, peaks, today):
    """How logged games did, per kind: the best later day against the best on the day of the log.

    Only finished days after the log count, and a game with none yet is left as waiting. A game
    with no reading on a finished day fell under the floor, or was missed; it counts as no growth.
    """
    result = []
    for kind in (*CALLS, "climbing"):
        members = [row for row in rows if row["kind"] == kind]
        ratios, big = [], 0
        for row in members:
            day = row["logged_at"][:10]
            if next_day(day) >= today:
                continue
            days = peaks(row["game_id"])
            start = max(days.get(day, 0), int(row["players"]) if row["players"].isdigit() else 0)
            if not start:
                continue
            later = max((value for date_, value in days.items() if day < date_ < today), default=0)
            ratios.append(later / start)
            big += later >= SCORE_BIG
        ratios.sort()
        middle = len(ratios) // 2
        median = None if not ratios else ratios[middle] if len(ratios) % 2 else (ratios[middle - 1] + ratios[middle]) / 2
        result.append(dict(kind=kind, logged=len(members), graded=len(ratios),
                           grew=sum(ratio >= PASS_RATIO for ratio in ratios),
                           doubled=sum(ratio >= STRONG_RATIO for ratio in ratios), big=big,
                           median=round(median, 2) if median is not None else None))
    return result


def build(data_dir=config.DATA_DIR, now=None, games=(), fetch=None):
    """The Early picks tab, from the watchlist's games and the daily best players.

    fetch(url, timeout) downloads the Fortnite catalog; None uses the network, False skips it.
    """
    now = now or datetime.now(timezone.utc)
    data_dir = Path(data_dir)
    today = now.astimezone(timezone.utc).date().isoformat()
    dates, daily = read_daily(data_dir)
    valid = {row["timestamp"] for row in read_csv(data_dir / "collections.csv")}
    open_days = read_open_days(data_dir, dates[-1] if dates else None, valid or None)

    def peaks(game_id):
        merged = dict(daily.get(game_id, {}))
        merged.update(open_days.get(game_id, {}))
        return merged

    readings = reading_counter(data_dir, valid)
    games = [dict(game, game_id=str(game["game_id"])) for game in games]
    live = {game["game_id"]: game for game in games}
    checked_at, note, entries = read_curated(data_dir)
    curated_ids = {entry["game_id"] for entry in entries}

    # Each table is built on its own, so a fault in one (a hand-written file, most likely) only
    # empties that table instead of the whole tab.
    try:
        checked = checked_rows(data_dir, entries, live, peaks, today, readings)
    except Exception as error:  # Deliberately broad, as in analyze.py.
        print(f"checked picks skipped: {type(error).__name__}: {error}")
        checked = []
    try:
        candidates = candidate_rows(games, curated_ids, peaks, today, readings)
    except Exception as error:
        print(f"early candidates skipped: {type(error).__name__}: {error}")
        candidates = []
    shown = candidates[:CANDIDATE_CAP]
    try:
        hours = same_hour(data_dir, now, valid)
        climbing = climbing_rows(games, {entry["game_id"]: entry.get("call") for entry in entries}, hours)
    except Exception as error:
        print(f"climbing games skipped: {type(error).__name__}: {error}")
        hours, climbing = {}, []
    try:
        scores = scorecard(update_log(data_dir, now, checked_at, entries, climbing), peaks, today)
    except Exception as error:
        print(f"scorecard skipped: {type(error).__name__}: {error}")
        scores = []
    climbing_cut = max(0, len(climbing) - CLIMB_CAP)
    climbing = climbing[:CLIMB_CAP]
    for row in checked:
        pair = hours.get(row["game_id"])
        row["growth"] = round(pair[0] / pair[1], 2) if pair else None
    listed = {row["game_id"] for row in shown}
    to_match = shown + [row for row in climbing if row["game_id"] not in listed]
    try:
        matches = update_matches(data_dir, now, to_match, fetch, keep_ids=[row["game_id"] for row in candidates])
    except Exception as error:  # A broken matches or state file must not cost the tables.
        print(f"Fortnite matches skipped: {type(error).__name__}: {error}")
        matches = {}
    for row in shown + climbing:
        found = matches.get(row["game_id"])
        row["fortnite"] = (dict(checked=found.get("checked"), count=found.get("count"),
                                examples=found.get("examples") or [], words=found.get("words") or [],
                                newest=found.get("newest"))
                           if isinstance(found, dict) and not needs_match(row, matches) else None)

    passed = ("passed", "passed_strong")
    counts = dict(checked=len(checked), climbing=len(climbing) + climbing_cut, not_tracked=sum(row["not_tracked"] for row in checked),
                  candidates=len(candidates), candidates_passed=sum(row["gate"] in passed for row in candidates),
                  candidates_waiting=sum(row["gate"] == "waiting" for row in candidates),
                  candidates_thin=sum(row["gate"] == "thin" for row in candidates),
                  candidates_unknown=sum(row["gate"] == "unknown" for row in candidates),
                  **{call: sum(row.get("call") == call for row in checked) for call in CALLS})
    return dict(generated_at=utc_text(now), checked_at=checked_at, note=note,
                rule=dict(shortlist_players=SHORTLIST_PLAYERS, pass_ratio=PASS_RATIO, strong_ratio=STRONG_RATIO,
                          early_tracked_days=EARLY_TRACKED_DAYS, early_released_days=EARLY_RELEASED_DAYS,
                          early_max_released_days=EARLY_MAX_RELEASED_DAYS, min_readings=MIN_READINGS,
                          min_players=MIN_PLAYERS, max_players=MAX_PLAYERS, cap=CANDIDATE_CAP, climb_ratio=CLIMB_RATIO,
                          climb_hours=CLIMB_HOURS, climb_min_players=CLIMB_MIN_PLAYERS,
                          climb_max_players=CLIMB_MAX_PLAYERS, score_big=SCORE_BIG),
                checked=checked, climbing=climbing, climbing_cut=climbing_cut, scorecard=scores,
                candidates=shown, candidates_cut=len(candidates) - len(shown), counts=counts)
