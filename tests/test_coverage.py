"""Tests for the December 2026 coverage fixes: rate limits, rotation, search and visibility."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError

import analyze
import charts
import config
import discover
import enrich
from analyze import build, is_frozen, launch_days
from collect import read_csv, save_snapshot


class Clock:
    """Fake time: pausing moves it forward, so time budgets can be tested without waiting."""
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def pause(self, seconds):
        self.now += seconds


def limited(url):
    raise HTTPError(url, 429, "busy", {}, None)


class PatienceTests(unittest.TestCase):
    def test_a_rate_limit_is_waited_out_then_the_request_succeeds(self):
        clock, calls = Clock(), []

        def call():
            calls.append(clock())
            if len(calls) < 3:
                raise HTTPError("u", 429, "busy", {}, None)
            return {"ok": 1}
        self.assertEqual(enrich.patient(call, clock.pause, 1000, clock), {"ok": 1})
        self.assertEqual(calls, [0, config.RATE_LIMIT_WAIT, 2 * config.RATE_LIMIT_WAIT])

    def test_a_steady_rate_limit_ends_the_step_instead_of_looping(self):
        clock = Clock()
        with self.assertRaises(enrich.OutOfTime):
            enrich.patient(lambda: limited("u"), clock.pause, 10_000, clock)
        self.assertLessEqual(clock(), (config.RATE_LIMIT_TRIES + 1) * config.RATE_LIMIT_WAIT)

    def test_other_failures_skip_one_item_and_carry_on(self):
        clock = Clock()

        def call(item):
            if item == 2:
                raise HTTPError("u", 500, "broken", {}, None)
            return item * 10
        self.assertEqual(list(enrich.paced([1, 2, 3], call, clock.pause, 1, 100, clock)), [(1, 10), (2, None), (3, 30)])

    def test_the_time_budget_stops_a_long_list(self):
        clock = Clock()
        done = list(enrich.paced(range(100), lambda item: item, clock.pause, 10, 35, clock))
        self.assertEqual(len(done), 4)


class RotationTests(unittest.TestCase):
    def test_rotation_wraps_and_returns_the_next_cursor(self):
        self.assertEqual(discover.rotation([1, 2, 3, 4, 5], 3, 4), ([4, 5, 1, 2], 2))
        self.assertEqual(discover.rotation([], 3, 4), ([], 0))

    def test_every_device_and_country_list_is_reached_in_turn(self):
        state, reached = {}, set()
        everything = {(device, country) for device in config.DISCOVERY_DEVICES for country in config.DISCOVERY_COUNTRIES}
        total = len(discover.rotating_lists())
        for _ in range(total // config.DISCOVERY_ROTATE + 2):
            lists = discover.scan_plan(state)
            reached.update(lists)
            state["scan_cursor"] = discover.advance(state.get("scan_cursor", 0), len(lists) - len(config.DISCOVERY_SCANS), total)
            self.assertEqual(lists[:len(config.DISCOVERY_SCANS)], list(config.DISCOVERY_SCANS))
        self.assertEqual(reached, everything)

    def test_a_scan_cut_short_resumes_at_the_first_list_it_missed(self):
        clock, root = Clock(), Path(tempfile.mkdtemp())
        calls = []

        def fetch(url):
            calls.append(url)
            if len(calls) > len(config.DISCOVERY_SCANS) + 3:
                clock.now += 10_000  # The scan's time budget runs out after three rotating lists.
            if "omni-search" in url:
                return dict(searchResults=[])
            return dict(sorts=[]) if "get-sorts" in url else dict(data=[])
        discover.discover({}, datetime(2026, 12, 15, tzinfo=timezone.utc), root, fetch, clock.pause, clock)
        state = json.loads((root / "discovery_state.json").read_text())
        self.assertEqual(state["scan_cursor"], 4)


class ScanTests(unittest.TestCase):
    def test_a_failed_list_does_not_end_the_scan(self):
        clock = Clock()

        def fetch(url):
            if "device=computer&" in url:
                raise HTTPError(url, 500, "broken", {}, None)
            return dict(sorts=[dict(sortId="top-trending", games=[dict(rootPlaceId=7, universeId=70, playerCount=900)])])
        _, seen, stats = charts.scan(fetch, clock.pause, [("computer", "all"), ("console", "all")], clock)
        self.assertIn("7", seen)
        self.assertEqual(stats, dict(attempted=2, succeeded=1))

    def test_a_game_with_no_universe_id_is_ignored(self):
        clock = Clock()
        page = dict(sorts=[dict(sortId="top-trending", games=[dict(rootPlaceId=7, universeId=None, playerCount=900)])])
        self.assertEqual(charts.scan(lambda url: page, clock.pause, [("console", "all")], clock)[1], {})

    def test_only_worldwide_computer_and_phone_lists_set_chart_ranks(self):
        clock = Clock()
        page = dict(sorts=[dict(sortId="top-trending", games=[dict(rootPlaceId=7, universeId=70, playerCount=900)])])
        positions, _, _ = charts.scan(lambda url: page, clock.pause, [("console", "all"), ("high_end_phone", "kr")], clock)
        self.assertEqual(positions, {})


class SearchTests(unittest.TestCase):
    def test_search_results_become_found_games(self):
        clock = Clock()
        payload = dict(searchResults=[dict(contents=[dict(universeId=90, rootPlaceId=9, name="New thing", playerCount=1200),
                                                     dict(universeId=91, rootPlaceId=10, isSponsored=True)])])
        found, asked = discover.search(lambda url: payload, clock.pause, ["new"], clock)
        self.assertEqual((list(found), asked), (["9"], 1))
        self.assertEqual(found["9"]["players"], 1200)


class ReadOrderTests(unittest.TestCase):
    def row(self, game_id, last_read="", created="2026-12-01T00:00:00Z"):
        return dict.fromkeys(discover.FIELDS, "") | dict(game_id=game_id, universe_id=game_id + "0", last_read=last_read, created=created)

    def test_listed_games_are_skipped_unless_their_date_is_missing(self):
        watching = [self.row("1"), self.row("2", created=""), self.row("3")]
        seen = {"1": {}, "2": {}}
        self.assertEqual([row["game_id"] for row in discover.read_order(watching, seen)], ["2", "3"])

    def test_the_longest_unread_go_first_so_none_are_skipped_for_good(self):
        watching = [self.row("1", "2026-12-15T10:00:00Z"), self.row("2", "2026-12-15T08:00:00Z"), self.row("3")]
        self.assertEqual([row["game_id"] for row in discover.read_order(watching, {})], ["3", "2", "1"])


class Workspace(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        self.clock = Clock()

    def run_discovery(self, page, live, now=None, listed=None):
        def fetch(url):
            if "get-sorts" in url:
                return dict(sorts=page)
            if "omni-search" in url:
                return dict(searchResults=[])
            if "/v1/games?" in url:
                ids = url.split("=")[1].split(",")
                return dict(data=[dict(id=int(uid), name=f"Live {uid}", playing=live[uid], visits=10, created="2026-12-01T00:00:00Z")
                                  for uid in ids if uid in live])
            return dict(data=[])
        return discover.discover(listed or {}, now or self.now, self.root, fetch, self.clock.pause, self.clock)


class DiscoveryRunTests(Workspace):
    def sort(self, *games):
        return [dict(sortId="top-trending", games=[dict(rootPlaceId=game_id, universeId=game_id * 10, name=f"G{game_id}", playerCount=players)
                                                   for game_id, players in games])]

    def test_a_watched_game_off_every_list_is_still_read(self):
        self.run_discovery(self.sort((2, 800)), {"20": 800})
        later = self.now + timedelta(hours=1)
        found = self.run_discovery(self.sort((3, 900)), {"20": 750, "30": 900}, later)
        self.assertEqual(found["2"][1], 750)

    def test_reads_are_logged_and_the_state_is_saved(self):
        self.run_discovery(self.sort((2, 800)), {"20": 800})
        coverage = read_csv(self.root / "coverage.csv")[0]
        self.assertEqual(coverage["read_wanted"], coverage["read_done"])
        state = json.loads((self.root / "discovery_state.json").read_text())
        self.assertIn("scan_cursor", state)
        self.assertIn("search_cursor", state)

    def test_an_empty_scan_still_reads_the_watchlist(self):
        self.run_discovery(self.sort((2, 800)), {"20": 800})
        later = self.now + timedelta(hours=1)
        self.assertEqual(self.run_discovery([], {"20": 640}, later)["2"][1], 640)

    def test_a_release_date_from_enrichment_counts_for_the_young_floor(self):
        (self.root / "details.csv").write_text("game_id,created\n4,2026-12-01T00:00:00Z\n", encoding="utf-8")
        self.run_discovery(self.sort((4, 800)), {})
        rows = {row["game_id"]: row for row in read_csv(self.root / "discovered.csv")}
        rows["4"]["created"] = ""
        later = self.now + timedelta(hours=1)
        found = self.run_discovery(self.sort((4, 40)), {}, later)
        self.assertIn("4", found)


class VisibilityTests(Workspace):
    def snapshot(self, minutes, games, extra=None):
        save_snapshot({"games": {str(k): [f"G{k}", v, ""] for k, v in games.items()}},
                      self.now + timedelta(minutes=minutes), self.root, extra={str(k): [f"U{k}", v, ""] for k, v in (extra or {}).items()})

    def discovered(self, *rows):
        (self.root / "discovered.csv").write_text("game_id,universe_id,name,first_chart,listed,first_up_and_coming\n"
                                                  + "".join(f"{row}\n" for row in rows), encoding="utf-8")

    def test_an_unlisted_game_missed_in_one_run_stays_visible_and_marked(self):
        self.snapshot(-60, {1: 900}, extra={2: 5000})
        self.snapshot(0, {1: 900})
        (self.root / "discovered.csv").write_text("game_id,universe_id,name,first_chart,listed,last_read\n"
                                                  "2,20,U2,2026-12-14,,2026-12-15T11:00:00Z\n", encoding="utf-8")
        rows = {row["game_id"]: row for row in build(self.root, self.now)[0]["games"]}
        self.assertEqual((rows["2"]["players"], rows["2"]["in_latest"]), (5000, False))
        self.assertTrue(rows["1"]["in_latest"])

    def test_a_rolimons_game_missing_from_a_run_is_under_the_floor_and_leaves(self):
        self.snapshot(-60, {1: 900, 3: 700})
        self.snapshot(0, {1: 900})
        self.assertNotIn("3", {row["game_id"] for row in build(self.root, self.now)[0]["games"]})

    def test_an_unlisted_game_a_later_reading_left_out_leaves(self):
        self.snapshot(-60, {1: 900}, extra={2: 5000})
        self.snapshot(0, {1: 900})
        stamp = (self.now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        (self.root / "discovered.csv").write_text("game_id,universe_id,name,first_chart,listed,last_excluded\n"
                                                  f"2,20,U2,2026-12-14,,{stamp}\n", encoding="utf-8")
        self.assertNotIn("2", {row["game_id"] for row in build(self.root, self.now)[0]["games"]})

    def test_a_partial_scan_keeps_the_charts_it_missed(self):
        charts.write_positions(self.now - timedelta(hours=6), self.root, {("top-trending", "1"): (1, "10"), ("up-and-coming", "2"): (1, "20")})
        charts.write_positions(self.now, self.root, {("up-and-coming", "3"): (1, "30")})
        ranks = analyze.chart_positions(self.root)[0]
        self.assertEqual((dict(ranks["1"]), "2" in ranks, dict(ranks["3"])), ({"top-trending": 1}, False, {"up-and-coming": 1}))

    def test_only_the_newest_scan_sets_current_chart_ranks(self):
        charts.write_positions(self.now - timedelta(hours=6), self.root, {("top-trending", "1"): (1, "10"), ("top-trending", "2"): (2, "20")})
        charts.write_positions(self.now, self.root, {("top-trending", "2"): (1, "20")})
        ranks = analyze.chart_positions(self.root)[0]
        self.assertEqual((dict(ranks["2"]), "1" in ranks), ({"top-trending": 1}, False))

    def test_an_unlisted_game_unseen_for_a_day_leaves(self):
        self.snapshot(-1500, {1: 900}, extra={2: 5000})
        self.snapshot(0, {1: 900})
        self.discovered("2,20,U2,2026-12-14,,")
        self.assertNotIn("2", {row["game_id"] for row in build(self.root, self.now)[0]["games"]})


class LaunchTests(unittest.TestCase):
    now = datetime(2026, 12, 25, tzinfo=timezone.utc)

    def test_created_is_used_when_there_is_no_later_evidence(self):
        self.assertEqual(launch_days(5, {}, self.now), 5)

    def test_a_late_first_day_on_up_and_coming_beats_an_old_created_date(self):
        self.assertEqual(launch_days(400, dict(first_up_and_coming="2026-12-20", found_on="core"), self.now), 5)

    def test_sightings_before_scanning_settled_do_not_count(self):
        self.assertEqual(launch_days(400, dict(first_up_and_coming="2026-11-08"), self.now), 400)

    def test_a_list_added_when_scanning_widened_counts_only_after_a_full_rotation(self):
        self.assertEqual(launch_days(400, dict(first_up_and_coming="2026-12-16", found_on="rotation"), self.now), 400)
        self.assertEqual(launch_days(400, dict(first_up_and_coming="2026-12-21", found_on="search"), self.now), 4)

    def test_a_game_made_within_the_chart_window_keeps_its_created_date(self):
        self.assertEqual(launch_days(12, dict(first_up_and_coming="2026-12-25", found_on="core"), self.now), 12)

    def test_no_evidence_gives_no_estimate(self):
        self.assertIsNone(launch_days(None, {}, self.now))

    def test_a_game_seen_before_it_reached_the_chart_is_not_new(self):
        known = dict(first_up_and_coming="2026-12-20", first_chart="2026-12-01", found_on="core")
        self.assertEqual(launch_days(400, known, self.now), 400)
        self.assertEqual(launch_days(400, dict(first_up_and_coming="2026-12-20", found_on="core"), self.now, "2026-12-02T00:00:00Z"), 400)


class FrozenTests(unittest.TestCase):
    def test_days_of_the_same_count_are_frozen(self):
        self.assertTrue(is_frozen([5, 76239, 76239, 76239, 76239], 76239))

    def test_a_moving_or_short_series_is_not(self):
        self.assertFalse(is_frozen([76239, 76239, 76239, 76240], 76239))
        self.assertFalse(is_frozen([76239, 76239, 76239], 76239))
        self.assertFalse(is_frozen([None, 9, 9, 9, 9], 10))


class EnrichTests(Workspace):
    def test_new_games_are_dated_before_old_ones_are_refreshed(self):
        (self.root / "universes.csv").write_text("game_id,universe_id\n1,10\n2,20\n", encoding="utf-8")
        old = dict.fromkeys(enrich.DETAIL_FIELDS, "") | dict(game_id="1", universe_id="10", created="2020-01-01T00:00:00Z", fetched_at="2026-12-01T00:00:00Z")
        (self.root / "details.csv").write_text(",".join(enrich.DETAIL_FIELDS) + "\n" + ",".join(old[f] for f in enrich.DETAIL_FIELDS) + "\n", encoding="utf-8")
        asked = []

        def fetch(url):
            if "votes" in url:
                return dict(data=[])
            asked.append(url.split("=")[1])
            return dict(data=[dict(id=int(uid), created="2026-12-10T00:00:00Z") for uid in url.split("=")[1].split(",")])
        enrich.enrich(self.now, self.root, fetch, self.clock.pause)
        self.assertTrue(asked[0].startswith("20"))

    def test_an_unavailable_game_is_asked_again_the_next_day(self):
        (self.root / "universes.csv").write_text("game_id,universe_id\n3,30\n", encoding="utf-8")
        answers = [dict(data=[dict(id=0)]), dict(data=[dict(id=30, created="2026-12-14T00:00:00Z")])]

        def fetch(url):
            return dict(data=[]) if "votes" in url else answers.pop(0)
        enrich.enrich(self.now, self.root, fetch, self.clock.pause)
        enrich.enrich(self.now + timedelta(hours=25), self.root, fetch, self.clock.pause)
        self.assertEqual(read_csv(self.root / "details.csv")[0]["created"], "2026-12-14T00:00:00Z")

    def test_an_unavailable_game_is_not_a_known_release_date(self):
        from collect import young_games
        (self.root / "details.csv").write_text("game_id,created\n3,\n4,2026-12-10T00:00:00Z\n", encoding="utf-8")
        self.assertEqual(young_games(self.root, self.now)[1], {"4"})

    def test_places_that_never_resolve_do_not_block_the_queue(self):
        def fetch(url):
            place = url.split("/places/")[1].split("/")[0]
            return None if int(place) < 10 else dict(universeId=int(place) * 10)
        found = enrich.resolve_universes([str(n) for n in range(1, 13)], {}, 2, fetch, self.clock.pause, self.clock)
        self.assertEqual(found, {"10": "100", "11": "110"})

    def test_an_unavailable_game_is_not_asked_about_again(self):
        (self.root / "universes.csv").write_text("game_id,universe_id\n3,30\n", encoding="utf-8")
        asked = []

        def fetch(url):
            asked.append(url)
            return dict(data=[dict(id=0, name="[TITLE UNAVAILABLE]")]) if "votes" not in url else dict(data=[])
        enrich.enrich(self.now, self.root, fetch, self.clock.pause)
        enrich.enrich(self.now + timedelta(minutes=15), self.root, fetch, self.clock.pause)
        self.assertEqual(sum("votes" not in url for url in asked), 1)


if __name__ == "__main__":
    unittest.main()
