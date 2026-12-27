"""Warcon and Steam readers (standard library only)."""
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

EXCLUDED_TAGS = ("VehicleExplosion",)  # vehicle crashes blame the driver or pilot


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

    def _get(self, path, **params):
        return get_json(f"{self.origin}{path}?{urllib.parse.urlencode(params)}", self.headers)

    def online(self):
        """{steam_id: (name, server_id, hidden_name)} for every server that answered."""
        live = self._get("/api/live", ids=",".join(self.server_ids))["live"]
        return {p["steamId"]: (p["name"], sid, p.get("hiddenName"))
                for sid, server in live.items() if server.get("ok")
                for p in server.get("players") or []}

    def team_kills(self, steam_id, days=30):
        since = datetime.now(timezone.utc) - timedelta(days=days)
        count = 0
        for sid in self.server_ids:
            data = self._get(f"/api/servers/{sid}/kills", killer=steam_id,
                             kind="teamKill", limit=200)
            for k in data["kills"]:
                when = datetime.fromisoformat(k["ts"].replace("Z", "+00:00"))
                excluded = any(x in t for t in k.get("tags") or [] for x in EXCLUDED_TAGS)
                if when >= since and not excluded:
                    count += 1
        return count
