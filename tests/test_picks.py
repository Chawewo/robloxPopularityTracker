import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import picks
from collect import atomic_write, csv_text

NOW = datetime(2026, 12, 21, 6, 0, tzinfo=timezone.utc)
STAMP = "2026-12-21T03:00:00Z"  # A completed collection on the open day.


def span(first, last):
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


def game(game_id, players, first_seen, tracked=2, launch=None, age=5, frozen=False, name=None):
    """A watchlist row with the fields picks.build reads."""
    return dict(game_id=game_id, name=name or f"Game {game_id}", players=players, first_seen=first_seen,
                tracked_days=tracked, launch_days=launch, age_days=age, frozen=frozen,
                genre="Simulation", subgenre=None, like_pct=90.0)


class Fixture(unittest.TestCase):
    """Daily peaks through Dec 20 (the last rolled-up day) and one snapshot on Dec 21, the open day."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.daily, self.today, self.stored = {}, {}, []

    def peaks(self, game_id, values, today=None):
        self.daily[game_id] = values
        if today is not None:
            self.today[game_id] = today

    def save(self, curated=None):
        dates = span("2026-12-01", "2026-12-20")
        atomic_write(self.root / "daily_index.csv", csv_text(["date", "snapshots", "floor"],
            [dict(date=day, snapshots=90, floor=100) for day in dates]))
        rows = [dict(date=day, game_id=game_id, peak=peak, avg=peak, samples=1)
                for game_id, values in self.daily.items() for day, peak in values.items()]
        atomic_write(self.root / "daily" / "2026-12.csv", csv_text(["date", "game_id", "peak", "avg", "samples"], rows))
        atomic_write(self.root / "collections.csv", csv_text(["timestamp", "games"], [dict(timestamp=STAMP, games=len(self.today))]))
        atomic_write(self.root / "snapshots" / "2026-12-002.csv", csv_text(["timestamp", "game_id", "players"],
            [dict(timestamp=STAMP, game_id=game_id, players=players) for game_id, players in self.today.items()]))
        atomic_write(self.root / "games.csv", csv_text(["game_id", "name", "icon_url", "first_seen"], self.stored))
        if curated is not None:
            atomic_write(self.root / "picks" / "curated.json", json.dumps(curated))

    def build(self, games, fetch=False, now=NOW):
        return picks.build(self.root, now, games, fetch=fetch)


class GateTests(unittest.TestCase):
    def test_each_gate(self):
        self.assertEqual(picks.gate(1000, 2000, True), "passed_strong")
        self.assertEqual(picks.gate(1000, 1250, True), "passed")
        self.assertEqual(picks.gate(1000, 1249, True), "failed")
        self.assertEqual(picks.gate(1000, None, True), "failed")  # Fell under the floor on day two.
        self.assertEqual(picks.gate(999, 1998, True), "small_doubled")
        self.assertEqual(picks.gate(500, 900, True), "small")
        self.assertEqual(picks.gate(5000, 100, False), "waiting")
        self.assertEqual(picks.gate(300, None, False), "waiting")
        self.assertIsNone(picks.gate(None, 2000, True))
        self.assertIsNone(picks.gate(0, 2000, True))

    def test_day_two_not_over_shows_so_far(self):
        facts = picks.day_facts("2026-12-20T09:00:00Z", {"2026-12-20": 1200, "2026-12-21": 1700}, "2026-12-21", 1500)
        self.assertEqual((facts["day_one"], facts["day_two"], facts["day_two_so_far"]), (1200, None, 1700))
        self.assertEqual(facts["gate"], "waiting")
        self.assertIsNone(facts["ratio"])
        self.assertEqual(facts["ratio_so_far"], 1.42)
        self.assertEqual(facts["best_since_first_seen"], 1700)
        self.assertFalse(facts["day_one_so_far"])

    def test_day_one_today_is_so_far(self):
        facts = picks.day_facts("2026-12-21T01:00:00Z", {"2026-12-21": 800}, "2026-12-21", 900)
        self.assertTrue(facts["day_one_so_far"])
        self.assertEqual(facts["gate"], "waiting")
        self.assertEqual(facts["best_since_first_seen"], 900)

    def test_finished_day_two_without_a_reading_fails(self):
        facts = picks.day_facts("2026-12-18T09:00:00Z", {"2026-12-18": 2000, "2026-12-20": 500}, "2026-12-21")
        self.assertTrue(facts["day_two_missing"])
        self.assertEqual((facts["day_two"], facts["ratio"], facts["gate"]), (None, 0.0, "failed"))

    def test_passed_with_ratio_and_bulk_flag(self):
        facts = picks.day_facts("2026-12-16T03:00:00Z", {"2026-12-16": 1000, "2026-12-17": 1300}, "2026-12-21")
        self.assertEqual((facts["ratio"], facts["gate"]), (1.3, "passed"))
        self.assertTrue(facts["bulk"])  # The Dec 16 wide scan: maybe not its real first day.
        self.assertFalse(picks.day_facts("2026-12-15T03:00:00Z", {}, "2026-12-21")["bulk"])


class ReadingTests(Fixture):
    def counts(self, by_day):
        return lambda day, since=None: by_day.get(day)

    def test_thin_day_one_gives_no_verdict(self):
        peaks = {"2026-12-15": 3554, "2026-12-16": 7550}
        facts = picks.day_facts("2026-12-15T08:21:27Z", peaks, "2026-12-21", readings=self.counts({"2026-12-15": 1, "2026-12-16": 98}))
        self.assertEqual((facts["gate"], facts["day_one_readings"], facts["day_two_readings"]), ("thin", 1, 98))
        self.assertEqual(facts["ratio"], 2.12)  # Still shown, but it decides nothing.
        # A thin day one is known as soon as it is over, before day two ends.
        facts = picks.day_facts("2026-12-20T08:00:00Z", {"2026-12-20": 2000}, "2026-12-21", readings=self.counts({"2026-12-20": 3, "2026-12-21": 40}))
        self.assertEqual(facts["gate"], "thin")
        # A thin day two too, and a day with no collections at all.
        facts = picks.day_facts("2026-12-15T08:00:00Z", {"2026-12-15": 2000}, "2026-12-21", readings=self.counts({"2026-12-15": 90, "2026-12-16": 0}))
        self.assertEqual(facts["gate"], "thin")
        facts = picks.day_facts("2026-12-15T08:00:00Z", peaks, "2026-12-21", readings=self.counts({"2026-12-15": 12, "2026-12-16": 12}))
        self.assertEqual(facts["gate"], "passed_strong")

    def test_missing_day_two_outside_the_index_is_unknown(self):
        args = ("2026-12-14T10:58:00Z", {"2026-12-14": 1331}, "2026-12-21")
        facts = picks.day_facts(*args, unlisted=True)
        self.assertEqual((facts["gate"], facts["ratio"], facts["day_two_missing"]), ("unknown", None, True))
        self.assertEqual(picks.day_facts(*args)["gate"], "failed")  # In the index: it fell under the floor.

    def test_counter_uses_times_then_the_daily_index(self):
        self.save()
        valid = {"2026-12-21T01:00:00Z", "2026-12-21T02:00:00Z", "2026-12-21T05:00:00Z"}
        count = picks.reading_counter(self.root, valid)
        self.assertEqual(count("2026-12-21"), 3)
        self.assertEqual(count("2026-12-21", "2026-12-21T02:00:00Z"), 2)  # Only from first sighting on.
        self.assertEqual(count("2026-12-20"), 90)  # Before the manifest starts: the daily index.
        self.assertIsNone(count("2026-11-01"))

    def test_build_marks_a_thin_first_day(self):
        self.peaks("1", {"2026-12-20": 2000}, today=4500)
        self.save()
        atomic_write(self.root / "collections.csv", csv_text(["timestamp", "games"],
            [dict(timestamp=f"2026-12-20T{hour:02d}:00:00Z", games=1) for hour in (20, 21, 22)] + [dict(timestamp=STAMP, games=1)]))
        row = self.build([game("1", 4500, "2026-12-20T20:00:00Z")])["candidates"][0]
        self.assertEqual((row["gate"], row["day_one_readings"]), ("thin", 3))


class TitleMatchTests(unittest.TestCase):
    def test_premise_words(self):
        self.assertEqual(picks.premise_words("[UPD] Drop An Egg To The Core 🥚!"), ["drop", "egg", "core"])
        self.assertEqual(picks.premise_words("Feed Your Animals!!"), ["feed", "animal"])
        self.assertEqual(picks.premise_words("Grow a Cactus (NEW)"), ["grow", "cactus"])
        self.assertEqual(picks.premise_words("Café Simulator"), ["cafe", "simulator"])
        self.assertEqual(picks.premise_words("+1 Speed Every Second"), ["1", "speed", "every", "second"])
        self.assertEqual(picks.premise_words("Glass Bridge"), ["glass", "bridge"])
        self.assertEqual(picks.premise_words("The"), [])
        self.assertEqual(picks.premise_words("Don't Fall"), picks.premise_words("Dont Fall"))
        self.assertEqual(picks.premise_words("Escape Obbies"), picks.premise_words("Escape Obby"))
        self.assertEqual(picks.premise_words("UPDATE NEW Pet Farm XMAS"), ["pet", "farm"])
        self.assertEqual(picks.premise_words("Pies"), ["pie"])

    def test_inverted_index_needs_every_word(self):
        index = picks.TitleIndex(["Drop Eggs to the Core", "Egg Drop Simulator", "Core Drop",
                                  "DROP AN EGG INTO THE CORE!!", "Drop Eggs to the Core"])
        self.assertEqual(sorted(index.postings["egg"]), [0, 1, 3, 4])
        count, examples = index.match(["drop", "egg", "core"])
        self.assertEqual(count, 3)
        self.assertEqual(examples, ["Drop Eggs to the Core", "DROP AN EGG INTO THE CORE!!"])  # Repeats shown once.
        self.assertEqual(index.match(["drop", "unicorn"]), (0, []))
        self.assertEqual(index.match([]), (None, []))

    def test_catalog_rows(self):
        self.assertEqual(picks.parse_catalog([["1234-5678-9012", "Island A", "maker"], ["bad"], {"title": "Island B"}, 7]),
                         ["Island A", "Island B"])
        self.assertEqual(picks.parse_catalog({"not": "a list"}), [])


class FetchTests(Fixture):
    def setUp(self):
        super().setUp()
        self.calls, self.new = 0, None
        self.catalog = [["1", "Drop Eggs to the Core", "a"], ["2", "Feed Animal Farm", "b"], ["3", "Drop Egg Core 2", "c"]]
        self.peaks("1", {"2026-12-19": 1200, "2026-12-20": 2600}, today=2000)
        self.peaks("2", {"2026-12-19": 400, "2026-12-20": 500}, today=450)
        self.save()
        self.games = [game("1", 2000, "2026-12-19T10:00:00Z", name="Drop an Egg to the Core"),
                      game("2", 450, "2026-12-19T10:00:00Z", name="Feed Animals")]

    def fetch(self, url, timeout):
        self.assertEqual(timeout, picks.CATALOG_TIMEOUT)
        if url != picks.CATALOG_URL:
            if self.new is None:
                raise OSError("offline")
            return self.new.encode()
        self.calls += 1
        return json.dumps(self.catalog).encode()

    def test_downloads_once_and_stores_matches(self):
        report = self.build(self.games, fetch=self.fetch)
        self.assertEqual(self.calls, 1)
        rows = {row["game_id"]: row for row in report["candidates"]}
        self.assertEqual(rows["1"]["fortnite"]["count"], 2)
        self.assertEqual(rows["1"]["fortnite"]["examples"], ["Drop Eggs to the Core", "Drop Egg Core 2"])
        self.assertEqual(rows["2"]["fortnite"]["count"], 1)
        stored = json.loads((self.root / "picks" / "fortnite_matches.json").read_text(encoding="utf-8"))
        self.assertEqual(set(stored), {"1", "2"})
        state = json.loads((self.root / "picks" / "fortnite_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["last_success"], "2026-12-21T06:00:00Z")
        # Every candidate has a result, so a later run downloads nothing, even after 6 hours.
        self.build(self.games, fetch=self.fetch, now=NOW + timedelta(hours=7))
        self.assertEqual(self.calls, 1)

    def test_new_islands_join_the_catalog(self):
        self.new = ("first_seen,code,title,creator\n2026-12-20T10:00:00Z,9,Feed Animals Fast,x\n"
                    "2026-12-19T10:00:00Z,2,Feed Animal Farm,b\nbad,8,Feed Animals Bad,x\n")
        rows = {row["game_id"]: row["fortnite"] for row in self.build(self.games, fetch=self.fetch)["candidates"]}
        self.assertEqual(rows["2"]["count"], 2)  # One new, and one in both lists counted once.
        self.assertEqual(rows["2"]["examples"], ["Feed Animals Fast", "Feed Animal Farm"])
        self.assertEqual(rows["2"]["newest"], "2026-12-20T10:00:00Z")
        self.assertIsNone(rows["1"]["newest"])  # Only older islands match.

    def test_six_hour_gate_for_a_new_candidate(self):
        self.build(self.games[:1], fetch=self.fetch)
        self.assertEqual(self.calls, 1)
        report = self.build(self.games, fetch=self.fetch, now=NOW + timedelta(hours=2))
        self.assertEqual(self.calls, 1)  # Needed, but the last download was 2 hours ago.
        self.assertIsNone({row["game_id"]: row for row in report["candidates"]}["2"]["fortnite"])
        report = self.build(self.games, fetch=self.fetch, now=NOW + timedelta(hours=6, minutes=1))
        self.assertEqual(self.calls, 2)
        self.assertEqual({row["game_id"]: row for row in report["candidates"]}["2"]["fortnite"]["count"], 1)

    def test_a_renamed_game_needs_a_new_match(self):
        self.build(self.games, fetch=self.fetch)
        renamed = [dict(self.games[0], name="Kick a Rock"), self.games[1]]
        report = self.build(renamed, fetch=self.fetch, now=NOW + timedelta(hours=7))
        self.assertEqual(self.calls, 2)
        self.assertEqual({row["game_id"]: row for row in report["candidates"]}["1"]["fortnite"]["count"], 0)

    def test_failure_keeps_old_results_and_waits(self):
        self.build(self.games[:1], fetch=self.fetch)

        def broken(url, timeout):
            self.calls += url == picks.CATALOG_URL
            raise OSError("offline")

        report = self.build(self.games, fetch=broken, now=NOW + timedelta(hours=7))
        self.assertEqual(self.calls, 2)
        rows = {row["game_id"]: row for row in report["candidates"]}
        self.assertEqual(rows["1"]["fortnite"]["count"], 2)
        self.assertIsNone(rows["2"]["fortnite"])
        self.build(self.games, fetch=broken, now=NOW + timedelta(hours=8))
        self.assertEqual(self.calls, 2)  # A failed try also waits 6 hours.

    def test_bad_or_future_state_times_do_not_block(self):
        (self.root / "picks").mkdir(exist_ok=True)
        for value in (5, "2026-12-21T05:00:00", "2027-01-01T00:00:00Z", "soon"):
            (self.root / "picks" / "fortnite_matches.json").unlink(missing_ok=True)
            (self.root / "picks" / "fortnite_state.json").write_text(json.dumps({"last_attempt": value}), encoding="utf-8")
            before = self.calls
            self.build(self.games, fetch=self.fetch)
            self.assertEqual(self.calls, before + 1, value)

    def test_fresh_matches_are_not_rewritten(self):
        self.build(self.games[:1], fetch=self.fetch)
        later = NOW + timedelta(hours=7)
        self.build(self.games, fetch=self.fetch, now=later)
        stored = json.loads((self.root / "picks" / "fortnite_matches.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["1"]["checked"], "2026-12-21T06:00:00Z")  # Kept as it was.
        self.assertEqual(stored["2"]["checked"], "2026-12-21T13:00:00Z")
        # A day later, a run that downloads anyway redoes the old one.
        renamed = [self.games[0], dict(self.games[1], name="Feed Cows")]
        self.build(renamed, fetch=self.fetch, now=NOW + timedelta(hours=31))
        stored = json.loads((self.root / "picks" / "fortnite_matches.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["1"]["checked"], "2026-12-22T13:00:00Z")

    def test_fetch_off_never_downloads(self):
        report = self.build(self.games, fetch=False)
        self.assertEqual(self.calls, 0)
        self.assertTrue(all(row["fortnite"] is None for row in report["candidates"]))
        self.assertFalse((self.root / "picks" / "fortnite_state.json").exists())


class CuratedTests(Fixture):
    def curated(self):
        return dict(checked_at="2026-12-20T22:00:00Z", note="Re-check before acting.", entries=[
            dict(game_id="20", title="Watched Game", call="watch", title_score=5, reason="Slow.",
                 fortnite_status="WEAK", fortnite_best="Copy: 20", checked_players=1000),
            dict(game_id="10", title="Port Game", call="port", title_score=7, reason="Fast.",
                 fortnite_status="OPEN", fortnite_best="None", checked_players=2000),
            dict(game_id=30, title="Gone Game", call="rejected", title_score=4, reason="Fell.",
                 fortnite_status="TAKEN", fortnite_best="Big copy", checked_players=800)])

    def test_join_with_live_and_untracked_entries(self):
        self.peaks("10", {"2026-12-18": 1500, "2026-12-19": 3100}, today=2500)
        self.peaks("20", {"2026-12-19": 900, "2026-12-20": 1000})
        self.peaks("30", {"2026-12-17": 1200, "2026-12-18": 600})
        self.stored = [dict(game_id="30", name="Gone Game", icon_url="", first_seen="2026-12-17T08:00:00Z")]
        self.save(self.curated())
        report = self.build([game("10", 2500, "2026-12-18T08:00:00Z", launch=4), game("20", 1100, "2026-12-19T08:00:00Z", tracked=20, age=40)])
        self.assertEqual(report["checked_at"], "2026-12-20T22:00:00Z")
        self.assertEqual([row["game_id"] for row in report["checked"]], ["10", "20", "30"])  # In call order.
        port, watch, gone = report["checked"]
        self.assertEqual((port["players"], port["change_pct"], port["gate"], port["ratio"]), (2500, 25.0, "passed_strong", 2.07))
        self.assertEqual(port["released_days"], 4)
        self.assertEqual((watch["change_pct"], watch["gate"]), (10.0, "small"))
        self.assertTrue(gone["not_tracked"])
        self.assertIsNone(gone["players"])
        self.assertEqual((gone["day_one"], gone["day_two"], gone["gate"]), (1200, 600, "failed"))
        self.assertEqual((report["counts"]["port"], report["counts"]["not_tracked"]), (1, 1))
        # Curated games are never repeated among the unchecked candidates.
        self.assertEqual(report["candidates"], [])

    def test_missing_or_broken_curated_file(self):
        self.save()
        report = self.build([game("1", 500, "2026-12-19T08:00:00Z")])
        self.assertEqual((report["checked"], report["checked_at"], report["note"]), ([], None, None))
        self.assertEqual(len(report["candidates"]), 1)
        (self.root / "picks").mkdir(exist_ok=True)
        for text in ("", "not json", "[]", '{"entries": null}', '{"entries": [{"title": "no id"}]}',
                     '{"entries": 5}', '{"entries": {"game_id": "1"}}', '{"entries": [{"game_id": ["1"]}]}'):
            (self.root / "picks" / "curated.json").write_text(text, encoding="utf-8")
            self.assertEqual(self.build([])["checked"], [], text)

    def test_odd_hand_written_values(self):
        self.save(dict(checked_at=5, note=["x"], entries=[dict(game_id="1", call=["port"], title="Odd")]))
        report = self.build([game("1", 500, "2026-12-19T08:00:00Z")])
        self.assertEqual((report["checked_at"], report["note"]), (None, None))
        self.assertEqual([(row["game_id"], row["call"]) for row in report["checked"]], [("1", "['port']")])

    def test_untracked_entry_outside_the_index_gets_no_verdict(self):
        self.peaks("40", {"2026-12-17": 1500})  # No reading on Dec 18.
        self.stored = [dict(game_id="40", name="Listed Only", icon_url="", first_seen="2026-12-17T08:00:00Z")]
        self.save(dict(entries=[dict(game_id="40", call="watch")]))
        atomic_write(self.root / "discovered.csv", csv_text(["game_id", "listed"], [dict(game_id="40", listed="")]))
        row = self.build([])["checked"][0]
        self.assertEqual((row["gate"], row["ratio"], row["unlisted"]), ("unknown", None, True))


class CandidateTests(Fixture):
    def test_filter_and_sort(self):
        values = {
            "strong": ({"2026-12-18": 1000, "2026-12-19": 2500}, 3000),
            "passed": ({"2026-12-18": 1000, "2026-12-19": 1300}, 5000),
            "failed": ({"2026-12-18": 3000, "2026-12-19": 1000}, 5900),
            "wait_big": ({"2026-12-20": 1500}, 1200),
            "wait_small": ({"2026-12-20": 300}, 4000),
            "doubled": ({"2026-12-18": 300, "2026-12-19": 700}, 650),
            "small": ({"2026-12-18": 300, "2026-12-19": 320}, 2000),
        }
        games = []
        for game_id, (peaks, players) in values.items():
            first = min(peaks)
            self.peaks(game_id, peaks, today=players)
            games.append(game(game_id, players, f"{first}T10:00:00Z"))
        self.peaks("old", {"2026-12-18": 1000, "2026-12-19": 3000})
        games += [game("old", 3000, "2026-12-18T10:00:00Z", tracked=8, age=15),  # Neither early test.
                  game("crossed", 3000, "2026-12-18T10:00:00Z", tracked=2, age=400),  # Old, only first seen lately.
                  game("released", 3000, "2026-12-01T10:00:00Z", tracked=20, age=30, launch=10),  # Launched lately.
                  game("frozen", 3000, "2026-12-18T10:00:00Z", frozen=True),
                  game("tiny", 149, "2026-12-18T10:00:00Z"),
                  game("big", 6001, "2026-12-18T10:00:00Z")]
        self.save(dict(entries=[dict(game_id="checked", call="port")]))
        games.append(game("checked", 3000, "2026-12-18T10:00:00Z"))
        report = self.build(games)
        order = [row["game_id"] for row in report["candidates"]]
        self.assertEqual(order[:4], ["strong", "passed", "wait_big", "doubled"])
        self.assertEqual(order[4:], ["failed", "wait_small", "released", "small"])  # Then by players.
        self.assertEqual(report["counts"]["candidates_passed"], 2)
        self.assertEqual(report["candidates_cut"], 0)
        released = next(row for row in report["candidates"] if row["game_id"] == "released")
        self.assertEqual((released["released_days"], released["gate"]), (10, None))  # No reading on its first day.

    def test_cap(self):
        games = []
        for number in range(picks.CANDIDATE_CAP + 12):
            game_id = str(number)
            self.peaks(game_id, {"2026-12-19": 400}, today=200 + number)
            games.append(game(game_id, 200 + number, "2026-12-19T10:00:00Z"))
        self.save()
        report = self.build(games)
        self.assertEqual(len(report["candidates"]), picks.CANDIDATE_CAP)
        self.assertEqual(report["candidates_cut"], 12)
        self.assertEqual(report["counts"]["candidates"], picks.CANDIDATE_CAP + 12)
        self.assertEqual(report["candidates"][0]["players"], 200 + picks.CANDIDATE_CAP + 11)


    def test_early_and_bulk_order(self):
        self.assertTrue(picks.is_early(dict(tracked_days=3, launch_days=None, age_days=None)))
        self.assertTrue(picks.is_early(dict(tracked_days=3, launch_days=None, age_days=60)))
        self.assertFalse(picks.is_early(dict(tracked_days=3, launch_days=None, age_days=61)))
        self.assertTrue(picks.is_early(dict(tracked_days=30, launch_days=14, age_days=400)))
        self.assertFalse(picks.is_early(dict(tracked_days=None, launch_days=None, age_days=None)))
        for game_id, first in (("bulk", "2026-12-16T03:00:00Z"), ("launch", "2026-12-17T03:00:00Z")):
            self.peaks(game_id, {first[:10]: 1000, picks.next_day(first[:10]): 1300}, today=500)
        self.save()
        games = [game("bulk", 5000, "2026-12-16T03:00:00Z"), game("launch", 400, "2026-12-17T03:00:00Z")]
        order = [(row["game_id"], row["gate"]) for row in self.build(games)["candidates"]]
        self.assertEqual(order, [("launch", "passed"), ("bulk", "passed")])  # Same gate: the launch first.


class ClimbingTests(Fixture):
    """Readings every 30 minutes in the last three hours and the same hours a day earlier."""

    def snapshots(self, series, skip=()):
        end = datetime(2026, 12, 21, 5, 45, tzinfo=timezone.utc)
        rows, stamps = [], []
        for slot in (1, 0):
            for step in range(5, -1, -1):
                stamp = (end - timedelta(days=slot, minutes=30 * step)).strftime("%Y-%m-%dT%H:%M:%SZ")
                stamps.append(stamp)
                rows += [dict(timestamp=stamp, game_id=game_id, players=pair[1 - slot]) for game_id, pair in series.items()
                         if (game_id, slot, step) not in skip]
        atomic_write(self.root / "collections.csv", csv_text(["timestamp", "games"], [dict(timestamp=stamp, games=1) for stamp in stamps]))
        atomic_write(self.root / "snapshots" / "2026-12-002.csv", csv_text(["timestamp", "game_id", "players"], rows))
        return stamps

    def test_same_hour_averages(self):
        self.save()
        skip = {("thin", 1, step) for step in range(3)}
        stamps = self.snapshots({"up": (400, 1000), "thin": (400, 1000)}, skip)
        self.assertEqual(picks.same_hour(self.root, NOW, set(stamps)), {"up": (1000, 400)})  # Three readings are too few.
        self.assertEqual(picks.same_hour(self.root, NOW, set()), {})
        # A collection that never finished does not count.
        self.assertEqual(picks.same_hour(self.root, NOW, set(stamps[:6] + stamps[9:])), {})

    def test_climbing_list(self):
        values = {"fast": (500, 1500), "rejected": (400, 800), "flat": (1000, 1100), "old": (500, 1500),
                  "small": (100, 400), "big": (6000, 12000), "frozen": (500, 1500), "unknown": (500, 1000)}
        self.save(dict(checked_at="2026-12-20T22:00:00Z", entries=[dict(game_id="rejected", call="rejected", title="R", checked_players=400)]))
        self.snapshots(values)
        ages = dict(old=61, unknown=None)
        games = [game(game_id, pair[1], "2026-12-18T10:00:00Z", age=ages.get(game_id, 5), frozen=game_id == "frozen")
                 for game_id, pair in values.items()]
        report = self.build(games)
        self.assertEqual([(row["game_id"], row["growth"], row["call"]) for row in report["climbing"]],
                         [("fast", 3.0, None), ("rejected", 2.0, "rejected"), ("unknown", 2.0, None)])
        self.assertEqual(report["counts"]["climbing"], 3)
        self.assertEqual(report["checked"][0]["growth"], 2.0)


class ScorecardTests(Fixture):
    def test_log_keeps_old_calls_and_adds_nothing_twice(self):
        self.save()
        entries = [dict(game_id="1", call="port", title="One, Two", checked_players=100), dict(game_id="2", call="odd")]
        climbing = [dict(game_id="3", name="Three", players=900, growth=2.0)]
        rows = picks.update_log(self.root, NOW, "2026-12-20T22:00:00Z", entries, climbing)
        self.assertEqual([(row["game_id"], row["kind"], row["players"]) for row in rows], [("1", "port", "100"), ("3", "climbing", "900")])
        path = self.root / "picks" / "log.csv"
        before = path.read_bytes()
        later = NOW + timedelta(hours=1)
        self.assertEqual(picks.update_log(self.root, later, "2026-12-20T22:00:00Z", entries, climbing), rows)
        self.assertEqual(path.read_bytes(), before)
        # A new check with another call is a new row, and the old one stays.
        rows = picks.update_log(self.root, later, "2026-12-21T05:00:00Z", [dict(game_id="1", call="rejected", title="One, Two")], [])
        self.assertEqual([row["kind"] for row in rows], ["port", "climbing", "rejected"])
        self.assertEqual(rows[-1]["players"], "")

    def test_grades_only_finished_days_after_the_log(self):
        log = lambda game_id, day, kind="port", players="100": dict(logged_at=f"{day}T10:00:00Z", game_id=game_id, kind=kind, name="", players=players, ratio="")
        days = {"doubled": {"2026-12-17": 2500, "2026-12-18": 5000}, "flat": {"2026-12-17": 1000, "2026-12-18": 1000, "2026-12-21": 9000},
                "gone": {"2026-12-17": 1000}}
        rows = [log(game_id, "2026-12-17") for game_id in days] + [log("new", "2026-12-20")]
        port = picks.scorecard(rows, lambda game_id: days.get(game_id, {}), "2026-12-21")[0]
        self.assertEqual(port, dict(kind="port", logged=4, graded=3, grew=1, doubled=1, big=1, median=1.0))


class OpenDayTests(unittest.TestCase):
    def test_reads_only_days_after_the_last_rolled_up_day(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fields = ["timestamp", "game_id", "players"]
            # The newest file starts before the cut-off, so the older file is never read.
            atomic_write(root / "snapshots" / "2026-12.csv", csv_text(fields, [
                dict(timestamp="2026-12-21T00:00:00Z", game_id="9", players=99999)]))
            atomic_write(root / "snapshots" / "2026-12-002.csv", csv_text(fields, [
                dict(timestamp="2026-12-20T22:00:00Z", game_id="1", players=5000),
                dict(timestamp="2026-12-21T01:00:00Z", game_id="1", players=700),
                dict(timestamp="2026-12-21T02:00:00Z", game_id="1", players=900),
                dict(timestamp="2026-12-21T02:30:00Z", game_id="1", players=4000)]))
            valid = {"2026-12-20T22:00:00Z", "2026-12-21T01:00:00Z", "2026-12-21T02:00:00Z"}
            best = picks.read_open_days(root, "2026-12-20", valid)
            self.assertEqual(dict(best), {"1": {"2026-12-21": 900}})  # 4,000 was an unfinished collection.


if __name__ == "__main__":
    unittest.main()
