"""Gathers what is known about one player. A failed lookup is 'unknown', never 'clean'."""
import asyncio
import logging
from dataclasses import dataclass

from scoring import Signals, score
from sources import LookupFailed

DAY = 86400
BAD_ANSWER = (LookupFailed, KeyError, TypeError, ValueError)    # no reply, or an odd one


@dataclass
class Result:
    value: int
    reasons: list
    unknown: list
    signals: Signals
    seen: dict | None       # Warcon's history of the player; None if it couldn't be read


async def cached(store, key, ttl, fn, *args):
    hit, value = store.get(key)
    if hit:
        return value
    value = await asyncio.to_thread(fn, *args)
    store.put(key, value, ttl)
    return value


async def refresh_profiles(ids, store, steam):
    """Saves Steam display names, at most once a day per player."""
    due = [i for i in ids if not store.get(f"profile:{i}")[0]]
    if not due:
        return
    try:
        profiles = await asyncio.to_thread(steam.profiles, due)
    except BAD_ANSWER:
        return                      # try again next time
    store.record_profiles(profiles)
    for i in profiles:
        store.put(f"profile:{i}", 1, DAY)


async def record(online, store, steam):
    """History for everyone online. Returns who just joined."""
    joined = store.record_online(online)
    await refresh_profiles(list(online), store, steam)
    return joined


async def lookup(steam_id, store, warcon):
    """Warcon's history of a player, with its names saved here too. None if it can't be read."""
    try:
        seen = await cached(store, f"player:{steam_id}", 60, warcon.player, steam_id)
    except BAD_ANSWER as e:
        logging.warning("Warcon player lookup failed: %r", e)
        return None
    store.import_names(steam_id, seen)
    return seen


async def search(text, store, warcon):
    """(SteamIDs matching part of a name, whether Warcon failed to answer)."""
    found = store.find(text)
    try:
        rows = await asyncio.to_thread(warcon.search, text)
    except BAD_ANSWER as e:
        logging.warning("Warcon player search failed: %r", e)
        return found, True
    for row in rows:
        store.import_names(row["id"], row)
    return list(dict.fromkeys(found + [row["id"] for row in rows]))[:10], False


def describe(steam_id, store, online=None):
    """(in-game name or None, Steam name or None, other in-game names)."""
    names = store.history(steam_id)[0]
    ingame = [name for kind, name, *_ in names if kind == "ingame"]
    live = (online or {}).get(steam_id)
    current = live[0] if live else next(iter(ingame), None)
    persona = next((name for kind, name, *_ in names if kind == "steam"), None)
    return current, persona, [name for name in ingame if name != current]


def fit(lines, limit=1024):
    """Joins as many whole lines as fit in a Discord field, and says how many were left out."""
    text = "\n".join(lines)
    kept = len(lines)
    while len(text) > limit:
        kept -= 1
        text = "\n".join([*lines[:kept], f"...and {len(lines) - kept} older"])
    return text


def should_card(last, why, joined, now, repeat=3600):
    """`why` is the flags found now, `last` the previous card ({"at", "kinds"}) or None.
    Post for anything new, and again for a rejoin once `repeat` seconds have passed."""
    if not why:
        return False
    if last is None or set(why) - set(last["kinds"]):
        return True
    return joined and now - last["at"] >= repeat


async def evaluate(steam_id, store, steam, warcon):
    seen = await lookup(steam_id, store, warcon)
    s = Signals(report_ages=store.report_ages(steam_id))
    try:
        rows = await cached(store, f"bans:{steam_id}", DAY, steam.bans, [steam_id])
        s.bans = rows.get(steam_id)
    except BAD_ANSWER:
        pass
    try:
        friends = await cached(store, f"friends:{steam_id}", 7 * DAY, steam.friends, steam_id)
        if friends:
            s.friends_checked, s.friends_banned = friends
    except BAD_ANSWER:
        pass
    if seen:
        s.watched = seen["watched"]
        try:
            kills, hours, fed = await cached(store, f"teamkills:{steam_id}", 300, warcon.team_kills,
                                             steam_id, seen["sessions"])
            servers = len(warcon.server_ids)
            s.hours = hours
            if not fed:
                s.tk_note = "team kills (no working kill feed)"
            else:
                s.team_kills = kills
                if fed < servers:
                    s.tk_note = f"team kills on {servers - fed} of {servers} servers (no kill feed)"
        except BAD_ANSWER:
            pass
    value, reasons, unknown = score(s)
    if seen is None:
        unknown.append("Warcon history and watchlist")
    return Result(value, reasons, unknown, s, seen)
