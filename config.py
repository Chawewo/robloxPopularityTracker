"""Tracker settings. All timestamps and comparison windows use UTC."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
OUTPUT = ROOT / "dashboard" / "data.json"
HISTORY_OUTPUT = ROOT / "dashboard" / "history.json"
BACKTEST_OUTPUT = ROOT / "dashboard" / "backtest.json"
MODEL_OUTPUT = ROOT / "dashboard" / "model.json"
TRENDS_OUTPUT = ROOT / "dashboard" / "trends.json"
PICKS_OUTPUT = ROOT / "dashboard" / "picks.json"
STATUS_OUTPUT = ROOT / "dashboard" / "status.json"
ENDPOINT = "https://api.rolimons.com/games/v1/gamelist"
MIN_PLAYERS = 1_000  # "Traction" floor; the dashboard's player filter can go down to COLLECT_FLOOR.
# Games below this are not stored. Change it here, or set a COLLECT_FLOOR repository variable
# in GitHub (Settings, Secrets and variables, Actions, Variables), which overrides this value.
# History keeps each day's floor, so changing it never distorts past comparisons.
DEFAULT_COLLECT_FLOOR = 100
MIN_COLLECT_FLOOR = 10  # Below this the list is mostly dormant games and storage grows fast.
# Young games keep this lower floor: a new game's 16+ stage can happen well under 100 players.
YOUNG_FLOOR = 25
YOUNG_DAYS = 120
RECENT_PLACE_ID = 70_000_000_000_000  # Every game created in 2026 so far has an id above this.


def collect_floor(value=None):
    """Read the floor, falling back to the default rather than stopping collection on a typo."""
    text = str(os.environ.get("COLLECT_FLOOR", "") if value is None else value).strip()
    return max(int(text), MIN_COLLECT_FLOOR) if text.isdigit() else DEFAULT_COLLECT_FLOOR


COLLECT_FLOOR = collect_floor()
WINDOWS = (1, 6, 24, 48, 72, 168)
TOLERANCE_MINUTES = 20
WINDOW_TOLERANCE_MINUTES = {1: 20, 6: 90, 24: 180, 48: 180, 72: 180, 168: 180}
RETENTION_DAYS = 30  # Raw snapshots only. Daily peaks in data/daily are kept permanently.
TOP_N = 100  # Display limit per lens; JSON retains all eligible games for sorting.
STALE_MINUTES = 45
PLAY_TIME_MIN_READINGS = 8  # Fewer player counts than this is too thin to estimate minutes per visit.
PLAY_TIME_MAX_MINUTES = 180  # Above this the visit counter is missing visits, so the figure is left blank.
SNAPSHOT_FILE_BYTES = 40 * 1024 * 1024
PUBLISHED_HISTORY_DAYS = 365  # Daily peaks sent to the dashboard for any-length comparisons.

# Roblox enrichment (release dates, genres, engagement). Best effort; see enrich.py.
ENRICH_BATCH = 50  # Roblox rejects larger universeIds lists on /v1/games.
ENRICH_REQUEST_DELAY = 0.15  # Seconds between /v1/games requests.
ENRICH_RESOLVE_DELAY = 1.1  # The place-to-universe endpoint allows 60 requests a minute.
ENRICH_RESOLVE_BUDGET = 45  # New lookups per run; cached forever, so this only slows a backlog.
ENRICH_REFRESH_HOURS = 6  # Per game: a game's details are refreshed once they are this old.
ENRICH_REFRESH_PER_RUN = 600  # Oldest first; new games without details always come before refreshes.
ENRICH_SECONDS = 150
ENRICH_BADGE_BUDGET = 60  # Badge lookups per run, at most once a day per game.
ENRICH_BADGE_DELAY = 0.65  # The badge endpoint allows 100 requests a minute.
ENRICH_GROUP_BUDGET = 6  # The group endpoint allows only 7 requests a minute.
CHART_PAGES = 6
# Roblox's Explore lists differ by device and country, so each scan finds different games.
# Regional hits matter: one of the biggest breakouts this autumn was an Arabic-language game.
DISCOVERY_SCANS = (("computer", "all"), ("high_end_phone", "all"), ("low_end_phone", "all"), ("console", "all"),
                   ("high_end_phone", "br"), ("high_end_phone", "id"), ("high_end_phone", "sa"))
# Every other device and country list is scanned in rotation, DISCOVERY_ROTATE lists a run.
# A Dec 2026 audit found young hits that appeared only on tablet, console or VR lists, or in
# Thailand, Korea, Turkey and elsewhere.
DISCOVERY_DEVICES = ("computer", "high_end_phone", "low_end_phone", "high_end_tablet", "low_end_tablet", "console", "vr")
DISCOVERY_COUNTRIES = ("all", "us", "gb", "br", "mx", "id", "ph", "th", "sa", "de", "fr", "es", "tr", "vn", "jp", "kr")
DISCOVERY_ROTATE = 18
DISCOVERY_DELAY = 0.6  # Seconds between Explore requests.
SCAN_SECONDS = 180  # Time budget for the list scan in one run.
# Search finds the newest games, which are often on no list yet. A few terms a run, in rotation.
SEARCH_TERMS = ("new", "release", "beta", "update", "simulator", "tycoon", "obby", "tower defense", "steal",
                "brainrot", "grow a", "horror", "survive", "escape", "ragdoll", "anime", "fighting", "battlegrounds",
                "rng", "clicker", "idle", "build", "dig", "fishing", "farm", "pets", "egg", "race", "car",
                "roleplay", "story", "hide and seek", "parkour", "sword", "gun", "zombie", "monster", "christmas",
                "winter", "snow", "merge", "drop", "throw", "break", "collect", "upgrade", "mining", "cooking")
SEARCH_PER_RUN = 6
SEARCH_DELAY = 2.0
SEARCH_SECONDS = 40
# Search demand (search_demand.py): once a UTC day, Roblox's search suggestions for every letter,
# digit and these game-name templates, then the best game for each new suggestion. A suggestion
# whose best game is small is a gap: players are typing it and nothing big answers.
SEARCH_DEMAND_TEMPLATES = ("throw", "snipe", "grow a", "steal a", "build a", "ride", "survive", "escape",
                           "+1", "99 days", "99 nights", "7 days", "ragdoll", "raise a", "fake a", "fish", "dig",
                           "cook", "be a", "become", "realistic", "obby but", "for animals", "for brainrots",
                           "tycoon", "simulator", "evolution", "tower defense", "rng", "battlegrounds", "hide",
                           "run a", "find the", "don't", "pet", "egg", "anime", "brainrot", "car", "prison",
                           "christmas", "winter", "snow", "gift")
SEARCH_DEMAND_DELAY = 0.8  # The suggestion endpoint allows about 100 requests a minute.
SEARCH_DEMAND_SECONDS = 120
# Search lookups a day, failed ones included, so a broken endpoint cannot spend the day's quota
# on every run. New suggestions come first; what is left re-checks matches older than
# SEARCH_REFRESH_DAYS, gaps first, because a gap closes when a big game arrives.
SEARCH_RESOLVE_PER_DAY = 40
SEARCH_RESOLVE_DELAY = 1.5
SEARCH_RESOLVE_SECONDS = 90
SEARCH_REFRESH_DAYS = 7
SEARCH_PREFIX_TRIES = 3  # A suggestion prefix failing this often in a UTC day is left until the next day.
SEARCH_BACKOFF_MINUTES = 60  # After suggestions stop on the time budget or a failure streak, wait this long.
SEARCH_GAP_PLAYERS = 500  # A suggestion whose best game has fewer players than this is a gap.
SEARCH_YOUNG_DAYS = 60  # A suggested game created within this many days counts as new.
WATCH_DELAY = 1.0  # Seconds between player-count requests for games Rolimons does not list.
WATCH_SECONDS = 200  # Time budget for reading them; whatever is left is read first next run.
WATCH_DAYS = 14  # Stop reading an unlisted game after this long under the young floor.
WATCH_MAX = 6_000
ICON_BUDGET = 200
# Roblox answers a burst with HTTP 429. Wait this long and try again, up to RATE_LIMIT_TRIES times
# in a row, before ending that step for this run.
RATE_LIMIT_WAIT = 30
RATE_LIMIT_TRIES = 4
FAILURE_STREAK = 5  # Other failures in a row (timeouts, 5xx) that end a step for this run.
FETCH_TIMEOUT = 20  # Seconds for one request.
RESOLVE_SECONDS = 60  # Time budgets for the smaller enrichment steps.
BADGE_SECONDS = 60
GROUP_SECONDS = 20
PLACEHOLDER_RETRY_HOURS = 24  # A game Roblox reported as unavailable is asked about again after this.
UP_AND_COMING_DAYS = 28  # Roblox describes this chart as experiences published in the past 28 days.
# From this date list scanning was wide enough that a first sighting on Up-and-Coming is a fair
# launch estimate. Before it, a first sighting only says when scanning began.
SCAN_SETTLED = "2026-11-10"
# Scanning widened to every device and country on Dec 16, 2026, which found many established games
# for the first time. A first sighting on a newly added list counts as a launch only from here.
WIDE_SCAN_SETTLED = "2026-12-19"
LISTED_HOURS = 24  # An unlisted game missing from a run stays on the dashboard this long, marked as older.
FROZEN_DAYS = 4  # Identical daily peaks this many days running means a stale count, usually a game taken down.
