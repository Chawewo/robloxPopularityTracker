"""Tests for search demand: daily suggestion snapshots, lookups, gaps and new games, genre charts."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlparse

import charts
import config
import search_demand
from collect import atomic_write, csv_text, read_csv
from search_demand import MATCH_FIELDS, SUGGESTION_FIELDS


class Clock:
    """Fake time: pausing moves it forward, so time budgets can be tested without waiting."""
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def pause(self, seconds):
        self.now += seconds


class FakeRoblox:
    """Answers the three endpoints this module uses and records every request."""
    def __init__(self, games=None, created=None):
        self.calls = []
        self.games = games or {}  # query -> list of contents for omni-search
        self.created = created or {}  # universe id -> created stamp

    def kind(self, url):
        if "games-autocomplete" in url:
            return "suggest"
        if "omni-search" in url:
            return "search"
        return "details"

    def asked(self, kind):
        return [url for url in self.calls if self.kind(url) == kind]

    def __call__(self, url):
        self.calls.append(url)
        kind = self.kind(url)
        if kind == "suggest":
            prefix = unquote(url.rsplit("/", 1)[1])
            return dict(prefix=prefix, entries=[dict(type=1, searchQuery=f"{prefix} game {n}") for n in range(1, 4)])
        if kind == "search":
            query = parse_qs(urlparse(url).query)["searchQuery"][0]
            return dict(searchResults=[dict(contentGroupType="Game", contents=[game]) for game in self.games.get(query, [])])
        ids = parse_qs(urlparse(url).query)["universeIds"][0].split(",")
        return dict(data=[dict(id=int(key), created=self.created[key]) for key in ids if key in self.created])


def game(place, universe, name, players, sponsored=False):
    return dict(rootPlaceId=place, universeId=universe, name=name, playerCount=players, isSponsored=sponsored,
                contentType="Game")


class Workspace(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        self.clock = Clock()

    def write_suggestions(self, day, rows):
        atomic_write(self.root / "search" / f"{day}.csv", csv_text(SUGGESTION_FIELDS, [
            dict(prefix=prefix, position=position, query=query) for prefix, position, query in rows]))

    def write_matches(self, rows):
        atomic_write(self.root / "search_matches.csv", csv_text(MATCH_FIELDS, [
            dict.fromkeys(MATCH_FIELDS, "") | row for row in rows]))


class SnapshotTests(Workspace):
    def test_every_prefix_is_saved_once_with_its_rank(self):
        fake = FakeRoblox()
        counts = search_demand.run(self.now, self.root, fake, self.clock.pause, self.clock)
        prefixes = search_demand.prefixes()
        self.assertEqual(len(fake.asked("suggest")), len(prefixes))
        self.assertEqual(counts["asked"], len(prefixes))
        path = self.root / "search" / "2026-12-15.csv"
        self.assertEqual(path.read_text(encoding="utf-8").splitlines()[0], "prefix,position,query")
        rows = read_csv(path)
        self.assertEqual(rows[0], dict(prefix="a", position="1", query="a game 1"))
        self.assertEqual(len(rows), 3 * len(prefixes))

    def test_letters_digits_and_templates_are_all_asked(self):
        prefixes = search_demand.prefixes()
        for prefix in ("a", "z", "0", "9", "build a", "+1", "don't"):
            self.assertIn(prefix, prefixes)
        self.assertEqual(len(prefixes), len(set(prefixes)))

    def test_templates_are_sent_as_one_path_segment(self):
        fake = FakeRoblox()
        search_demand.run(self.now, self.root, fake, self.clock.pause, self.clock)
        self.assertTrue(any(url.endswith("/build%20a") for url in fake.calls))
        self.assertTrue(any(url.endswith("/%2B1") for url in fake.calls))
        self.assertTrue(any(url.endswith("/don%27t") for url in fake.calls))

    def test_a_complete_day_is_not_asked_again_until_the_next_day(self):
        fake = FakeRoblox()
        search_demand.run(self.now, self.root, fake, self.clock.pause, self.clock)
        before = len(fake.asked("suggest"))
        search_demand.run(self.now + timedelta(hours=3), self.root, fake, self.clock.pause, self.clock)
        self.assertEqual(len(fake.asked("suggest")), before)
        search_demand.run(self.now + timedelta(days=1), self.root, fake, self.clock.pause, self.clock)
        self.assertEqual(len(fake.asked("suggest")), 2 * before)
        self.assertTrue((self.root / "search" / "2026-12-16.csv").exists())

    def test_a_day_cut_short_is_finished_by_the_next_run(self):
        fake, broken = FakeRoblox(), {"b", "c"}

        def fetch(url):
            if "games-autocomplete" in url and unquote(url.rsplit("/", 1)[1]) in broken:
                raise HTTPError(url, 500, "broken", {}, None)
            return fake(url)
        search_demand.snapshot(self.now, self.root, fetch, self.clock.pause, self.clock)
        saved = {row["prefix"] for row in read_csv(self.root / "search" / "2026-12-15.csv")}
        self.assertNotIn("b", saved)
        broken.clear()
        fake.calls.clear()
        search_demand.snapshot(self.now, self.root, fetch, self.clock.pause, self.clock)
        self.assertEqual(sorted(unquote(url.rsplit("/", 1)[1]) for url in fake.calls), ["b", "c"])
        rows = read_csv(self.root / "search" / "2026-12-15.csv")
        self.assertEqual([row["prefix"] for row in rows[:9]], ["a"] * 3 + ["b"] * 3 + ["c"] * 3)

    def test_suggestions_are_lowercased_and_deduplicated(self):
        rows = search_demand.suggestion_rows("s", dict(entries=[
            dict(searchQuery="Steal A Brainrot"), dict(searchQuery="steal  a brainrot"), dict(searchQuery=""),
            dict(searchQuery="Snipe For Animals")]))
        self.assertEqual([(row["position"], row["query"]) for row in rows], [(1, "steal a brainrot"), (2, "snipe for animals")])
        self.assertIsNone(search_demand.suggestion_rows("s", dict(results=[])))

    def test_rate_limits_are_waited_out_with_patience(self):
        fake, limits = FakeRoblox(), [2]

        def fetch(url):
            if limits[0]:
                limits[0] -= 1
                raise HTTPError(url, 429, "busy", {}, None)
            return fake(url)
        with patch.object(config, "SEARCH_DEMAND_TEMPLATES", ()):
            asked, _ = search_demand.snapshot(self.now, self.root, fetch, self.clock.pause, self.clock)
        self.assertEqual(asked, 36)
        self.assertGreaterEqual(self.clock(), 2 * config.RATE_LIMIT_WAIT)

    def test_a_steady_rate_limit_ends_at_the_budget_without_raising(self):
        def fetch(url):
            raise HTTPError(url, 429, "busy", {}, None)
        counts = search_demand.run(self.now, self.root, fetch, self.clock.pause, self.clock)
        self.assertEqual(counts["asked"], 0)
        self.assertNotIn("snapshot_error", counts)
        self.assertLessEqual(self.clock(), config.SEARCH_DEMAND_SECONDS + config.RATE_LIMIT_WAIT)
        self.assertFalse((self.root / "search").exists())

    def test_an_unexpected_error_is_reported_not_raised(self):
        def fetch(url):
            raise RuntimeError("boom")
        counts = search_demand.run(self.now, self.root, fetch, self.clock.pause, self.clock)
        self.assertIn("RuntimeError", counts["snapshot_error"])

    def asked_prefixes(self, fake):
        return [unquote(url.rsplit("/", 1)[1]) for url in fake.asked("suggest")]

    def test_a_prefix_with_no_suggestions_is_done_for_the_day(self):
        fake = FakeRoblox()

        def fetch(url):
            answer = fake(url)
            return dict(entries=[]) if url.endswith("/q") else answer
        search_demand.snapshot(self.now, self.root, fetch, self.clock.pause, self.clock)
        fake.calls.clear()
        self.assertEqual(search_demand.snapshot(self.now + timedelta(hours=2), self.root, fetch, self.clock.pause, self.clock), (0, 0))
        self.assertEqual(fake.calls, [])
        search_demand.snapshot(self.now + timedelta(days=1), self.root, fetch, self.clock.pause, self.clock)
        self.assertIn("q", self.asked_prefixes(fake))

    def test_a_failing_prefix_is_tried_a_few_times_a_day(self):
        fake, failed = FakeRoblox(), []

        def fetch(url):
            if url.endswith("/b"):
                failed.append(url)
                raise HTTPError(url, 500, "broken", {}, None)
            return fake(url)
        for hour in range(config.SEARCH_PREFIX_TRIES + 2):
            search_demand.snapshot(self.now + timedelta(hours=hour), self.root, fetch, self.clock.pause, self.clock)
        self.assertEqual(len(failed), config.SEARCH_PREFIX_TRIES)
        state = search_demand.load_state(self.root, "2026-12-15")
        self.assertEqual(state["failed"], {"b": config.SEARCH_PREFIX_TRIES})
        self.assertIsNone(state["stopped_at"])  # One bad prefix is no reason to back off.

    def test_after_a_stop_suggestions_are_tried_once_an_hour(self):
        calls = []

        def limited(url):
            calls.append(url)
            raise HTTPError(url, 429, "busy", {}, None)
        search_demand.snapshot(self.now, self.root, limited, self.clock.pause, self.clock)
        self.assertTrue(calls)
        self.assertEqual(search_demand.load_state(self.root, "2026-12-15")["stopped_at"], "2026-12-15T12:00:00Z")
        calls.clear()
        search_demand.snapshot(self.now + timedelta(minutes=30), self.root, limited, self.clock.pause, self.clock)
        self.assertEqual(calls, [])
        fake = FakeRoblox()
        search_demand.snapshot(self.now + timedelta(minutes=61), self.root, fake, self.clock.pause, self.clock)
        self.assertEqual(len(fake.asked("suggest")), len(search_demand.prefixes()))
        self.assertIsNone(search_demand.load_state(self.root, "2026-12-15")["stopped_at"])

    def test_a_failure_streak_also_backs_off(self):
        calls = []

        def broken(url):
            calls.append(url)
            raise HTTPError(url, 500, "broken", {}, None)
        search_demand.snapshot(self.now, self.root, broken, self.clock.pause, self.clock)
        self.assertEqual(len(calls), config.FAILURE_STREAK)
        search_demand.snapshot(self.now + timedelta(minutes=59), self.root, broken, self.clock.pause, self.clock)
        self.assertEqual(len(calls), config.FAILURE_STREAK)
        search_demand.snapshot(self.now + timedelta(minutes=60), self.root, broken, self.clock.pause, self.clock)
        self.assertEqual(len(calls), 2 * config.FAILURE_STREAK)

    def test_yesterdays_state_or_a_damaged_one_starts_afresh(self):
        atomic_write(self.root / search_demand.STATE_FILE, '{"date": "2026-12-14", "empty": ["a"], "lookups": 40}')
        self.assertEqual(search_demand.load_state(self.root, "2026-12-15"),
                         dict(date="2026-12-15", empty=[], failed={}, stopped_at=None, lookups=0))
        atomic_write(self.root / search_demand.STATE_FILE, "not json")
        self.assertEqual(search_demand.load_state(self.root, "2026-12-15")["lookups"], 0)


class ResolveTests(Workspace):
    def test_the_first_organic_game_is_the_match(self):
        self.write_suggestions("2026-12-15", [("s", 1, "snipe for animals")])
        fake = FakeRoblox(games={"snipe for animals": [game(1, 10, "Ad", 99_000, sponsored=True), game(2, 20, "Snipe", 170_000)]},
                          created={"20": "2026-11-20T10:00:00.123Z"})
        self.assertEqual(search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock), 1)
        row = read_csv(self.root / "search_matches.csv")[0]
        self.assertEqual(list(row), MATCH_FIELDS)
        self.assertEqual((row["root_place_id"], row["universe_id"], row["name"], row["players"], row["created"]),
                         ("2", "20", "Snipe", "170000", "2026-11-20T10:00:00Z"))
        self.assertEqual(row["resolved_at"], "2026-12-15T12:00:00Z")

    def test_a_query_with_no_game_is_recorded_and_never_asked_again(self):
        self.write_suggestions("2026-12-15", [("a", 1, "ajedrez")])
        fake = FakeRoblox()
        search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock)
        search_demand.resolve(self.now + timedelta(days=1), self.root, fake, self.clock.pause, self.clock)
        self.assertEqual(len(fake.asked("search")), 1)
        self.assertEqual(read_csv(self.root / "search_matches.csv")[0]["root_place_id"], "")

    def test_a_failed_lookup_is_tried_again_later(self):
        self.write_suggestions("2026-12-15", [("a", 1, "adopt me")])

        def broken(url):
            raise HTTPError(url, 500, "broken", {}, None)
        self.assertEqual(search_demand.resolve(self.now, self.root, broken, self.clock.pause, self.clock), 0)
        fake = FakeRoblox(games={"adopt me": [game(5, 50, "Adopt Me!", 300_000)]})
        self.assertEqual(search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock), 1)

    def test_a_query_from_two_prefixes_is_looked_up_once(self):
        self.write_suggestions("2026-12-15", [("a", 2, "anime ragdoll"), ("anime", 1, "anime ragdoll")])
        fake = FakeRoblox()
        search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock)
        self.assertEqual(len(fake.asked("search")), 1)

    def test_known_queries_are_skipped_and_the_daily_budget_is_shared_by_runs(self):
        self.write_suggestions("2026-12-15", [("a", position, f"query {position}") for position in range(1, 8)])
        self.write_matches([dict(query="query 1", resolved_at="2026-12-01T00:00:00Z")])
        fake = FakeRoblox()
        with patch.object(config, "SEARCH_RESOLVE_PER_DAY", 3):
            self.assertEqual(search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock), 3)
            self.assertEqual(search_demand.resolve(self.now + timedelta(hours=1), self.root, fake, self.clock.pause, self.clock), 0)
            self.assertEqual(search_demand.resolve(self.now + timedelta(days=1), self.root, fake, self.clock.pause, self.clock), 3)
        asked = [parse_qs(urlparse(url).query)["searchQuery"][0] for url in fake.asked("search")]
        self.assertEqual(asked, ["query 2", "query 3", "query 4", "query 5", "query 6", "query 7"])

    def test_the_best_ranked_suggestions_are_looked_up_first(self):
        self.write_suggestions("2026-12-15", [("a", 1, "a1"), ("a", 2, "a2"), ("b", 1, "b1")])
        fake = FakeRoblox()
        with patch.object(config, "SEARCH_RESOLVE_PER_DAY", 2):
            search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock)
        self.assertEqual([parse_qs(urlparse(url).query)["searchQuery"][0] for url in fake.asked("search")], ["a1", "b1"])

    def test_failed_and_odd_lookups_count_against_the_daily_budget(self):
        self.write_suggestions("2026-12-15", [("a", position, f"query {position}") for position in range(1, 11)])
        calls = []

        def broken(url):
            calls.append(url)
            if "query%201" in url:
                return dict(unexpected=True)
            raise HTTPError(url, 500, "broken", {}, None)
        with patch.object(config, "SEARCH_RESOLVE_PER_DAY", 3):
            for hour in range(4):
                search_demand.resolve(self.now + timedelta(hours=hour), self.root, broken, self.clock.pause, self.clock)
            self.assertEqual(len(calls), 3)
            search_demand.resolve(self.now + timedelta(days=1), self.root, broken, self.clock.pause, self.clock)
            self.assertEqual(len(calls), 6)
        self.assertFalse((self.root / "search_matches.csv").exists())

    def test_spare_lookups_refresh_week_old_matches_gaps_first(self):
        self.write_suggestions("2026-12-15", [("a", 1, "big old"), ("a", 2, "gap old"), ("a", 3, "gap recent"),
                                              ("a", 4, "brand new")])
        self.write_matches([
            dict(query="big old", resolved_at="2026-12-01T00:00:00Z", root_place_id="1", universe_id="10", name="Big",
                 players="90000", created="2026-01-01T00:00:00Z"),
            dict(query="gap old", resolved_at="2026-12-07T00:00:00Z", root_place_id="2", universe_id="20", name="Tiny",
                 players="40", created="2026-02-02T00:00:00Z"),
            dict(query="gap recent", resolved_at="2026-12-10T00:00:00Z", root_place_id="", players="0"),
        ])
        fake = FakeRoblox(games={"gap old": [game(3, 30, "Now Big", 70_000)], "big old": [game(1, 10, "Big", 95_000)]},
                          created={"30": "2026-12-01T00:00:00Z"})
        with patch.object(config, "SEARCH_RESOLVE_PER_DAY", 2):
            self.assertEqual(search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock), 2)
        asked = [parse_qs(urlparse(url).query)["searchQuery"][0] for url in fake.asked("search")]
        self.assertEqual(asked, ["brand new", "gap old"])  # New first, then the stale gap before the stale big game.
        rows = {row["query"]: row for row in read_csv(self.root / "search_matches.csv")}
        self.assertEqual((rows["gap old"]["name"], rows["gap old"]["players"], rows["gap old"]["created"],
                          rows["gap old"]["resolved_at"]), ("Now Big", "70000", "2026-12-01T00:00:00Z", "2026-12-15T12:00:00Z"))
        self.assertEqual(rows["big old"]["resolved_at"], "2026-12-01T00:00:00Z")
        with patch.object(config, "SEARCH_RESOLVE_PER_DAY", 3):
            search_demand.resolve(self.now + timedelta(hours=1), self.root, fake, self.clock.pause, self.clock)
        rows = {row["query"]: row for row in read_csv(self.root / "search_matches.csv")}
        # A release date already known is kept rather than asked for again.
        self.assertEqual((rows["big old"]["players"], rows["big old"]["created"]), ("95000", "2026-01-01T00:00:00Z"))
        self.assertEqual(len(fake.asked("details")), 1)

    def test_lookups_stop_at_the_time_budget(self):
        self.write_suggestions("2026-12-15", [("a", position, f"query {position}") for position in range(1, 41)])
        fake = FakeRoblox()
        with patch.object(config, "SEARCH_RESOLVE_SECONDS", 10):
            done = search_demand.resolve(self.now, self.root, fake, self.clock.pause, self.clock)
        self.assertLess(done, 40)
        self.assertEqual(len(read_csv(self.root / "search_matches.csv")), done)


class SummaryTests(Workspace):
    def setUp(self):
        super().setUp()
        self.write_suggestions("2026-12-15", [("s", 1, "snipe for animals"), ("a", 1, "adopt me"), ("g", 2, "gilla"),
                                              ("a", 3, "ajedrez"), ("s", 4, "snipe for brainrots"), ("x", 5, "unknown")])
        self.write_matches([
            dict(query="snipe for animals", root_place_id="2", name="Snipe For Animals", players="170000", created="2026-11-20T00:00:00Z"),
            dict(query="snipe for brainrots", root_place_id="2", name="Snipe For Animals", players="170000"),
            dict(query="adopt me", root_place_id="5", name="Adopt Me!", players="300000", created="2017-07-14T00:00:00Z"),
            dict(query="gilla", root_place_id="7", name="Gilla", players="80", created=""),
            dict(query="ajedrez", root_place_id="", name="", players="0"),
        ])
        self.details = {"7": dict(game_id="7", created="2026-11-24T00:00:00Z")}
        self.daily = (["2026-12-13", "2026-12-14"], {"2": {"2026-12-13": 150_000, "2026-12-14": 160_000},
                                                     "7": {"2026-12-13": 2_000}})

    def test_new_games_come_from_details_or_the_match_one_entry_each(self):
        block = search_demand.summary(self.root, "2026-12-15", self.details, self.daily)
        self.assertEqual(block["date"], "2026-12-15")
        self.assertEqual(block["new_young"], [
            dict(query="snipe for animals", game_id="2", name="Snipe For Animals", created="2026-11-20", peak=160_000),
            dict(query="gilla", game_id="7", name="Gilla", created="2026-11-24", peak=2_000)])

    def test_an_untracked_young_game_has_no_peak(self):
        block = search_demand.summary(self.root, "2026-12-15", self.details, ([], {}))
        self.assertIsNone(block["new_young"][0]["peak"])

    def test_gaps_are_small_or_missing_games_in_rank_order(self):
        block = search_demand.summary(self.root, "2026-12-15", self.details, self.daily)
        # Gilla's tracked peak is from an older day, so its count at lookup is used.
        self.assertEqual(block["gaps"], [dict(query="gilla", best_name="Gilla", best_players=80),
                                         dict(query="ajedrez", best_name=None, best_players=0)])
        self.assertEqual(block["gap_count"], 2)

    def test_a_tracked_count_on_the_latest_day_replaces_the_lookup_count(self):
        daily = (["2026-12-14"], {"5": {"2026-12-14": 300}})
        block = search_demand.summary(self.root, "2026-12-15", self.details, daily)
        self.assertIn(dict(query="adopt me", best_name="Adopt Me!", best_players=300), block["gaps"])

    def test_the_newest_file_up_to_today_is_used(self):
        self.write_suggestions("2026-12-16", [("a", 1, "adopt me")])
        self.assertEqual(search_demand.summary(self.root, "2026-12-15", self.details, self.daily)["date"], "2026-12-15")
        self.assertEqual(search_demand.summary(self.root, "2026-12-20", self.details, self.daily)["date"], "2026-12-16")

    def test_no_suggestions_yet_gives_an_empty_block(self):
        empty = Path(tempfile.mkdtemp(dir=self.root))
        self.assertEqual(search_demand.summary(empty, "2026-12-15", {}, ([], {})),
                         dict(date=None, new_young=[], gaps=[], gap_count=0))


class GenreChartTests(unittest.TestCase):
    def setUp(self):
        delay, config.DISCOVERY_DELAY = config.DISCOVERY_DELAY, 0
        self.addCleanup(setattr, config, "DISCOVERY_DELAY", delay)

    def test_genre_lists_keep_ranks_on_the_worldwide_device_lists_only(self):
        page = dict(sorts=[dict(sortId="trending-in-rpg", games=[dict(rootPlaceId=1, universeId=10)]),
                           dict(sortId="trending-music-experiences", games=[dict(rootPlaceId=2, universeId=20)])])
        positions, _, _ = charts.scan(lambda url: page, lambda _: None, [("computer", "all"), ("console", "all"),
                                                                       ("high_end_phone", "br")])
        self.assertEqual(positions, {("trending-in-rpg", "1"): (1, "10")})

    def test_named_charts_still_count(self):
        self.assertTrue(charts.is_chart("up-and-coming"))
        self.assertTrue(charts.is_chart("trending-in-survival"))
        self.assertFalse(charts.is_chart("top-playing-now"))
        self.assertFalse(charts.is_chart(None))


if __name__ == "__main__":
    unittest.main()
