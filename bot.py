"""Discord front end. Run: python bot.py"""
import asyncio
import logging
import os
import re
import time
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

from core import describe, evaluate, fit, lookup, record, refresh_profiles, search, should_card
from scoring import flags
from sources import LookupFailed, Steam, Warcon
from store import Store

VERSION = "4"
NOTE_LENGTH = 300

env_file = Path(__file__).with_name(".env")
if env_file.exists():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

GUILD = discord.Object(id=int(os.environ["DISCORD_GUILD_ID"]))
CHANNEL = int(os.environ["ALERT_CHANNEL_ID"])
STAFF_ROLE = int(os.environ["STAFF_ROLE_ID"])
THRESHOLD = int(os.getenv("ALERT_BELOW", "60"))
REPEAT = int(os.getenv("REPEAT_MINUTES", "60")) * 60    # before a rejoin gets the same card again
POLL = 15           # seconds between looks at who is on
RECHECK = 600       # seconds between checks of a player who stays on
DAY = 86400

store = Store(str(Path(__file__).with_name("rep.db")))
steam = Steam(os.environ["STEAM_API_KEY"])
warcon = Warcon(os.environ["WARCON_URL"], os.environ["WARCON_API_KEY"],
                os.environ["WARCON_SERVER_IDS"].split(","))


def valid_id(steam_id):
    return re.fullmatch(r"7656119\d{10}", steam_id) is not None


def is_staff(i: discord.Interaction):
    return any(r.id == STAFF_ROLE for r in getattr(i.user, "roles", []))


def esc(text):
    return discord.utils.escape_markdown(text)


def links(steam_id, server_id=None):
    return (f"[{steam_id}](https://steamcommunity.com/profiles/{steam_id}) · "
            f"[Warcon record]({warcon.player_url(steam_id, server_id)})")


def last_server(seen):
    return seen["sessions"][0]["server"] if seen and seen["sessions"] else None


def player_embed(steam_id, online, result, why, title=None):
    """With a `title` it is an alert card; without one, the answer to /rep."""
    name, persona, others = describe(steam_id, store, online)
    live, seen = online.get(steam_id), result.seen
    lines = [f"**{esc(name)}**" if name else "Never seen on your servers"]
    if live and live[2]:
        lines.append(f"In anonymous mode, others see: {esc(live[2])}")
    lines.append(links(steam_id, live[1] if live else last_server(seen)))
    e = discord.Embed(title=title or f"Reputation {result.value}/100",
                      description="\n".join(lines),
                      colour=discord.Colour.red() if why else discord.Colour.green())

    def field(label, value, inline=False):
        if value:
            e.add_field(name=label, value=value[:1024], inline=inline)

    field("Why flagged", "\n".join(why.values()))
    field(f"Reputation {result.value}/100" if title else "Deductions",
          "\n".join(result.reasons) or "No deductions")
    if live:
        field("Server", esc(warcon.server_names.get(live[1], live[1])), True)
    elif seen and seen["last"]:
        field("Last seen", f"<t:{int(seen['last'])}:R>", True)
    field("Steam name", esc(persona or ""), True)
    field("Also known as", ", ".join(esc(n) for n in others[:5]), True)
    if seen and seen["count"]:
        field("On your servers", f"{seen['count']} session(s), {seen['hours']:.1f} h, "
                                 f"first seen <t:{int(seen['first'])}:d>", True)
    if not title:
        field("Staff notes", fit([f"<t:{int(at)}:d> <@{author}>: {esc(text)}"
                                  for author, text, at in store.notes(steam_id)]))
    field("Not checked", ", ".join(result.unknown))
    e.set_footer(text="A prompt to look closer, not proof of cheating.")
    return e


LABELS = {"ingame": "In-game names", "steam": "Steam display names",
          "custom_url": "Steam custom URL", "anonymous": "Anonymous-mode names"}


def dates(first, last):
    if first and last:
        return f" (<t:{int(first)}:d> to <t:{int(last)}:d>)"
    return f" (last <t:{int(last)}:d>)" if last else ""


def history_embed(steam_id, seen):
    names, (count, first, last, seconds) = store.history(steam_id)
    name = describe(steam_id, store)[0]
    e = discord.Embed(title="Player history",
                      description=(f"**{esc(name)}**\n" if name else "")
                      + links(steam_id, last_server(seen)))
    for kind, label in LABELS.items():
        lines = [f"{esc(n)}{dates(a, b)}" for k, n, a, b in names if k == kind]
        if lines:
            e.add_field(name=label, value="\n".join(lines[:8])[:1024], inline=False)
    if seen and seen["count"]:
        activity = (f"{seen['count']} session(s), {seen['hours']:.1f} h on your servers\n"
                    f"First seen <t:{int(seen['first'])}:f>\nLast seen <t:{int(seen['last'])}:f>")
        if seen["online"]:
            activity = f"Online now on {esc(seen['online'])}\n{activity}"
    elif count:
        activity = (f"{count} session(s), {seconds / 3600:.1f} h seen by this bot\n"
                    f"First seen <t:{int(first)}:f>\nLast seen <t:{int(last)}:f>")
    else:
        activity = "Never seen on your servers" if seen else "Warcon could not be read"
    e.add_field(name="Activity", value=activity, inline=False)
    return e


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default(),
                         allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.live = {}          # who was on at the last look
        self.todo = {}          # SteamID -> just joined? Players waiting to be checked
        self.first_look = True

    async def setup_hook(self):
        logging.info("Wardogs reputation bot version %s", VERSION)
        await self.tree.sync(guild=GUILD)
        self.watch.start()
        self.alerts.start()

    @tasks.loop(seconds=POLL)
    async def watch(self):
        """Records who is on, and queues joins and due rechecks."""
        try:
            online = await asyncio.to_thread(warcon.online)
            joined = await record(online, store, steam)
            if self.first_look:     # also check whoever was already on when the bot started
                joined, self.first_look = set(online), False
            self.live = online
            for steam_id in online:
                if steam_id in joined or not store.get(f"checked:{steam_id}")[0]:
                    self.todo[steam_id] = steam_id in joined or self.todo.get(steam_id, False)
        except LookupFailed as e:
            logging.warning("Warcon did not answer (%s); trying again shortly", e)
        except Exception:
            logging.exception("poll failed; retrying next cycle")

    @tasks.loop(seconds=1)
    async def alerts(self):
        """Checks queued players one at a time, so slow lookups never hold up the recording."""
        while self.todo:
            steam_id = next(iter(self.todo))
            joined = self.todo.pop(steam_id)
            try:
                await self.check_player(steam_id, joined)
            except Exception:
                logging.exception("could not check or post player %s", steam_id)

    async def check_player(self, steam_id, joined):
        # marked first, so a player whose check fails is retried later rather than every poll
        store.put(f"checked:{steam_id}", 1, RECHECK)
        result = await evaluate(steam_id, store, steam, warcon)
        why = flags(result.signals, result.value, THRESHOLD)
        last = store.get(f"card:{steam_id}")[1]
        if not should_card(last, why, joined, time.time(), REPEAT):
            return
        channel = self.get_channel(CHANNEL) or await self.fetch_channel(CHANNEL)
        title = "Suspicious player joined" if joined else "Suspicious player on your server"
        await channel.send(embed=player_embed(steam_id, self.live, result, why, title))
        kinds = set(why) | set(last["kinds"] if last else ())
        store.put(f"card:{steam_id}", {"at": time.time(), "kinds": sorted(kinds)}, DAY)
        logging.info("posted a card for %s (%s)", steam_id, ", ".join(why))

    @watch.before_loop
    async def before_watch(self):
        await self.wait_until_ready()

    @alerts.before_loop
    async def before_alerts(self):
        await self.wait_until_ready()


bot = Bot()


@bot.tree.command(guild=GUILD, description="Staff: check a player's reputation")
async def rep(i: discord.Interaction, steam_id: str):
    if not is_staff(i):
        return await i.response.send_message("Staff only.", ephemeral=True)
    if not valid_id(steam_id):
        return await i.response.send_message("Use a 17-digit SteamID64.", ephemeral=True)
    await i.response.defer(ephemeral=True)
    try:
        online = await asyncio.to_thread(warcon.online)
    except LookupFailed:
        online = {}
    await refresh_profiles([steam_id], store, steam)
    result = await evaluate(steam_id, store, steam, warcon)
    why = flags(result.signals, result.value, THRESHOLD)
    await i.followup.send(embed=player_embed(steam_id, online, result, why), ephemeral=True)


async def resolve(i, player):
    """The SteamID for a SteamID or part of a name. If it isn't one player, says so: None."""
    text = player.strip()
    if valid_id(text):
        return text
    found, failed = await search(text, store, warcon) if text else ([], False)
    if len(found) == 1:
        return found[0]
    if found:
        lines = [f"`{s}` {esc(describe(s, store)[0] or 'name not recorded')}" for s in found]
        message = "Several matches, run again with a SteamID:\n" + "\n".join(lines)
    elif not text:
        message = "Type a SteamID or part of a name."
    else:
        note = " Warcon couldn't be searched, only the bot's own records." if failed else ""
        message = f"No player matches that.{note}"
    await i.followup.send(message, ephemeral=True)
    return None


@bot.tree.command(guild=GUILD, description="Staff: add a note to a player who has joined")
@app_commands.describe(player="SteamID or part of a name", text="Shown to staff on /rep")
async def note(i: discord.Interaction, player: str,
               text: app_commands.Range[str, 1, NOTE_LENGTH]):
    if not is_staff(i):
        return await i.response.send_message("Staff only.", ephemeral=True)
    await i.response.defer(ephemeral=True)
    steam_id = await resolve(i, player)
    if not steam_id:
        return
    name = describe(steam_id, store)[0]
    if not name:            # not in the bot's own records, so ask Warcon
        seen = await lookup(steam_id, store, warcon)
        name = describe(steam_id, store)[0]
        if not name:
            return await i.followup.send(
                "Not saved: Warcon could not be read to check if that player has joined."
                if seen is None else "Not saved: that player has never joined your servers.",
                ephemeral=True)
    store.add_note(steam_id, str(i.user.id), text)
    await i.followup.send(f"Note saved on {esc(name)} `{steam_id}`.", ephemeral=True)


@bot.tree.command(guild=GUILD, description="Staff: player history by SteamID or name")
async def history(i: discord.Interaction, player: str):
    if not is_staff(i):
        return await i.response.send_message("Staff only.", ephemeral=True)
    await i.response.defer(ephemeral=True)
    steam_id = await resolve(i, player)
    if not steam_id:
        return
    seen = await lookup(steam_id, store, warcon)
    await refresh_profiles([steam_id], store, steam)
    await i.followup.send(embed=history_embed(steam_id, seen), ephemeral=True)


@bot.tree.command(guild=GUILD, description="Report a player to staff")
@app_commands.checks.cooldown(3, 600)
async def report(i: discord.Interaction, steam_id: str, reason: str):
    if not valid_id(steam_id):
        return await i.response.send_message("Use a 17-digit SteamID64.", ephemeral=True)
    number = store.add_report(steam_id, str(i.user.id), reason)
    message = (f"Report #{number} sent. Staff will review it." if number
               else "You already have a report pending on that player.")
    await i.response.send_message(message, ephemeral=True)


@bot.tree.command(guild=GUILD, description="Staff: list pending reports")
async def reports(i: discord.Interaction):
    if not is_staff(i):
        return await i.response.send_message("Staff only.", ephemeral=True)
    await i.response.defer(ephemeral=True)
    lines = []
    for number, target, by, why in store.pending():
        if not describe(target, store)[0]:
            await lookup(target, store, warcon)
        name = describe(target, store)[0]
        who = f"{esc(name)} `{target}`" if name else f"`{target}`"
        lines.append(f"**#{number}** {who} from <@{by}>: {esc(why[:100])}")
    await i.followup.send("\n".join(lines)[:2000] or "Nothing pending.", ephemeral=True)


@bot.tree.command(guild=GUILD, description="Staff: confirm or reject a report")
async def review(i: discord.Interaction, number: int, confirm: bool):
    if not is_staff(i):
        return await i.response.send_message("Staff only.", ephemeral=True)
    done = store.review(number, confirm, str(i.user.id))
    await i.response.send_message("Saved." if done else "No pending report with that number.",
                                  ephemeral=True)


@bot.tree.error
async def on_error(i: discord.Interaction, error):
    if isinstance(error, app_commands.CommandOnCooldown):
        text = f"Try again in {error.retry_after:.0f} seconds."
    else:
        logging.error("command failed", exc_info=error)
        text = "Something went wrong."
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text, ephemeral=True)


bot.run(os.environ["DISCORD_TOKEN"], root_logger=True)
