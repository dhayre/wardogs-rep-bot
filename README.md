# Wardogs reputation bot

Watches who is online through Warcon, scores them (100 = clean) and alerts staff below a threshold. It only reads: it never kicks or bans.

## Setup

1. **Warcon key:** organisation page > API keys. Give it **View** only.
2. **Server IDs:** `curl -H "Authorization: Bearer $KEY" https://your-panel/api/servers`
3. **Kill feed:** in each server's Config tab in Warcon, set up the kill feed, paste the lines it shows into `ServerSettings.ini`, and restart. Season 3 servers also need the chat terms accepted on the Chat tab, or no events are sent.
4. **Steam key:** https://steamcommunity.com/dev/apikey
5. **Discord:** create an application and bot in the Developer Portal, then invite it with the `bot` and `applications.commands` scopes. It needs View Channel, Send Messages and Embed Links in the alert channel. No privileged intents. Turn on Developer Mode in Discord to copy IDs.
6. **Run** (Linux VPS, Python 3.10+):

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp env.example .env && chmod 600 .env   # then fill it in
python -m unittest
python bot.py
```

To keep it running, use a systemd service with `Restart=always`.

Use an `https` Warcon address, or one on a private network, so the API key is not sent in the clear.

## Commands

| Command | Who | Does |
|---|---|---|
| `/report steam_id reason` | anyone | files a report (pending, no score effect) |
| `/reports` | staff | lists pending reports |
| `/review number confirm` | staff | confirms or rejects |
| `/rep steam_id` | staff | shows the score and why |
| `/history player` | staff | names and sessions, searched by SteamID or part of a name |

## History

Recorded from the moment this version runs, and kept in `rep.db` (back it up). Steam display names are not unique and can be changed; SteamID64 is the permanent identifier. A custom URL name is unique while a player holds it, and not everyone has one. Steam names are checked once a day, so changes in between are missed.

## Scoring

Weights are at the top of `scoring.py`. Treat them as a starting point and compare against players you already know before acting on scores.

- Team kills cover 30 days (newest 200 per server). Vehicle explosions are skipped. Kills by teammates running into barbed wire still count.
- Playtime is only what the bot has seen, with a one hour minimum, so rates run high in the first days.
- Friends are checked up to 500, cached for a week. Steam allows about 100,000 calls a day per key; Warcon uses some too if it shares the key.

## Note

Warcon already has its own advisory risk score (bans, friends, watchlist and more) and a team kill limit rule. Run this bot for its Discord workflow and your own weighting, and check it against Warcon's score.

Tell your members the community checks Steam ban records, and give flagged players a way to appeal.
