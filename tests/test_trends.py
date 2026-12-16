import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import clones
import trends
from collect import atomic_write, csv_text, read_csv


def day(text):
    return date.fromisoformat(text)


def span(first, last):
    """Every date from first to last, inclusive, as text."""
    start, end = day(first), day(last)
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


def at(text):
    """The `now` that makes `text` the last complete day."""
    return datetime.combine(day(text) + timedelta(days=1), datetime.min.time(), timezone.utc).replace(hour=6)


class Fixture(unittest.TestCase):
    """A small tracker history: a 'Build a ___' wave whose leader takes off in December.

    Week of Nov 21: four 'Build a Boat' games (two become hits) and seven others, one of which
    is renamed to a Build a title only after it was first seen. Four older Build a games arrived
    in October. Three creators launch 'Build a Car' on Dec 5 and three 'Build a House' on Dec 12.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.games, self.details, self.peaks, self.changes = [], [], {}, []
        for number in range(4):
            self.add(f"old{number}", "Build a Raft", "2026-10-10T08:00:00Z", {d: 300 for d in span("2026-10-10", "2026-10-20")})
        leader = {d: 6000 for d in span("2026-11-22", "2026-12-04")}
        leader.update({d: 15000 for d in span("2026-12-05", "2026-12-09")})
        leader.update({d: 40000 for d in span("2026-12-10", "2026-12-20")})
        self.add("leader", "Build a Boat", "2026-11-22T10:00:00Z", leader, created="2026-11-15T00:00:00Z")
        self.add("second", "Build a Boat", "2026-11-22T10:00:00Z", {d: 5500 for d in span("2026-11-22", "2026-12-20")})
        self.add("boat3", "Build a Boat", "2026-11-22T10:00:00Z", {d: 300 for d in span("2026-11-22", "2026-12-20")})
        self.add("boat4", "Build a Boat", "2026-11-22T10:00:00Z", {d: 300 for d in span("2026-11-22", "2026-12-20")})
        for name in ("Zebra", "Walrus", "Vulture", "Urchin", "Toucan", "Salmon"):
            self.add(name.lower(), name, "2026-11-22T10:00:00Z", {d: 300 for d in span("2026-11-22", "2026-12-20")})
        self.add("renamed", "Build a Boat Ultra", "2026-11-22T10:00:00Z", {d: 300 for d in span("2026-11-22", "2026-12-20")})
        self.changes.append(dict(timestamp="2026-11-28T12:00:00Z", game_id="renamed", field="name",
                                 old="Mystery", new="Build a Boat Ultra"))
        for number in range(3):
            self.add(f"car{number}", "Build a Car", "2026-12-05T09:00:00Z", {d: 300 for d in span("2026-12-05", "2026-12-20")})
            self.add(f"house{number}", "Build a House", "2026-12-12T09:00:00Z", {d: 300 for d in span("2026-12-12", "2026-12-20")})
        for name in ("Kiwi", "Lemon", "Melon"):
            self.add(name.lower(), name, "2026-12-05T09:00:00Z", {d: 300 for d in span("2026-12-05", "2026-12-20")})
        # Seen first in the Nov 7 bulk event: an old game, not a launch, however big.
        self.add("bulk", "Build a Bulk", "2026-11-07T10:00:00Z", {d: 90000 for d in span("2026-11-07", "2026-12-20")},
                 created="2020-01-01T00:00:00Z")
        self.write()

    def add(self, game_id, name, first_seen, peaks, created=""):
        self.games.append(dict(game_id=game_id, name=name, icon_url="", first_seen=first_seen))
        self.details.append(dict(game_id=game_id, created=created, creator=f"Studio {game_id}", creator_id=f"c-{game_id}"))
        self.peaks[game_id] = peaks

    def write(self, root=None):
        root = root or self.root
        atomic_write(root / "games.csv", csv_text(["game_id", "name", "icon_url", "first_seen"], self.games))
        atomic_write(root / "details.csv", csv_text(["game_id", "created", "creator", "creator_id"], self.details))
        atomic_write(root / "changes.csv", csv_text(["timestamp", "game_id", "field", "old", "new"], self.changes))
        dates = span("2026-10-01", "2026-12-20")
        atomic_write(root / "daily_index.csv", csv_text(["date", "snapshots", "floor"],
                                                       [dict(date=d, snapshots=10, floor=100) for d in dates]))
        months = {}
        for game_id, peaks in self.peaks.items():
            for d, peak in peaks.items():
                months.setdefault(d[:7], []).append(dict(date=d, game_id=game_id, peak=peak, avg=peak, samples=10))
        for month, rows in months.items():
            atomic_write(root / "daily" / f"{month}.csv", csv_text(["date", "game_id", "peak", "avg", "samples"], rows))

    def row(self, result, keyword):
        return next(row for row in result["keywords"] if row["keyword"] == keyword)


class TitleTests(unittest.TestCase):
    def test_title_as_first_seen_is_the_old_value_of_the_next_rename(self):
        renames = [("2026-11-01T00:00:00Z", "Older", "Steal a Pet"),
                   ("2026-11-20T00:00:00Z", "Steal a Pet", "[UPD] Steal a Pet 🥚")]
        self.assertEqual(trends.first_seen_title("[UPD] Steal a Pet 🥚", "2026-11-10T05:00:00Z", renames), "Steal a Pet")
        self.assertEqual(trends.first_seen_title("Steal a Pet", "2026-11-25T05:00:00Z", renames), "Steal a Pet")
        self.assertEqual(trends.first_seen_title("Plain", "2026-11-10T05:00:00Z", []), "Plain")

    def test_title_on_a_day_ignores_renames_made_later(self):
        renames = [("2026-11-20T09:00:00Z", "Steal a Pet", "[UPD] Steal a Pet")]
        self.assertEqual(trends.title_on("[UPD] Steal a Pet", renames, "2026-11-19"), "Steal a Pet")
        self.assertEqual(trends.title_on("[UPD] Steal a Pet", renames, "2026-11-20"), "[UPD] Steal a Pet")


class KeywordTests(unittest.TestCase):
    def test_templates(self):
        cases = {
            "Build a Boat for Treasure": {"T:build_a", "T:verb_a"},
            "Throw An Egg Into Space": {"T:verb_a", "T:egg"},
            "Steal a Brainrot": {"T:steal_a", "T:verb_a", "T:brainrot"},
            "Grow a Garden": {"T:grow_a", "T:verb_a"},
            "Be a Fish": {"T:be_a"},
            "Snipe For Animals": {"T:for_animals"},
            "Obby For Small Animals": {"T:for_animals", "T:obby"},
            "Realistic Bike Crashes": {"T:realistic"},
            "+1 Speed Every Second": {"T:plus_one"},
            "[W4] +1 Cat Evolution": {"T:plus_one", "T:evolution"},
            "Car Dealership Tycoon": {"T:tycoon"},
            "Patrol Sim": {"T:simulator"},
            "Anime Tower Defense": {"T:anime", "T:tower_defense"},
            "Mega Obbies": {"T:obby"},
        }
        for title, expected in cases.items():
            found = {keyword for keyword in trends.keywords(title) if keyword.startswith("T:")}
            self.assertEqual(found, expected, title)

    def test_words_drop_tags_emoji_digits_and_words_a_template_stands_for(self):
        found = trends.keywords("[🥚 NEW] Ragdoll Eggs Simulator 2!")
        self.assertEqual(found, {"T:ragdoll", "T:egg", "T:simulator"})
        self.assertIn("boat", trends.keywords("Build a Boat 99"))
        self.assertEqual(trends.keywords("Patrol Sim"), {"patrol", "T:simulator"})
        self.assertNotIn("T:realistic", trends.keywords("Super Realistic Fishing"))
        self.assertIn("realistic", trends.keywords("Super Realistic Fishing"))
        self.assertNotIn("T:build_a", trends.keywords("Rebuild a City"))

    def test_labels(self):
        self.assertEqual(trends.label("T:build_a"), "Build a ___")
        self.assertEqual(trends.label("T:ragdoll"), "Ragdoll")
        self.assertEqual(trends.label("boat"), "Boat")
        self.assertEqual(trends.label("zomby", "zombies"), "Zombies")

    def test_words_are_read_as_clones_reads_them_and_keep_their_spelling(self):
        for title in ("[UPD] Zombies Attack!", "Don't Press The Button", "Escape Grandma's House 2", "Patrol Sim"):
            expected = {word for word in clones.tokens(title)
                        if word not in trends.REPLACED_WORDS and word not in trends.FILLER_WORDS}
            self.assertEqual(set(trends.title_words(title)), expected, title)
        self.assertEqual(trends.title_words("Zombies Attack"), {"zomby": "zombies", "attack": "attack"})

    def test_a_word_is_searched_by_its_most_common_spelling(self):
        members = [dict(spellings={"zomby": "zombies"})] * 3 + [dict(spellings={"zomby": "zombie"})] * 2
        self.assertEqual(trends.spelling("zomby", members), "zombies")
        self.assertIsNone(trends.spelling("zomby", []))
        self.assertEqual(trends.search_text("zomby", "zombies"), "zombies")
        self.assertEqual(trends.search_text("boat"), "boat")

    def test_every_template_has_a_search_phrase_that_finds_its_games(self):
        for keyword, _, _, _, phrase in trends.TEMPLATES:
            self.assertEqual(trends.search_text(keyword), phrase)
            if keyword == "T:verb_a":
                self.assertIsNone(phrase)  # No one phrase finds every 'Verb a ___' game.
                continue
            self.assertIn(keyword, trends.keywords(f"{phrase} thing"), keyword)


class BulkTests(unittest.TestCase):
    def test_known_bulk_events(self):
        for stamp in ("2026-09-10T18:23:54Z", "2026-09-12T23:59:00Z", "2026-11-06T21:08:03Z",
                      "2026-11-07T15:00:00Z", "2026-12-16T01:00:00Z"):
            self.assertTrue(trends.is_bulk(stamp), stamp)
        for stamp in ("2026-09-13T00:00:00Z", "2026-11-06T21:23:00Z", "2026-11-08T00:00:00Z", "2026-12-15T23:59:00Z"):
            self.assertFalse(trends.is_bulk(stamp), stamp)


class ArrivalTests(Fixture):
    def test_a_launch_is_first_seen_soon_after_release(self):
        # Released long ago and first seen now: it crossed the floor or turned up on a list.
        self.add("relic", "Build a Relic", "2026-11-22T10:00:00Z", {d: 9000 for d in span("2026-11-22", "2026-12-20")},
                 created="2025-01-01T00:00:00Z")
        self.add("fresh", "Zoo Keeper", "2026-11-22T10:00:00Z", {d: 300 for d in span("2026-11-22", "2026-12-20")},
                 created=f"{(day('2026-11-22') - timedelta(days=trends.ARRIVAL_MAX_AGE_DAYS)).isoformat()}T12:00:00Z")
        self.write()
        games = trends.read_games(self.root, trends.day_number("2026-12-10"))
        self.assertFalse(games["relic"]["arrival"])
        self.assertTrue(games["fresh"]["arrival"])
        self.assertTrue(games["second"]["arrival"])  # Release date unknown: the first sighting decides.
        self.assertFalse(games["bulk"]["arrival"])
        self.assertEqual(self.row(trends.build(self.root, at("2026-12-10")), "T:build_a")["alltime_games"], 11)


class YoungLeaderTests(unittest.TestCase):
    def alerts(self, created, first_seen="2026-10-05"):
        number = trends.day_number
        peaks = {number(d): 5_000 for d in span("2026-12-04", "2026-12-06")}
        peaks.update({number(d): 20_000 for d in span("2026-12-11", "2026-12-13")})
        leader = dict(game_id="vet", name="Build a Veteran", renames=[], peaks=peaks, creator="c-vet", arrival=True,
                      day=number(first_seen), created=number(created) if created else None)
        launches = [dict(day=number("2026-12-12"), keywords=frozenset({"T:build_a"}), creator=f"c{n}") for n in range(3)]
        return trends.find_alerts({"vet": leader}, launches, [number("2026-12-13")], [])

    def test_a_known_release_date_decides_whether_a_leader_is_young(self):
        # 125 days old on Dec 13, though first seen only 69 days before: not young.
        self.assertEqual(self.alerts("2026-08-10"), [])
        self.assertEqual([alert["keyword"] for alert in self.alerts("2026-10-01")], ["T:build_a"])
        # Unknown release date: a launch seen within YOUNG_DAYS counts.
        self.assertEqual([alert["keyword"] for alert in self.alerts(None)], ["T:build_a"])
        self.assertEqual(self.alerts(None, first_seen="2026-08-01"), [])


class LevelTests(unittest.TestCase):
    def test_best_level_is_a_three_day_median_within_the_window(self):
        peaks = {0: 100, 1: 9000, 2: 200, 3: 6000, 4: 6500, 5: 7000, 9: 50000}
        self.assertEqual(trends.best_level(peaks, 0, 7), 6500)
        self.assertEqual(trends.best_level({0: 6000, 2: 7000}, 0, 7), 6000)  # Two readings of three are enough.
        self.assertEqual(trends.best_level({0: 100, 1: 90000}, 0, 7), 100)  # A one-day spike is not a level.
        self.assertEqual(trends.best_level({0: 100}, 0, 7), 0)

    def test_level_on_counts_missing_days_as_nothing(self):
        self.assertEqual(trends.level_on({10: 15000, 9: 15000}, 10), 15000)
        self.assertEqual(trends.level_on({10: 15000}, 10), 0)


class StatusTests(unittest.TestCase):
    def facts(self, **changes):
        base = dict(alltime_games=30, alltime_hits=5, alltime_expected=5.0, new_games=10,
                    supply_change=1.0, players_change=1.0, hits=2, expected=2.0, hits_before=2, expected_before=2.0)
        base.update(changes)
        return base

    def test_each_status(self):
        self.assertEqual(trends.status(self.facts()), "stable")
        self.assertEqual(trends.status(self.facts(alltime_games=20, alltime_hits=0, alltime_expected=3.5, hits=0)), "dead")
        self.assertEqual(trends.status(self.facts(alltime_games=14, alltime_hits=0, alltime_expected=3.5, hits=0, hits_before=0)), "stable")
        self.assertEqual(trends.status(self.facts(new_games=2, hits=5)), "too_few")
        self.assertEqual(trends.status(self.facts(supply_change=1.4, hits=1, expected=2.0)), "saturating")
        self.assertEqual(trends.status(self.facts(hits=6, expected=2.0)), "rising")
        self.assertEqual(trends.status(self.facts(hits=3, expected=2.0)), "stable")  # Happens by chance a third of the time.
        self.assertEqual(trends.status(self.facts(hits=1, expected=0.5)), "stable")  # One hit is not a trend.
        self.assertEqual(trends.status(self.facts(supply_change=1.25, players_change=1.3)), "rising")
        self.assertEqual(trends.status(self.facts(supply_change=1.25, players_change=1.3, new_games=5)), "stable")
        self.assertNotEqual(trends.status(self.facts(supply_change=1.25, players_change=1.3, hits=0)), "rising")
        self.assertEqual(trends.status(self.facts(supply_change=0.5, hits=1)), "fading")
        self.assertEqual(trends.status(self.facts(supply_change=0.5)), "stable")  # Fewer copies, results holding up.
        self.assertEqual(trends.status(self.facts(hits=1, expected=6.0, hits_before=1, expected_before=6.0)), "fading")  # Losing all along.
        self.assertEqual(trends.status(self.facts(hits=0, expected=2.0, hits_before=3, expected_before=2.0)), "fading")
        self.assertEqual(trends.status(self.facts(hits=0, expected=0.5, hits_before=3, expected_before=2.0)), "stable")


class EffectTests(unittest.TestCase):
    def test_only_a_clear_effect_sets_a_flag(self):
        samples = {}
        for number in range(8):
            samples[f"noise{number}"] = [(f"{number}-{index}", 0.5 if index % 2 else -0.5) for index in range(20)]
        samples["big"] = [(f"big-{index}", 2.0 + (0.1 if index % 2 else -0.1)) for index in range(20)]
        samples["small"] = [(f"small-{index}", 3.0) for index in range(10)]
        flags = trends.effect_flags(samples)
        self.assertTrue(flags["big"])
        self.assertFalse(any(flags[f"noise{number}"] for number in range(8)))
        self.assertNotIn("small", flags)  # Too few games: unknown, not false.

    def test_one_creator_is_one_piece_of_evidence(self):
        average, variance = trends.clustered_mean([("a", 1.0), ("a", 1.0), ("b", -1.0), ("b", -1.0)])
        self.assertEqual(average, 0.0)
        self.assertAlmostEqual(variance, 1.0)


class TableTests(Fixture):
    def test_hits_expected_and_shares(self):
        result = trends.build(self.root, at("2026-12-10"))
        self.assertEqual(result["through"], "2026-12-10")
        row = self.row(result, "T:build_a")
        # Hit window Nov 20 to Dec 3: the four Build a Boat games, two of them hits. Their week had
        # 11 arrivals and 2 hits, so each was expected to hit 2/11 of the time.
        self.assertEqual(row["hits_14d"], 2)
        self.assertEqual(row["expected_14d"], round(4 * 2 / 11, 2))
        self.assertEqual((row["new_games_14d"], row["new_games_prev_14d"]), (3, 4))
        self.assertEqual(row["share_new_pct"], 50.0)  # 3 of the 6 arrivals since Nov 27.
        # All-time: 4 in October, 4 in November, 3 on Dec 5; the bulk game and the renamed game are not counted.
        self.assertEqual(row["alltime_games"], 11)
        self.assertEqual(row["alltime_hit_pct"], 25.0)  # 2 hits among the 8 with a completed week.
        self.assertEqual(row["status"], "stable")  # Two hits are too few to rule out luck.
        self.assertIsNone(row["starts_big"])
        self.assertIsNone(row["keeps_growing"])
        self.assertEqual(row["kind"], "template")
        self.assertEqual(row["label"], "Build a ___")
        weeks = {week["week"]: week for week in row["weekly"]}
        self.assertEqual(weeks["2026-11-21"], dict(week="2026-11-21", new_games=4, hits=2))
        self.assertEqual(weeks["2026-12-05"]["new_games"], 3)

    def test_hits_window_gives_the_first_seen_dates_counted(self):
        result = trends.build(self.root, at("2026-12-10"))
        self.assertEqual(result["hits_window"], {"from": "2026-11-20", "to": "2026-12-03"})

    def test_every_row_says_what_to_search_for(self):
        for number, name in enumerate(["Zombies Rush"] * 8 + ["Cats Party"] * 5 + ["Cat Party"] * 3):
            self.add(f"extra{number}", name, "2026-12-01T09:00:00Z", {d: 300 for d in span("2026-12-01", "2026-12-20")})
        self.write()
        result = trends.build(self.root, at("2026-12-10"))
        self.assertEqual(self.row(result, "T:build_a")["search"], "build a")
        self.assertIsNone(self.row(result, "T:verb_a")["search"])
        # The stem 'zomby' finds nothing; the spelling the titles used does.
        row = self.row(result, "zomby")
        self.assertEqual((row["label"], row["search"]), ("Zombies", "zombies"))
        row = self.row(result, "cat")  # 'Cats' five times, 'Cat' three.
        self.assertEqual((row["label"], row["search"]), ("Cats", "cats"))
        self.assertTrue(all("search" in row for row in result["keywords"]))

    def test_words_repeating_a_template_and_rare_words_are_left_out(self):
        keywords = {row["keyword"] for row in trends.build(self.root, at("2026-12-10"))["keywords"]}
        self.assertIn("T:build_a", keywords)
        self.assertIn("T:verb_a", keywords)
        self.assertNotIn("build", keywords)  # The same games as Build a ___.
        self.assertNotIn("boat", keywords)  # Too few games.
        self.assertNotIn("mystery", keywords)

    def test_rising_keywords_come_first_and_summary_counts_them(self):
        result = trends.build(self.root, at("2026-12-10"))
        order = [row["status"] != "rising" for row in result["keywords"]]
        self.assertEqual(order, sorted(order))
        self.assertEqual(result["summary"]["rising"], sum(row["status"] == "rising" for row in result["keywords"]))
        self.assertEqual(set(result["summary"]), {"alerts_7d", "rising", "saturating", "fading", "dead"})

    def test_empty_history(self):
        empty = Path(self.temporary.name) / "empty"
        empty.mkdir()
        result = trends.build(empty, at("2026-12-10"))
        self.assertEqual((result["through"], result["alerts"], result["keywords"]), (None, [], []))
        self.assertIsNone(result["hits_window"])


class AlertTests(Fixture):
    def stored(self, root=None):
        return [(row["date"], row["keyword"]) for row in read_csv((root or self.root) / trends.ALERTS_FILE)]

    def test_alert_when_a_young_leader_takes_off_while_creators_copy_it(self):
        result = trends.build(self.root, at("2026-12-10"))
        # Dec 6 is the first day the leader's 3-day level reaches 15,000, 2.5x a week before, and
        # three creators launched Build a Car games on Dec 5. The word 'boat' has no copies.
        self.assertEqual(sorted(self.stored()), [("2026-12-06", "T:build_a"), ("2026-12-06", "T:verb_a"), ("2026-12-06", "build")])
        # One takeoff matches three of its title's keywords, so it is shown once.
        [alert] = result["alerts"]
        self.assertEqual(alert["date"], "2026-12-06")
        self.assertEqual({alert["label"], *alert["also"]}, {"Build a ___", "Verb a/an ___", "Build"})
        self.assertEqual((alert["leader_game_id"], alert["leader_name"], alert["creators_7d"]), ("leader", "Build a Boat", 3))
        self.assertEqual(alert["search"], {"T:build_a": "build a", "T:verb_a": None, "build": "build"}[alert["keyword"]])
        self.assertEqual(alert["players"], 40000)
        self.assertEqual(result["summary"]["alerts_7d"], 1)

    def test_once_a_week_per_keyword_and_history_is_kept(self):
        result = trends.build(self.root, at("2026-12-20"))
        # Dec 7 to 12 are inside the week after the first alert. Dec 13 qualifies again thanks to the
        # Build a House launches on Dec 12.
        self.assertEqual(sorted(self.stored()), sorted([(d, k) for d in ("2026-12-06", "2026-12-13")
                                                        for k in ("T:build_a", "T:verb_a", "build")]))
        self.assertEqual([row["date"] for row in result["alerts"]], ["2026-12-13"])  # Last 14 days only, grouped.

    def test_runs_check_only_new_days_and_never_repeat_an_alert(self):
        trends.build(self.root, at("2026-12-10"))
        trends.build(self.root, at("2026-12-10"))
        self.assertEqual(len(self.stored()), 3)
        self.assertEqual((self.root / trends.CHECKED_FILE).read_text(encoding="utf-8").strip(), "2026-12-10")
        trends.build(self.root, at("2026-12-20"))
        self.assertEqual(len(self.stored()), 6)

    def test_a_lost_marker_never_doubles_recorded_alerts(self):
        trends.build(self.root, at("2026-12-10"))
        # A run that stopped after appending alerts but before writing the marker.
        atomic_write(self.root / trends.CHECKED_FILE, "2026-12-05\n")
        trends.build(self.root, at("2026-12-10"))
        self.assertEqual(sorted(self.stored()), [("2026-12-06", "T:build_a"), ("2026-12-06", "T:verb_a"), ("2026-12-06", "build")])

    def test_no_look_ahead(self):
        trends.build(self.root, at("2026-12-05"))
        self.assertEqual(self.stored(), [])  # The jump on Dec 5 alone is not a 3-day level yet.
        trends.build(self.root, at("2026-12-20"))
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        self.write(fresh)
        trends.build(fresh, at("2026-12-20"))
        # Day by day in several runs or all at once, the alerts are the same.
        self.assertEqual(self.stored(), self.stored(fresh))

    def test_alerts_from_an_earlier_view_are_not_shown_after_it(self):
        trends.build(self.root, at("2026-12-20"))
        result = trends.build(self.root, at("2026-12-08"))
        self.assertEqual({row["date"] for row in result["alerts"]}, {"2026-12-06"})


if __name__ == "__main__":
    unittest.main()
