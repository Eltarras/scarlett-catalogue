"""The times to beat, on made-up rows in the shapes IGDB's documentation gives."""
import datetime
import email.message
import http.client
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for folder in (HERE, os.path.join(ROOT, "tools")):
    if folder not in sys.path:
        sys.path.insert(0, folder)

from cat import times  # noqa: E402
from cat.times import Igdb, TimesError  # noqa: E402
from test_workflows import parse_yaml  # noqa: E402

HOUR = 3600
MODES = [{"id": 1, "slug": "single-player"}, {"id": 2, "slug": "multiplayer"}, {"id": 3, "slug": "co-operative"}]
PLATFORMS = [{"id": 100 + n, "slug": slug} for n, slug in enumerate(sorted(times.SYSTEMS))] + [{"id": 6, "slug": "win"}]
SNES = next(p["id"] for p in PLATFORMS if p["slug"] == "snes")
SFAM = next(p["id"] for p in PLATFORMS if p["slug"] == "sfam")


def row(game, story=10 * HOUR, extras=20 * HOUR, everything=30 * HOUR, count=5, **more):
    value = {"id": game, "game_id": game, "hastily": story, "normally": extras, "completely": everything, "count": count}
    value.update(more)
    return {k: v for k, v in value.items() if v is not None}


def game(number, name="A game", modes=(1,), platforms=(6,)):
    return {"id": number, "name": name, "game_modes": list(modes), "platforms": list(platforms)}


def copy(number, source, uid):
    return {"id": number * 10 + source, "game": number, "external_game_source": source, "uid": uid}


def build(rows, games, copies, modes=MODES, platforms=PLATFORMS):
    return times.build(rows, games, copies, modes, platforms, say=lambda _: None)


class Service:
    """Stands in for IGDB: answers the queries the job sends from rows in memory, and refuses any other."""

    def __init__(self, tables, failures=()):
        self.tables, self.failures, self.asked = tables, list(failures), []

    def open(self, request, timeout=None):
        url, body = request.full_url, request.data.decode("utf-8")
        self.asked.append((url, body, dict(request.header_items())))
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, int):
                raise urllib.error.HTTPError(url, failure, "no", email.message.Message(), io.BytesIO(b"secret-value"))
            if isinstance(failure, bytes):
                return io.BytesIO(failure)
            if failure is not None:
                raise failure
        if url == times.TOKEN_URL:
            return io.BytesIO(b'{"access_token":"token-value","expires_in":5587808,"token_type":"bearer"}')
        match = re.fullmatch(r"fields ([a-z_,]+); where (.+); sort id asc; limit 500;", body)
        rows = sorted(self.tables[url.removeprefix(times.API)], key=lambda r: r["id"])
        for condition in match.group(2).split(" & "):
            key, sign, value = re.fullmatch(r"([a-z_]+) (>=|>|=) (.+)", condition).groups()
            if value.startswith("("):
                wanted = {int(v) for v in value[1:-1].split(",")}
                assert sign == "=" and len(wanted) <= 500
                rows = [r for r in rows if r.get(key) in wanted]
            else:
                least = int(value) + (1 if sign == ">" else 0)
                rows = [r for r in rows if r.get(key, 0) >= least]
        fields = set(match.group(1).split(",")) | {"id"}
        return io.BytesIO(json.dumps([{k: v for k, v in r.items() if k in fields} for r in rows[:500]]).encode())


def igdb(service, waits=None):
    return Igdb("client-value", "secret-value", service, (waits if waits is not None else []).append)


def tables(count):
    return {
        "game_time_to_beats": [row(n) for n in range(1, count + 1)] + [row(count + 1, count=2)],
        "games": [game(n, f"Game {n}") for n in range(1, count + 2)],
        "external_games": [copy(n, 1, str(1000 + n)) for n in range(1, count + 2)] + [copy(1, 26, "epic")],
        "game_modes": MODES,
        "platforms": PLATFORMS,
    }


class RulesTest(unittest.TestCase):
    def test_seconds_become_minutes(self):
        self.assertEqual(times.minutes(row(1, 156600, 414000, 624600)), [2610, 6900, 10410])
        self.assertEqual(times.minutes(row(1, 89, 90, 20)), None)
        self.assertEqual(times.minutes(row(1, 20, 89, 90)), [1, 1, 2])

    def test_three_players_at_least(self):
        self.assertIsNone(times.minutes(row(1, count=2)))
        self.assertIsNone(times.minutes(row(1, count=None)))
        self.assertIsNotNone(times.minutes(row(1, count=3)))

    def test_missing_times_are_zero_and_none_at_all_is_nothing(self):
        self.assertEqual(times.minutes(row(1, extras=None)), [600, 0, 1800])
        self.assertEqual(times.minutes(row(1, story=0, everything=-5)), [0, 1200, 0])
        self.assertIsNone(times.minutes(row(1, None, None, None)))
        self.assertIsNone(times.minutes(row(1, "10", True, 1.5)))

    def test_times_that_fall_are_left_out(self):
        self.assertIsNone(times.minutes(row(1, 20 * HOUR, 10 * HOUR, 30 * HOUR)))
        self.assertIsNone(times.minutes(row(1, 20 * HOUR, None, 10 * HOUR)))
        self.assertIsNotNone(times.minutes(row(1, HOUR, HOUR, HOUR)))

    def test_a_game_gets_its_ids_by_store(self):
        made = build([row(1, count=29)], [game(1, "Elden Ring")], [
            copy(1, 1, "1245620"), copy(1, 1, "1245620"), copy(1, 11, "9p3j32ctxlrz"), copy(1, 5, "1207658924"), copy(1, 26, "abc")])
        self.assertEqual(made, [{"times": [600, 1200, 1800], "players": 29, "steam": ["1245620"], "gog": ["1207658924"],
                                 "xbox": ["9P3J32CTXLRZ"]}])

    def test_ids_of_another_shape_are_left_out(self):
        copies = [copy(1, 1, uid) for uid in ("app/10", "010", "", None, 10, "١٢")] + [copy(1, 11, "SHORT"), copy(1, 1, " 10 ")]
        self.assertEqual(build([row(1)], [game(1)], copies)[0].get("steam"), ["10"])
        self.assertNotIn("xbox", build([row(1)], [game(1)], copies)[0])

    def test_a_console_game_goes_by_name_and_system(self):
        made = build([row(1)], [game(1, " Super  Mario World ", platforms=(SNES, SFAM, 6))], [])
        self.assertEqual(made, [{"name": "Super Mario World", "times": [600, 1200, 1800], "players": 5, "systems": ["snes"]}])

    def test_what_two_games_share_finds_neither_even_when_one_is_left_out(self):
        games = [game(1, "Aladdin", platforms=(SNES,)), game(2, "ALADDIN!", platforms=(SNES,)), game(3, "Other", platforms=(SNES,))]
        made = build([row(1), row(2, count=1), row(3)], games, [copy(1, 1, "10"), copy(2, 1, "20"), copy(2, 5, "7"), copy(3, 5, "7")])
        self.assertEqual(made, [{"times": [600, 1200, 1800], "players": 5, "steam": ["10"]},
                                {"name": "Other", "times": [600, 1200, 1800], "players": 5, "systems": ["snes"]}])

    def test_a_game_nothing_can_match_is_left_out(self):
        self.assertEqual(build([row(1), row(2)], [game(1)], []), [])

    def test_games_only_played_against_others_are_left_out(self):
        copies = [copy(n, 1, str(n)) for n in (1, 2, 3, 4)]
        made = build([row(n) for n in (1, 2, 3, 4)],
                     [game(1, modes=(2,)), game(2, modes=(2, 3)), game(3, modes=()), game(4)], copies)
        self.assertEqual([g["steam"] for g in made], [["2"], ["4"]])

    def test_modes_under_another_name_stop_the_job(self):
        with self.assertRaisesRegex(TimesError, "game_modes"):
            build([row(1)], [game(1)], [copy(1, 1, "1")], modes=MODES[:2])

    def test_a_system_under_another_name_is_reported(self):
        said = []
        times.build([row(1)], [game(1)], [copy(1, 1, "1")], MODES, [p for p in PLATFORMS if p["slug"] != "snes"], said.append)
        self.assertIn("won't match): snes", said[0])

    def test_of_two_rows_for_a_game_the_one_with_more_players_counts(self):
        rows = [row(1, count=9), row(1, HOUR, HOUR, HOUR, count=4)]
        for order in (rows, rows[::-1]):
            self.assertEqual(build(order, [game(1)], [copy(1, 1, "1")])[0]["players"], 9)


class IgdbTest(unittest.TestCase):
    def test_every_page_is_read_and_the_file_made(self):
        service = Service(tables(1203))
        made = times.collect(igdb(service), say=lambda _: None)
        self.assertEqual(len(made), 1203)
        self.assertEqual(made[0], {"times": [600, 1200, 1800], "players": 5, "steam": ["1001"]})
        asked = [url.removeprefix(times.API) for url, _, _ in service.asked]
        self.assertEqual([asked.count(k) for k in ("game_time_to_beats", "game_modes", "platforms")], [3, 1, 1])

    def test_a_full_last_page_ends(self):
        self.assertEqual(len(times.collect(igdb(Service(tables(499))), say=lambda _: None)), 499)
        self.assertEqual(len(times.collect(igdb(Service(tables(500))), say=lambda _: None)), 500)

    def test_the_key_goes_only_where_it_belongs(self):
        service = Service(tables(1))
        times.collect(igdb(service), say=lambda _: None)
        sign_in = service.asked[0]
        self.assertEqual(sign_in[0], times.TOKEN_URL)
        self.assertEqual(urllib.parse.parse_qs(sign_in[1])["grant_type"], ["client_credentials"])
        for url, body, headers in service.asked[1:]:
            self.assertTrue(url.startswith(times.API))
            self.assertNotIn("secret-value", url + body + str(headers))
            self.assertEqual(headers["Authorization"], "Bearer token-value")
            self.assertEqual(headers["Client-id"], "client-value")

    def test_it_stays_under_the_rate(self):
        waits = []
        service = Service(tables(1))
        times.collect(igdb(service, waits), say=lambda _: None)
        self.assertEqual(len(waits), len(service.asked))
        self.assertTrue(all(wait > 0.25 for wait in waits))

    def test_it_tries_again_when_busy_and_then_gives_up(self):
        waits = []
        self.assertEqual(len(times.collect(igdb(Service(tables(1), [None, 429, 503]), waits), say=lambda _: None)), 1)
        self.assertIn(2, waits)
        self.assertIn(4, waits)
        with self.assertRaisesRegex(TimesError, "answered 500") as caught:
            times.collect(igdb(Service(tables(1), [500] * 9)), say=lambda _: None)
        self.assertNotIn("secret-value", str(caught.exception))

    def test_an_answer_that_breaks_off_is_asked_for_again(self):
        failures = [None, http.client.IncompleteRead(b"[{"), ConnectionResetError(), b"[{"]
        self.assertEqual(len(times.collect(igdb(Service(tables(1), failures)), say=lambda _: None)), 1)
        with self.assertRaisesRegex(TimesError, "isn't JSON"):
            times.collect(igdb(Service(tables(1), [b"<html>"] * 4)), say=lambda _: None)

    def test_a_refusal_isnt_tried_again(self):
        for code in (400, 401, 403, 302):
            service = Service(tables(1), [code])
            with self.assertRaisesRegex(TimesError, f"answered {code}"):
                times.collect(igdb(service), say=lambda _: None)
            self.assertEqual(len(service.asked), 1)

    def test_no_key_no_request(self):
        for client, secret in ((None, "a"), ("a", ""), (None, None)):
            with self.assertRaises(TimesError):
                Igdb(client, secret)


class FileTest(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 23, 4, 0, tzinfo=datetime.timezone.utc)

    def write(self, count, published=None, least=1):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "times.json")
            wrote = times.write(igdb(Service(tables(count))), path, published, least, self.NOW, say=lambda _: None)
            self.assertEqual(wrote, os.path.exists(path))
            if not wrote:
                return None
            with open(path, "rb") as file:
                return file.read()

    def test_the_file(self):
        value = json.loads(self.write(2))
        self.assertEqual(value, {"format": 1, "source": "IGDB", "made": "2026-12-23T04:00:00Z", "games": [
            {"times": [600, 1200, 1800], "players": 5, "steam": ["1001"]},
            {"times": [600, 1200, 1800], "players": 5, "steam": ["1002"]}]})

    def test_nothing_is_written_when_nothing_changed(self):
        self.assertIsNone(self.write(2, self.write(2)))
        self.assertIsNotNone(self.write(3, self.write(2)))

    def test_a_small_or_shrunken_file_is_refused(self):
        with self.assertRaisesRegex(TimesError, "fewer than 5"):
            self.write(4, least=5)
        with self.assertRaisesRegex(TimesError, "5 games with times, where 9 are published"):
            self.write(5, self.write(9))
        self.assertIsNotNone(self.write(6, self.write(9)))

    def test_losing_one_stores_ids_is_refused(self):
        published = json.loads(self.write(9))
        for game in published["games"]:
            game["gog"] = ["1"]
        with self.assertRaisesRegex(TimesError, "0 games with gog, where 9 are published"):
            self.write(9, json.dumps(published).encode())

    def test_a_published_file_that_cant_be_read_or_is_empty_doesnt_matter(self):
        for published in (b"<html>", b"[]", b'{"format":2,"games":[1]}', b'{"format":1,"games":[]}'):
            self.assertIsNotNone(self.write(1, published))

    def test_no_games_is_a_file_too(self):
        self.assertEqual(times.games_in(times.text([], "now")), [])


class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def read(name):
            with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as file:
                return parse_yaml(file.read())
        cls.workflow, cls.publish = read("times.yml"), read("publish.yml")

    def test_it_is_off_until_the_variable_is_set(self):
        make, save = self.workflow["jobs"]["make"], self.workflow["jobs"]["save"]
        self.assertEqual(make["if"], "(vars.TIMES_TO_BEAT == 'true' || vars.TIMES_TO_BEAT == 'trial') && github.ref == 'refs/heads/main'")
        self.assertEqual(save["if"], "vars.TIMES_TO_BEAT == 'true' && needs.make.outputs.changed == 'true'")
        self.assertEqual(save["needs"], "make")

    def test_the_job_with_the_key_cant_write_and_the_other_has_no_key(self):
        make, save = self.workflow["jobs"]["make"], self.workflow["jobs"]["save"]
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(make["permissions"], {"contents": "read"})
        self.assertEqual(save["permissions"], {"contents": "write"})
        self.assertNotIn("secrets.", str(save))
        self.assertEqual([s["name"] for s in make["steps"] if "secrets." in str(s)], ["Make the file"])

    def test_it_cant_take_a_waiting_publishs_place(self):
        # GitHub cancels a group's waiting run when another joins it, so the two stay apart and push again instead.
        self.assertNotEqual(self.workflow["concurrency"]["group"], self.publish["concurrency"]["group"])
        self.assertIn("pull --quiet --rebase", str(self.publish["jobs"]["publish"]["steps"]))
        self.assertIn("git reset --quiet --hard FETCH_HEAD", str(self.workflow["jobs"]["save"]["steps"]))

    def test_publishing_keeps_the_times(self):
        run = next(s["run"] for s in self.publish["jobs"]["publish"]["steps"] if s.get("name") == "Commit it to gh-pages")
        keep, clean, back = (run.index(t) for t in ('cp "$pages/v1/time-to-beat.json"', "rm -rf --quiet", 'cp "$times"'))
        self.assertLess(keep, clean)
        self.assertLess(clean, back)


if __name__ == "__main__":
    unittest.main()
