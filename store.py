"""SQLite storage: reports, notes, names, sessions, lookup cache."""
import json
import sqlite3
import time

DAY = 86400


class Store:
    def __init__(self, path="rep.db"):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY, target TEXT, reporter TEXT,
            reason TEXT, created REAL, status TEXT DEFAULT 'pending', reviewer TEXT);
        CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, target TEXT, author TEXT,
            text TEXT, created REAL);
        CREATE INDEX IF NOT EXISTS notes_target ON notes(target);
        CREATE TABLE IF NOT EXISTS names(steam_id TEXT, kind TEXT, name TEXT,
            first_seen REAL, last_seen REAL, PRIMARY KEY(steam_id, kind, name));
        CREATE TABLE IF NOT EXISTS sessions(steam_id TEXT, server_id TEXT,
            started REAL, ended REAL);
        CREATE INDEX IF NOT EXISTS sessions_player ON sessions(steam_id, ended);
        CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, value TEXT, expires REAL);
        """)
        with self.db:
            self.db.execute("DELETE FROM cache WHERE expires<=?", (time.time(),))

    def add_report(self, target, reporter, reason):
        """None if this reporter already has one pending on this player."""
        if self.db.execute("SELECT 1 FROM reports WHERE target=? AND reporter=? AND status='pending'",
                           (target, reporter)).fetchone():
            return None
        with self.db:
            return self.db.execute(
                "INSERT INTO reports(target,reporter,reason,created) VALUES(?,?,?,?)",
                (target, reporter, reason[:300], time.time())).lastrowid

    def pending(self):
        return self.db.execute("SELECT id,target,reporter,reason FROM reports "
                               "WHERE status='pending' ORDER BY id LIMIT 10").fetchall()

    def review(self, report_id, confirm, reviewer):
        with self.db:
            return self.db.execute(
                "UPDATE reports SET status=?, reviewer=? WHERE id=? AND status='pending'",
                ("confirmed" if confirm else "rejected", reviewer, report_id)).rowcount == 1

    def report_ages(self, target):
        rows = self.db.execute("SELECT MAX(created) FROM reports WHERE target=? AND "
                               "status='confirmed' GROUP BY reporter", (target,)).fetchall()
        return tuple((time.time() - r[0]) / DAY for r in rows)

    def add_note(self, target, author, text):
        with self.db:
            self.db.execute("INSERT INTO notes(target,author,text,created) VALUES(?,?,?,?)",
                            (target, author, text, time.time()))

    def notes(self, target):
        """(author, text, created) for each staff note on a player, newest first."""
        return self.db.execute("SELECT author,text,created FROM notes WHERE target=? "
                               "ORDER BY id DESC", (target,)).fetchall()

    def get(self, key):
        row = self.db.execute("SELECT value FROM cache WHERE key=? AND expires>?",
                              (key, time.time())).fetchone()
        return (True, json.loads(row[0])) if row else (False, None)

    def put(self, key, value, ttl):
        with self.db:
            self.db.execute("REPLACE INTO cache VALUES(?,?,?)",
                            (key, json.dumps(value), time.time() + ttl))

    def _name(self, steam_id, kind, name, first, last):
        """Keeps the earliest first and latest last sighting; None means the date isn't known."""
        if name:
            self.db.execute(
                "INSERT INTO names VALUES(?,?,?,?,?) ON CONFLICT(steam_id,kind,name) DO UPDATE SET "
                "first_seen=MIN(COALESCE(first_seen,excluded.first_seen),"
                "               COALESCE(excluded.first_seen,first_seen)), "
                "last_seen=MAX(COALESCE(last_seen,excluded.last_seen),"
                "              COALESCE(excluded.last_seen,last_seen))",
                (steam_id, kind, name, first, last))

    def record_online(self, online, now=None, gap=300):
        """Saves in-game names and sessions. Returns who started a new session (just joined):
        not seen on that server for more than `gap` seconds."""
        now = now or time.time()
        joined = set()
        with self.db:
            for steam_id, (name, server_id, hidden) in online.items():
                self._name(steam_id, "ingame", name, now, now)
                self._name(steam_id, "anonymous", hidden, now, now)
                changed = self.db.execute(
                    "UPDATE sessions SET ended=? WHERE steam_id=? AND server_id=? AND ended>=?",
                    (now, steam_id, server_id, now - gap)).rowcount
                if not changed:
                    self.db.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                                    (steam_id, server_id, now, now))
                    joined.add(steam_id)
        return joined

    def import_names(self, steam_id, seen):
        """Saves the names found in Warcon's history of a player."""
        with self.db:
            for s in seen["sessions"]:
                self._name(steam_id, "ingame", s["name"], s["start"], s["last"])
                self._name(steam_id, "anonymous", s["hidden"], s["start"], s["last"])
            for name in seen["names"]:
                self._name(steam_id, "ingame", name, None, None)
            for name, first, last in seen["hidden"]:
                self._name(steam_id, "anonymous", name, first, last)

    def record_profiles(self, profiles, now=None):
        now = now or time.time()
        with self.db:
            for steam_id, (persona, vanity) in profiles.items():
                self._name(steam_id, "steam", persona, now, now)
                self._name(steam_id, "custom_url", vanity, now, now)

    def find(self, text):
        """SteamIDs matching an exact ID or part of any recorded name (10 at most)."""
        like = "%" + text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        rows = self.db.execute(
            "SELECT steam_id FROM names WHERE steam_id=? OR name LIKE ? ESCAPE '!' "
            "GROUP BY steam_id ORDER BY MAX(last_seen) DESC LIMIT 10", (text, like)).fetchall()
        return [r[0] for r in rows]

    def history(self, steam_id):
        """(names, newest first; (sessions, first, last, seconds) as seen by this bot)."""
        names = self.db.execute(
            "SELECT kind,name,first_seen,last_seen FROM names WHERE steam_id=? "
            "ORDER BY last_seen DESC, rowid", (steam_id,)).fetchall()
        sessions = self.db.execute(
            "SELECT COUNT(*), MIN(started), MAX(ended), SUM(ended-started) "
            "FROM sessions WHERE steam_id=?", (steam_id,)).fetchone()
        return names, sessions
