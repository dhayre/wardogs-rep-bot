"""Warcon and Steam readers (standard library only)."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

EXCLUDED_TAGS = ("VehicleExplosion",)  # vehicle crashes blame the driver or pilot
RECENT_SESSIONS = 25    # how many of a player's latest sessions Warcon's player record lists
DAY = 86400


class LookupFailed(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "wardogs-rep-bot", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        # never put the URL in the message: Steam URLs contain the API key
        raise LookupFailed(f"HTTP {e.code}", e.code) from None
    except (OSError, ValueError) as e:
        raise LookupFailed(type(e).__name__) from None


def timestamp(iso):
    """Seconds since 1970 for one of Warcon's ISO times; None stays None."""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


class Steam:
    def __init__(self, key, base="https://api.steampowered.com"):
        self.key, self.base = key, base

    def _get(self, path, **params):
        query = urllib.parse.urlencode({"key": self.key, **params})
        return get_json(f"{self.base}/ISteamUser/{path}/?{query}")

    def bans(self, ids):
        rows = {}
        for i in range(0, len(ids), 100):       # API limit: 100 IDs per call
            data = self._get("GetPlayerBans/v1", steamids=",".join(ids[i:i + 100]))
            rows.update({p["SteamId"]: p for p in data["players"]})
        return rows

    def profiles(self, ids):
        """{steam_id: (display_name, custom_url_name or None)}"""
        out = {}
        for i in range(0, len(ids), 100):
            data = self._get("GetPlayerSummaries/v2", steamids=",".join(ids[i:i + 100]))
            for p in data["response"]["players"]:
                url = p.get("profileurl", "").rstrip("/")
                vanity = url.rsplit("/", 1)[-1] if "/id/" in url else None
                out[p["steamid"]] = (p.get("personaname", ""), vanity)
        return out

    def friends(self, steam_id, cap=500):
        """(checked, banned), or None if the list is private."""
        try:
            data = self._get("GetFriendList/v1", steamid=steam_id, relationship="friend")
        except LookupFailed as e:
            if e.status == 401:
                return None
            raise
        ids = [f["steamid"] for f in data.get("friendslist", {}).get("friends", [])][:cap]
        rows = self.bans(ids) if ids else {}
        banned = sum(1 for p in rows.values()
                     if p.get("NumberOfVACBans") or p.get("NumberOfGameBans"))
        return len(rows), banned


class Warcon:
    def __init__(self, origin, key, server_ids):
        self.origin, self.server_ids = origin.rstrip("/"), server_ids
        self.headers = {"Authorization": f"Bearer {key}"}
        self.server_names = {}      # filled by online()

    def _get(self, path, **params):
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        return get_json(f"{self.origin}{path}{query}", self.headers)

    def online(self):
        """{steam_id: (name, server_id, hidden_name)} for every server that answered."""
        live = self._get("/api/live", ids=",".join(self.server_ids))["live"]
        players = {}
        for sid, server in live.items():
            self.server_names[sid] = (server.get("status") or {}).get("serverName") or sid
            if server.get("ok"):
                for p in server.get("players") or []:
                    players[p["steamId"]] = (p["name"], sid, p.get("hiddenName"))
        return players

    def player(self, steam_id):
        """Warcon's history of one player on all the servers the key covers."""
        d = self._get(f"/api/servers/{self.server_ids[0]}/players/{steam_id}")["dossier"]
        totals = d["summary"]
        return {
            "names": d["names"],        # most recent first, empty if never seen
            "hidden": [[h["name"], timestamp(h["firstSeen"]), timestamp(h["lastSeen"])]
                       for h in d.get("hiddenNames") or []],
            "sessions": [{"server": s["serverId"], "name": s["name"], "hidden": s.get("hiddenName"),
                          "start": timestamp(s["joinedAt"]), "last": timestamp(s["lastSeen"]),
                          "end": timestamp(s["leftAt"] or s["lastSeen"])} for s in d["recent"]],
            "watched": bool(d["watch"]["watched"]),
            "count": totals["sessions"], "hours": totals["minutes"] / 60,
            "first": timestamp(totals["firstSeen"]), "last": timestamp(totals["lastSeen"]),
            "online": d["online"]["serverName"] if d["online"] else None,
        }

    def search(self, text):
        """Players whose name or SteamID matches, from each server's history."""
        found = {}
        for sid in self.server_ids:
            data = self._get(f"/api/servers/{sid}/players/seen", q=text, limit=10)
            for p in data["players"]:
                row = found.setdefault(p["steamId"], {"id": p["steamId"], "names": [],
                                                      "hidden": [], "sessions": []})
                row["names"] += [p["name"], *p["aliases"]]
                row["hidden"] += [[n, None, None] for n in p.get("hiddenNames") or []]
                row["sessions"].append({"name": p["name"], "hidden": None, "start": None,
                                        "last": timestamp(p["lastSeen"])})
        return list(found.values())

    def team_kills(self, steam_id, sessions, days=30):
        """(team kills, hours played, servers with a working kill feed), all over one period:
        the last `days`, or less if the player's listed sessions do not reach back that far."""
        oldest = time.time() - days * DAY
        since = oldest
        if len(sessions) >= RECENT_SESSIONS:
            since = max(since, min(s["last"] for s in sessions))
        count, fed = 0, set()
        for sid in self.server_ids:
            data = self._get(f"/api/servers/{sid}/kills", killer=steam_id,
                             kind="teamKill", limit=200)
            if not data.get("configured") or (timestamp(data.get("feedAt")) or 0) < oldest:
                continue        # no working feed: an empty list here would mean nothing
            fed.add(sid)
            for k in data["kills"]:
                excluded = any(x in t for t in k.get("tags") or [] for x in EXCLUDED_TAGS)
                if timestamp(k["ts"]) >= since and not excluded:
                    count += 1
        seconds = sum(max(0, s["end"] - max(s["start"], since))
                      for s in sessions if s["server"] in fed)
        return count, seconds / 3600, len(fed)

    def player_url(self, steam_id, server_id=None):
        """The player's page in the Warcon panel."""
        return f"{self.origin}/server/{server_id or self.server_ids[0]}/players/{steam_id}"
