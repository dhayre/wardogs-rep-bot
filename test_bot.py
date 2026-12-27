"""Tests against a local stand-in for Warcon and Steam. Run: python -m unittest"""
import asyncio
import json
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from core import evaluate, record
from scoring import Signals, score
from sources import Steam, Warcon
from store import Store

BAD = "76561198000000001"
PRIVATE = "76561198000000002"


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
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
            body = {"live": {"s1": {"ok": True, "players": [{"steamId": BAD, "name": "x"}]},
                             "s2": {"ok": False, "players": [{"steamId": PRIVATE, "name": "y"}]}}}
        elif url.path.endswith("/kills"):
            now = datetime.now(timezone.utc).isoformat()
            body = {"kills": [{"ts": now, "tags": []},
                              {"ts": "2020-01-01T00:00:00.000Z", "tags": []},
                              {"ts": now, "tags": ["x.VehicleExplosion"]}]}
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.steam = Steam("k", base)
        cls.warcon = Warcon(base, "k", ["s1"])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_sources(self):
        self.assertEqual(self.steam.friends(BAD), (150, 0))
        self.assertIsNone(self.steam.friends(PRIVATE))
        self.assertEqual(list(self.warcon.online()), [BAD])   # unreachable server skipped
        self.assertEqual(self.warcon.team_kills(BAD), 1)      # old and crash kills ignored

    def test_evaluate(self):
        value, reasons, unknown = asyncio.run(
            evaluate(BAD, Store(":memory:"), self.steam, self.warcon))
        self.assertEqual(value, 65)          # 100 - 30 VAC - 5 team kill
        self.assertEqual(unknown, [])

    def test_outage_is_unknown_not_clean(self):
        dead = Steam("k", "http://127.0.0.1:1")
        _, _, unknown = asyncio.run(evaluate(BAD, Store(":memory:"), dead, self.warcon))
        self.assertIn("Steam bans", unknown)

    def test_scoring_limits(self):
        self.assertEqual(score(Signals(friends_checked=5, friends_banned=5))[0], 100)
        self.assertEqual(score(Signals(friends_checked=100, friends_banned=90))[0], 85)
        self.assertEqual(score(Signals(report_ages=(0,) * 20))[0], 60)
        self.assertEqual(score(Signals(report_ages=(200,)))[0], 100)

    def test_history(self):
        s = Store(":memory:")
        asyncio.run(record(self.warcon.online(), s, self.steam))
        names, sessions = s.history(BAD)
        self.assertEqual({(k, n) for k, n, *_ in names},
                         {("ingame", "x"), ("steam", "Persona"), ("custom_url", "custom_one")})
        self.assertEqual(sessions[0], 1)
        self.assertEqual(s.find("custom_"), [BAD])
        self.assertEqual(s.find("%"), [])

    def test_sessions_and_renames(self):
        s = Store(":memory:")
        for when, name in ((1000, "old"), (1030, "old"), (9000, "new")):
            s.record_online({BAD: (name, "s1", None)}, now=when)
        names, sessions = s.history(BAD)
        self.assertEqual([n for _, n, *_ in names], ["new", "old"])
        self.assertEqual((sessions[0], sessions[3]), (2, 30))

    def test_reports(self):
        s = Store(":memory:")
        first = s.add_report(BAD, "a", "tk")
        self.assertIsNone(s.add_report(BAD, "a", "again"))
        self.assertEqual(s.report_ages(BAD), ())              # pending never counts
        self.assertTrue(s.review(first, True, "staff"))
        s.review(s.add_report(BAD, "a", "more"), True, "staff")
        self.assertEqual(len(s.report_ages(BAD)), 1)          # one per reporter


if __name__ == "__main__":
    unittest.main()
