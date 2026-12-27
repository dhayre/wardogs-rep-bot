# Wardogs reputation bot

Watches who joins through Warcon, scores them (100 = clean) and posts a card to your staff channel when a suspicious one shows up. It only reads: it never kicks or bans.

## Setup

1. **Warcon key:** organisation page > API keys. Give it **View** only.
2. **Server IDs:** `curl -H "Authorization: Bearer $KEY" https://your-panel/api/servers`
3. **Kill feed:** in each server's Config tab in Warcon, set up the kill feed, paste the lines it shows into `ServerSettings.ini`, and restart. Season 3 servers also need the chat terms accepted on the Chat tab, or no events are sent. Without it, team kills show as "Not checked".
4. **Steam key:** https://steamcommunity.com/dev/apikey
5. **Discord:** create an application and bot in the Developer Portal, then invite it with the `bot` and `applications.commands` scopes. It needs View Channel, Send Messages and Embed Links in the alert channel. No privileged intents. Turn on Developer Mode in Discord to copy IDs.
6. **Run** (macOS or Linux, Python 3.10+):

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp env.example .env && chmod 600 .env   # then fill it in
python -m unittest
python bot.py
```

The bot logs `Wardogs reputation bot version 4` as it starts. To keep it running on a server, use a systemd service with `Restart=always`.

Use an `https` Warcon address, or one on a private network, so the API key is not sent in the clear.

## Cards

A card is posted when a player who joins has any of these:

- a VAC or game ban in the last two years
- a report your staff confirmed in the last 90 days
- at least 20% of their Steam friends banned (lists of 20 or more)
- 3 or more team kills, at 3 an hour or faster
- a place on your Warcon watchlist
- a reputation below `ALERT_BELOW`

While they stay on, they are checked again every 10 minutes, and you get a new card only if something new turns up (team killing that started after they joined, say). A rejoin within `REPEAT_MINUTES` does not repeat a card. When the bot starts, it also checks everyone already on.

**Keep the alert channel staff only.** Cards show the real in-game name of players in anonymous mode.

## Commands

| Command | Who | Does |
|---|---|---|
| `/report steam_id reason` | anyone | files a report (pending, no score effect) |
| `/reports` | staff | lists pending reports |
| `/review number confirm` | staff | confirms or rejects |
| `/rep steam_id` | staff | shows the score and why, plus staff notes, whether they are on or not |
| `/note player text` | staff | adds a note (300 characters at most) to anyone who has joined your servers, by SteamID or part of a name |
| `/history player` | staff | names and activity, searched by SteamID or part of a name |

## Names and history

In-game names come from two places: what the bot sees while it runs, and Warcon's own history, so players who have not been on since you started the bot still have a name. Names looked up in Warcon are saved in `rep.db` too (back it up). Warcon gives no dates for some older names, so they are listed without one.

Steam display names are not unique and can be changed; SteamID64 is the permanent identifier. A custom URL name is unique while a player holds it, and not everyone has one. Steam names are checked at most once a day, so changes in between are missed.

## Scoring

Weights and card thresholds are at the top of `scoring.py`. Treat them as a starting point and compare against players you already know before acting on scores.

- VAC and game bans lose weight on a log curve as they age: about 80% of full weight after six months, 67% after a year, 50% after two, 25% after five, and 10% from about seven and a half years on. Steam gives one date, the latest ban of either kind, so both kinds use it. Tune it with the `ban_` values.
- Team kills cover the last 30 days (newest 200 per server). The rate uses playtime from Warcon over the same period, on servers with a kill feed. Warcon lists a player's 25 latest sessions, so for regulars the period is shorter. Vehicle explosions are skipped. Kills by teammates running into barbed wire still count.
- Right after you set up a kill feed, team kill rates run low, since older play had no feed.
- Friends are checked up to 500, cached for a week. Steam allows about 100,000 calls a day per key; Warcon uses some too if it shares the key.

## Updating

`.env` and `rep.db` are never committed. With a git checkout, `git pull` and restart the bot.

## Note

Warcon already has its own advisory risk score (bans, friends, watchlist and more) and a team kill limit rule. Run this bot for its Discord workflow and your own weighting, and check it against Warcon's score.

Tell your members the community checks Steam ban records, and give flagged players a way to appeal.
