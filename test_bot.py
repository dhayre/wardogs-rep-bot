"""Tests against a local stand-in for Warcon and Steam. Run: python -m unittest"""
import asyncio
import json
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from core import describe, evaluate, fit, lookup, record, search, should_card
from scoring import WEIGHTS, Signals, ban_weight, flags, score
from sources import Steam, Warcon
from store import Store

BAD = "76561198000000001"       # recent VAC ban, one team kill, online
PRIVATE = "76561198000000002"   # friends list hidden
GHOST = "76561198000000003"     # offline, watched, four team kills in an hour


def iso(hours_ago=0):
    when = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return when.isoformat().replace("+00:00", "Z")


def dossier(steam_id):
    """The parts of Warcon's player record that the bot reads."""
    names, sessions, ago = [], [], 0
    if steam_id == BAD:
        names, sessions = ["x"], [("x", 0)]
    elif steam_id == GHOST:
        names, sessions, ago = ["Ghost", "OldGhost"], [("Ghost", 72)], 72
    return {
        "names": names,
        "hiddenNames": [],
        "recent": [{"serverId": "s1", "name": name, "hiddenName": None, "joinedAt": iso(end + 1),
                    "lastSeen": iso(end), "leftAt": iso(end) if end else None}
                   for name, end in sessions],
        "watch": {"watched": steam_id == GHOST},
        "online": None,
        "summary": {"sessions": len(sessions), "minutes": 60 * len(sessions),
                    "firstSeen": iso(ago + 1) if sessions else None,
                    "lastSeen": iso(ago) if sessions else None},
    }


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")
        status, body = 200, {}
        if "GetPlayerSummaries" in url.path:
            body = {"response": {"players": [
                {"steamid": i, "personaname": "Persona",
                 "profileurl": "https://steamcommunity.com/id/custom_one/"}
                for i in q["steamids"].split(",")]}}
        elif "GetPlayerBans" in url.path:
            body = {"players": [{"SteamId": i, "NumberOfVACBans": int(i == BAD),
                                 "NumberOfGameBans": 0, "DaysSinceLastBan": 10}
                                for i in q["steamids"].split(",")]}
        elif "GetFriendList" in url.path:
            if q["steamid"] == PRIVATE:
                status = 401
            else:
                body = {"friendslist": {"friends": [
                    {"steamid": str(76561198100000000 + n)} for n in range(150)]}}
        elif url.path == "/api/live":
            body = {"live": {
                "s1": {"ok": True, "status": {"serverName": "Server One"},
                       "players": [{"steamId": BAD, "name": "x"}]},
                "s2": {"ok": False, "status": None,
                       "players": [{"steamId": PRIVATE, "name": "y"}]}}}
        elif parts[-1] == "kills":
            fed = parts[2] == "s1"      # s2 has no kill feed set up
            if q["killer"] == BAD:
                kills = [{"ts": iso(), "tags": []},
                         {"ts": "2020-01-01T00:00:00.000Z", "tags": []},
                         {"ts": iso(), "tags": ["x.VehicleExplosion"]}]
            else:
                kills = [{"ts": iso(72), "tags": []}] * 4 if q["killer"] == GHOST else []
            body = {"configured": fed, "feedAt": iso() if fed else None,
                    "kills": kills if fed else []}
        elif parts[-1] == "seen":
            hit = q["q"].lower() in "ghost oldghost"
            body = {"players": [{"steamId": GHOST, "name": "Ghost", "aliases": ["OldGhost"],
                                 "hiddenNames": [], "lastSeen": iso(72)}] if hit else []}
        elif parts[-2] == "players":
            body = {"dossier": dossier(parts[-1])}
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.steam = Steam("k", cls.base)
        cls.warcon = Warcon(cls.base, "k", ["s1"])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def run_evaluate(self, steam_id, steam=None, warcon=None):
        return asyncio.run(evaluate(steam_id, self.store, steam or self.steam,
                                    warcon or self.warcon))

    def test_sources(self):
        self.assertEqual(self.steam.friends(BAD), (150, 0))
        self.assertIsNone(self.steam.friends(PRIVATE))
        self.assertEqual(list(self.warcon.online()), [BAD])   # unreachable server skipped
        self.assertEqual(self.warcon.server_names["s1"], "Server One")
        kills, hours, fed = self.warcon.team_kills(BAD, self.warcon.player(BAD)["sessions"])
        self.assertEqual((kills, fed), (1, 1))                # old and crash kills ignored
        self.assertAlmostEqual(hours, 1.0, places=2)

    def test_evaluate(self):
        result = self.run_evaluate(BAD)
        self.assertEqual(result.value, 65)          # 100 - 30 VAC - 5 team kill
        self.assertEqual(result.unknown, [])
        self.assertEqual(list(flags(result.signals, result.value, 60)), ["ban"])

    def test_offline_player_flagged_on_record(self):
        result = self.run_evaluate(GHOST)
        why = flags(result.signals, result.value, 60)
        self.assertEqual(list(why), ["team_kills", "watchlist"])
        name, _, others = describe(GHOST, self.store)
        self.assertEqual((name, others), ("Ghost", ["OldGhost"]))

    def test_name_search_uses_warcon_history(self):
        self.assertEqual(self.store.find("ghost"), [])        # the bot never saw them itself
        self.assertEqual(asyncio.run(search("ghost", self.store, self.warcon)), ([GHOST], False))
        self.assertEqual(self.store.find("oldg"), [GHOST])    # and has the names saved now
        self.assertEqual(describe(GHOST, self.store)[0], "Ghost")

    def test_outage_is_unknown_not_clean(self):
        dead = Steam("k", "http://127.0.0.1:1")
        self.assertIn("Steam bans", self.run_evaluate(BAD, steam=dead).unknown)
        down = Warcon("http://127.0.0.1:1", "k", ["s1"])
        with self.assertLogs(level="WARNING"):
            result = self.run_evaluate(GHOST, warcon=down)
        self.assertIsNone(result.signals.team_kills)
        self.assertIn("team kills", result.unknown)
        self.assertIn("Warcon history and watchlist", result.unknown)

    def test_no_kill_feed_is_unknown_not_clean(self):
        result = self.run_evaluate(BAD, warcon=Warcon(self.base, "k", ["s2"]))
        self.assertIsNone(result.signals.team_kills)
        self.assertIn("team kills (no working kill feed)", result.unknown)
        self.store = Store(":memory:")
        result = self.run_evaluate(BAD, warcon=Warcon(self.base, "k", ["s1", "s2"]))
        self.assertEqual(result.signals.team_kills, 1)
        self.assertIn("team kills on 1 of 2 servers (no kill feed)", result.unknown)

    def test_team_kills_and_hours_cover_the_same_period(self):
        now = time.time()                   # a full list of 25 sessions, the oldest a day old
        sessions = [{"server": "s1", "start": now - n * 3600 - 60, "last": now - n * 3600,
                     "end": now - n * 3600} for n in range(25)]
        kills, hours, _ = self.warcon.team_kills(GHOST, sessions)
        self.assertEqual(kills, 0)          # the three-day-old kills are outside that day
        self.assertAlmostEqual(hours, 0.4, places=2)

    def test_scoring_limits(self):
        self.assertEqual(score(Signals(friends_checked=5, friends_banned=5))[0], 100)
        self.assertEqual(score(Signals(friends_checked=100, friends_banned=90))[0], 85)
        self.assertEqual(score(Signals(report_ages=(0,) * 20))[0], 60)
        self.assertEqual(score(Signals(report_ages=(200,)))[0], 100)

    def test_bans_fade_logarithmically(self):
        self.assertEqual(ban_weight(0), 1)
        self.assertAlmostEqual(ban_weight(730), 0.5, places=1)
        drops = [ban_weight(y * 365) - ban_weight((y + 1) * 365) for y in range(8)]
        self.assertEqual(drops, sorted(drops, reverse=True))  # each year matters less
        self.assertGreater(drops[-1], 0)
        self.assertEqual(ban_weight(9000), WEIGHTS["ban_floor"])
        old = {"NumberOfVACBans": 1, "NumberOfGameBans": 1, "DaysSinceLastBan": 9000}
        self.assertEqual(score(Signals(bans=old))[0], 95)     # 10% of 30 and of 20

    def test_notes(self):
        self.store.add_note(BAD, "1", "first")
        self.store.add_note(BAD, "2", "second")
        self.store.add_note(GHOST, "1", "other")
        self.assertEqual([n[:2] for n in self.store.notes(BAD)], [("2", "second"), ("1", "first")])
        self.assertEqual(self.store.notes(PRIVATE), [])

    def test_fit(self):
        self.assertEqual(fit([]), "")
        self.assertEqual(fit(["a", "b"]), "a\nb")
        text = fit(["x" * 300] * 10)
        self.assertLessEqual(len(text), 1024)
        self.assertTrue(text.endswith("...and 7 older"))

    def test_flags(self):
        clean = Signals(bans={}, friends_checked=100, friends_banned=19, team_kills=2, hours=0.5)
        self.assertEqual(flags(clean, 80, 60), {})
        old = {"NumberOfVACBans": 1, "DaysSinceLastBan": 2000}
        self.assertEqual(flags(Signals(bans=old), 85, 60), {})
        self.assertEqual(list(flags(Signals(friends_checked=20, friends_banned=4), 85, 60)),
                         ["friends"])
        self.assertEqual(list(flags(Signals(report_ages=(10, 200)), 91, 60)), ["report"])
        self.assertEqual(list(flags(Signals(), 59, 60)), ["score"])

    def test_cards_do_not_repeat(self):
        last = {"at": 1000, "kinds": ["ban"]}
        self.assertFalse(should_card(None, {}, True, 1000))
        self.assertTrue(should_card(None, {"ban": ""}, True, 1000))
        self.assertFalse(should_card(last, {"ban": ""}, True, 1100))      # quick rejoin
        self.assertTrue(should_card(last, {"ban": ""}, True, 9000))       # later rejoin
        self.assertFalse(should_card(last, {"ban": ""}, False, 9000))     # still on
        self.assertTrue(should_card(last, {"ban": "", "team_kills": ""}, False, 1100))

    def test_history(self):
        online = self.warcon.online()
        self.assertEqual(asyncio.run(record(online, self.store, self.steam)), {BAD})
        self.assertEqual(asyncio.run(record(online, self.store, self.steam)), set())
        names, sessions = self.store.history(BAD)
        self.assertEqual({(k, n) for k, n, *_ in names},
                         {("ingame", "x"), ("steam", "Persona"), ("custom_url", "custom_one")})
        self.assertEqual(sessions[0], 1)
        self.assertEqual(self.store.find("custom_"), [BAD])
        self.assertEqual(self.store.find("%"), [])

    def test_sessions_and_renames(self):
        joins = [bool(self.store.record_online({BAD: (name, "s1", None)}, now=when))
                 for when, name in ((1000, "old"), (1030, "old"), (9000, "new"))]
        self.assertEqual(joins, [True, False, True])
        names, sessions = self.store.history(BAD)
        self.assertEqual([n for _, n, *_ in names], ["new", "old"])
        self.assertEqual((sessions[0], sessions[3]), (2, 30))

    def test_imported_names_keep_real_dates(self):
        self.store.record_online({GHOST: ("Ghost", "s1", None)}, now=5000)
        asyncio.run(lookup(GHOST, self.store, self.warcon))
        rows = {name: (first, last) for _, name, first, last in self.store.history(GHOST)[0]}
        self.assertEqual(rows["OldGhost"], (None, None))      # Warcon gives no date for it
        self.assertEqual(rows["Ghost"][0], 5000)              # earliest sighting wins
        self.assertGreater(rows["Ghost"][1], 5000)            # and so does the latest

    def test_reports(self):
        s = self.store
        first = s.add_report(BAD, "a", "tk")
        self.assertIsNone(s.add_report(BAD, "a", "again"))
        self.assertEqual(s.report_ages(BAD), ())              # pending never counts
        self.assertTrue(s.review(first, True, "staff"))
        s.review(s.add_report(BAD, "a", "more"), True, "staff")
        self.assertEqual(len(s.report_ages(BAD)), 1)          # one per reporter


if __name__ == "__main__":
    unittest.main()
