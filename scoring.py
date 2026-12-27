"""Reputation score: 100 is clean, lower is riskier. Edit WEIGHTS to tune."""
from dataclasses import dataclass

WEIGHTS = {
    "vac": 30, "game": 20, "old_ban_days": 730,
    "friends_max": 15, "friends_min": 20,   # ignore lists smaller than this
    "tk_per_hour": 5, "tk_max": 20,
    "report": 10, "report_max": 40, "report_fade_days": 90,
}


@dataclass
class Signals:
    bans: dict | None = None        # Steam GetPlayerBans row; None = lookup failed
    friends_checked: int | None = None  # None = private or unavailable
    friends_banned: int = 0
    team_kills: int | None = None   # None = kill feed unavailable
    hours: float = 0.0              # playtime seen by the bot in the window
    report_ages: tuple = ()         # days since each confirmed report (one per reporter)


def score(s: Signals, w: dict = WEIGHTS):
    """Returns (score, reasons, unknowns)."""
    total, reasons, unknown = 100.0, [], []

    def take(points, text):
        nonlocal total
        if points > 0:
            total -= points
            reasons.append(f"-{points:.0f} {text}")

    if s.bans is None:
        unknown.append("Steam bans")
    else:
        days = s.bans.get("DaysSinceLastBan", 0)
        factor = 0.5 if days > w["old_ban_days"] else 1
        for field, key, label in (("NumberOfVACBans", "vac", "VAC"),
                                  ("NumberOfGameBans", "game", "game")):
            n = s.bans.get(field, 0)
            if n:
                take(w[key] * factor, f"{n} {label} ban(s), latest ban {days} days ago")

    if s.friends_checked is None:
        unknown.append("friends list (private or unavailable)")
    elif s.friends_checked >= w["friends_min"]:
        share = s.friends_banned / s.friends_checked
        take(min(w["friends_max"], share * 100),
             f"{s.friends_banned} of {s.friends_checked} friends have bans")

    if s.team_kills is None:
        unknown.append("team kills")
    elif s.team_kills:
        rate = s.team_kills / max(s.hours, 1.0)   # floor stops one early TK spiking
        take(min(w["tk_max"], rate * w["tk_per_hour"]),
             f"{s.team_kills} team kill(s) in {s.hours:.1f} h observed")

    fade = w["report_fade_days"]
    points = sum(w["report"] * max(0, 1 - age / fade) for age in s.report_ages)
    take(min(w["report_max"], points), f"{len(s.report_ages)} confirmed report(s)")

    return max(0, round(total)), reasons, unknown
