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

from core import evaluate, record
from sources import LookupFailed, Steam, Warcon
from store import Store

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
POLL = 30

store = Store(str(Path(__file__).with_name("rep.db")))
steam = Steam(os.environ["STEAM_API_KEY"])
warcon = Warcon(os.environ["WARCON_URL"], os.environ["WARCON_API_KEY"],
                os.environ["WARCON_SERVER_IDS"].split(","))


def valid_id(steam_id):
    return re.fullmatch(r"7656119\d{10}", steam_id) is not None


def is_staff(i: discord.Interaction):
    return any(r.id == STAFF_ROLE for r in getattr(i.user, "roles", []))


def embed(steam_id, name, result):
    value, reasons, unknown = result
    e = discord.Embed(
        title=f"Reputation {value}/100",
        description=f"{discord.utils.escape_markdown(name)}\n"
                    f"[{steam_id}](https://steamcommunity.com/profiles/{steam_id})",
        colour=discord.Colour.red() if value < THRESHOLD else discord.Colour.green())
    e.add_field(name="Deductions", value="\n".join(reasons) or "None", inline=False)
    if unknown:
        e.add_field(name="Not checked", value=", ".join(unknown), inline=False)
    e.set_footer(text="A prompt to look closer, not proof of cheating.")
    return e


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default(),
                         allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.last_poll = None

    async def setup_hook(self):
        await self.tree.sync(guild=GUILD)
        self.watch.start()

    @tasks.loop(seconds=POLL)
    async def watch(self):
        try:
            online = await asyncio.to_thread(warcon.online)
            now = time.monotonic()
            if self.last_poll:
                store.add_playtime(online, min(now - self.last_poll, 2 * POLL))
            self.last_poll = now
            await record(online, store, steam)
            channel = self.get_channel(CHANNEL) or await self.fetch_channel(CHANNEL)
            for steam_id, (name, *_) in online.items():
                if store.get(f"alerted:{steam_id}")[0] or store.get(f"checked:{steam_id}")[0]:
                    continue
                result = await evaluate(steam_id, store, steam, warcon)
                store.put(f"checked:{steam_id}", 1, 600)
                if result[0] < THRESHOLD:
                    await channel.send(embed=embed(steam_id, name, result))
                    store.put(f"alerted:{steam_id}", 1, 86400)
        except Exception:
            logging.exception("poll failed; retrying next cycle")

    @watch.before_loop
    async def before_watch(self):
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
    name = online.get(steam_id, ("(not online)",))[0]
    result = await evaluate(steam_id, store, steam, warcon)
    await i.followup.send(embed=embed(steam_id, name, result), ephemeral=True)


LABELS = {"ingame": "In-game names", "steam": "Steam display names",
          "custom_url": "Steam custom URL", "anonymous": "Anonymous-mode names"}


def history_embed(steam_id):
    names, (count, first, last, seconds) = store.history(steam_id)
    e = discord.Embed(
        title="Player history",
        description=f"[{steam_id}](https://steamcommunity.com/profiles/{steam_id})")
    for kind, label in LABELS.items():
        lines = [f"{discord.utils.escape_markdown(n)} (<t:{int(a)}:d> to <t:{int(b)}:d>)"
                 for k, n, a, b in names if k == kind]
        if lines:
            e.add_field(name=label, value="\n".join(lines[:8])[:1024], inline=False)
    if count:
        e.add_field(name="Activity", inline=False,
                    value=f"{count} session(s), {seconds / 3600:.1f} h\n"
                          f"First seen <t:{int(first)}:f>\nLast seen <t:{int(last)}:f>")
    return e


@bot.tree.command(guild=GUILD, description="Staff: player history by SteamID or name")
async def history(i: discord.Interaction, player: str):
    if not is_staff(i):
        return await i.response.send_message("Staff only.", ephemeral=True)
    found = store.find(player.strip())
    if not found:
        return await i.response.send_message("No history for that player yet.", ephemeral=True)
    if len(found) > 1:
        lines = [f"`{s}` {discord.utils.escape_markdown(store.history(s)[0][0][1])}" for s in found]
        return await i.response.send_message(
            "Several matches, run again with a SteamID:\n" + "\n".join(lines), ephemeral=True)
    await i.response.send_message(embed=history_embed(found[0]), ephemeral=True)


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
    lines = [f"**#{n}** `{t}` from <@{by}>: {discord.utils.escape_markdown(why[:120])}"
             for n, t, by, why in store.pending()]
    await i.response.send_message("\n".join(lines)[:2000] or "Nothing pending.", ephemeral=True)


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
