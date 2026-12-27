"""Gathers signals for one player. A failed lookup is 'unknown', never 'clean'."""
import asyncio

from scoring import Signals, score
from sources import LookupFailed

DAY = 86400


async def cached(store, key, ttl, fn, *args):
    hit, value = store.get(key)
    if hit:
        return value
    value = await asyncio.to_thread(fn, *args)
    store.put(key, value, ttl)
    return value


async def record(online, store, steam):
    """History for everyone online. Steam names are refreshed once a day per player."""
    store.record_online(online)
    due = [i for i in online if not store.get(f"profile:{i}")[0]]
    if not due:
        return
    try:
        profiles = await asyncio.to_thread(steam.profiles, due)
    except (LookupFailed, KeyError):
        return                      # try again next poll
    store.record_profiles(profiles)
    for i in profiles:
        store.put(f"profile:{i}", 1, DAY)


async def evaluate(steam_id, store, steam, warcon):
    s = Signals(hours=store.hours(steam_id), report_ages=store.report_ages(steam_id))
    try:
        rows = await cached(store, f"bans:{steam_id}", DAY, steam.bans, [steam_id])
        s.bans = rows.get(steam_id)
    except LookupFailed:
        pass
    try:
        friends = await cached(store, f"friends:{steam_id}", 7 * DAY, steam.friends, steam_id)
        if friends:
            s.friends_checked, s.friends_banned = friends
    except LookupFailed:
        pass
    try:
        s.team_kills = await cached(store, f"tk:{steam_id}", 300, warcon.team_kills, steam_id)
    except (LookupFailed, KeyError):
        pass
    return score(s)
