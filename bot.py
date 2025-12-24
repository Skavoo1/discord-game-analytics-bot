"""
Discord Game Analytics & Prediction Bot

- Tracks best-of-3 matches between two players
- Stores stats in a JSON file (players + matches)
- Elo ranking + rank tiers
- Stats + leaderboard + prediction commands

Security:
- DO NOT hardcode tokens
- Use DISCORD_TOKEN env var (optionally via .env)
"""

from __future__ import annotations

import os
import json
import random
import logging
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple, Any, List

import aiofiles
import discord
from discord.ext import commands
from discord import app_commands

# Optional .env loading (recommended for local dev)
try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except Exception:
    pass


# ------------------------------
# Logging
# ------------------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("discord-bot")


# ------------------------------
# Config
# ------------------------------
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

DB_PATH = DATA_DIR / "db.json"  # keep real db local; commit sample_db.json instead
TARGET_GUILD_ID: Optional[int] = None  # set to guild id for faster command sync during dev; else None for global


# ------------------------------
# Elo & Ranks
# ------------------------------
STARTING_ELO = 100

RANKS = {
    "Iron": (0, 199),
    "Bronze": (200, 399),
    "Silver": (400, 599),
    "Gold": (600, 799),
    "Platinum": (800, 999),
    "Diamond": (1000, 1199),
    "Master": (1200, 1399),
    "Grandmaster": (1400, float("inf")),
}


def get_rank(elo: int) -> str:
    for rank, (min_elo, max_elo) in RANKS.items():
        if min_elo <= elo <= max_elo:
            return rank
    return "Iron"


def calculate_elo_change(winner_elo: int, loser_elo: int, winner_rounds: int, loser_rounds: int) -> Tuple[int, int]:
    """Elo change based on expected outcome and round difference."""
    expected_winner = 1 / (1 + 10 ** ((loser_elo - winner_elo) / 400))

    round_diff = winner_rounds - loser_rounds
    k = 32
    if round_diff > 10:
        k = 48
    elif round_diff > 5:
        k = 40

    winner_change = round(k * (1 - expected_winner))
    loser_change = -winner_change
    return winner_change, loser_change


# ------------------------------
# Match state
# ------------------------------
@dataclass
class MatchState:
    match_id: int
    guild_id: int
    p1_id: int
    p2_id: int
    coin_winner_id: int
    initial_site: Optional[str] = None
    current_map: int = 1
    p1_score: int = 0
    p2_score: int = 0
    p1_total_rounds: int = 0
    p2_total_rounds: int = 0
    channel_id: Optional[int] = None


def sites_for_map(state: MatchState, map_number: int) -> Tuple[Tuple[int, str], Tuple[int, str]]:
    """Return ((player_id, site), (player_id, site)) for the next map."""
    if state.initial_site not in ("A", "B", "C"):
        raise ValueError("initial_site must be set to A/B/C before calling sites_for_map.")

    p_coin = state.coin_winner_id
    p_other = state.p1_id if p_coin == state.p2_id else state.p2_id

    sites = ["A", "B", "C"]
    coin_site = state.initial_site
    sites.remove(coin_site)

    other_site = sites[0]  # deterministic; you can randomize if you want

    if map_number % 2 == 1:
        return (p_coin, coin_site), (p_other, other_site)
    return (p_other, other_site), (p_coin, coin_site)


# ------------------------------
# JSON DB (in-memory)
# ------------------------------
db: Dict[str, Any] = {"players": {}, "matches": {}}


async def load_db() -> None:
    global db
    if not DB_PATH.exists():
        logger.info("DB not found; creating new DB.")
        await save_db()
        return

    try:
        async with aiofiles.open(DB_PATH, mode="r") as f:
            content = await f.read()
            db = json.loads(content) if content.strip() else {"players": {}, "matches": {}}
    except json.JSONDecodeError:
        logger.warning("DB JSON invalid; resetting DB structure.")
        db = {"players": {}, "matches": {}}

    db.setdefault("players", {})
    db.setdefault("matches", {})
    logger.info(f"Loaded DB: {len(db['players'])} players, {len(db['matches'])} matches")


async def save_db() -> None:
    try:
        async with aiofiles.open(DB_PATH, mode="w") as f:
            await f.write(json.dumps(db, indent=4))
        logger.info("DB saved.")
    except Exception as e:
        logger.error(f"Failed saving DB: {e}")


async def get_or_create_player(user_id: int) -> Dict[str, Any]:
    user_id_str = str(user_id)
    default_player = {
        "wins": 0,
        "losses": 0,
        "elo": STARTING_ELO,
        "rank": get_rank(STARTING_ELO),
        "rounds_won": 0,
        "rounds_lost": 0,
        "win_history": {},  # opponent_id -> count
    }

    players = db["players"]
    if user_id_str not in players:
        players[user_id_str] = default_player
        await save_db()
        logger.info(f"Created player entry: {user_id_str}")
        return players[user_id_str]

    # Repair missing keys
    updated = False
    for k, v in default_player.items():
        if k not in players[user_id_str]:
            players[user_id_str][k] = v
            updated = True
    if updated:
        await save_db()
        logger.info(f"Repaired missing keys for player: {user_id_str}")

    return players[user_id_str]


async def update_player_stats(winner_id: int, loser_id: int, winner_total_rounds: int, loser_total_rounds: int) -> None:
    winner_data = await get_or_create_player(winner_id)
    loser_data = await get_or_create_player(loser_id)

    winner_change, loser_change = calculate_elo_change(
        winner_data["elo"], loser_data["elo"], winner_total_rounds, loser_total_rounds
    )

    # Winner updates
    winner_data["wins"] += 1
    winner_data["elo"] += winner_change
    winner_data["rank"] = get_rank(winner_data["elo"])
    winner_data["rounds_won"] += winner_total_rounds
    winner_data["rounds_lost"] += loser_total_rounds
    loser_id_str = str(loser_id)
    winner_data["win_history"][loser_id_str] = winner_data["win_history"].get(loser_id_str, 0) + 1

    # Loser updates
    loser_data["losses"] += 1
    loser_data["elo"] += loser_change
    loser_data["rank"] = get_rank(loser_data["elo"])
    loser_data["rounds_won"] += loser_total_rounds
    loser_data["rounds_lost"] += winner_total_rounds

    await save_db()
    logger.info(f"Updated stats: winner={winner_id} (+{winner_change}), loser={loser_id} ({loser_change})")


# ------------------------------
# Bot setup
# ------------------------------
intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

# channel_id -> MatchState
active_matches: Dict[int, MatchState] = {}


@bot.event
async def on_ready() -> None:
    await load_db()
    try:
        if TARGET_GUILD_ID:
            synced = await bot.tree.sync(guild=discord.Object(id=TARGET_GUILD_ID))
        else:
            synced = await bot.tree.sync()
        logger.info(f"Synced {len(synced)} command(s)")
    except Exception as e:
        logger.error(f"Command sync error: {e}")

    logger.info(f"Logged in as {bot.user} (id={bot.user.id})")


# ------------------------------
# /start_match
# ------------------------------
@bot.tree.command(name="start_match", description="Start a best-of-3 match between two players.")
@app_commands.describe(p1="First player", p2="Second player")
async def start_match(interaction: discord.Interaction, p1: discord.Member, p2: discord.Member) -> None:
    await interaction.response.defer(ephemeral=False)

    if interaction.guild is None:
        await interaction.followup.send("Use this in a server channel.", ephemeral=True)
        return
    if p1.id == p2.id:
        await interaction.followup.send("Pick two different players.", ephemeral=True)
        return

    await get_or_create_player(p1.id)
    await get_or_create_player(p2.id)

    coin_winner = random.choice([p1, p2])
    created_at = datetime.now(timezone.utc).isoformat()

    current_ids: List[int] = [int(k) for k in db["matches"].keys()] if db["matches"] else []
    new_match_id = max(current_ids) + 1 if current_ids else 1

    channel_id = interaction.channel.id  # type: ignore

    db["matches"][str(new_match_id)] = {
        "guild_id": interaction.guild.id,
        "channel_id": channel_id,
        "p1_id": p1.id,
        "p2_id": p2.id,
        "coin_winner_id": coin_winner.id,
        "created_at": created_at,
    }
    await save_db()

    match = MatchState(
        match_id=new_match_id,
        guild_id=interaction.guild.id,
        p1_id=p1.id,
        p2_id=p2.id,
        coin_winner_id=coin_winner.id,
        channel_id=channel_id,
    )
    active_matches[channel_id] = match

    await interaction.followup.send(
        f"Match started between {p1.mention} and {p2.mention}!\n"
        f"Coin flip winner: {coin_winner.mention}\n"
        f"Coin flip winner, use `/choose_site` to pick your starting site (A, B, or C)."
    )


# ------------------------------
# /choose_site
# ------------------------------
@bot.tree.command(name="choose_site", description="Coin flip winner chooses site A, B, or C.")
@app_commands.describe(site="Choose A, B, or C")
@app_commands.choices(
    site=[
        app_commands.Choice(name="A", value="A"),
        app_commands.Choice(name="B", value="B"),
        app_commands.Choice(name="C", value="C"),
    ]
)
async def choose_site(interaction: discord.Interaction, site: app_commands.Choice[str]) -> None:
    await interaction.response.defer(ephemeral=False)
    channel_id = interaction.channel.id  # type: ignore
    match = active_matches.get(channel_id)

    if not match:
        await interaction.followup.send("No active match in this channel.", ephemeral=True)
        return
    if interaction.user.id != match.coin_winner_id:
        await interaction.followup.send("Only the coin flip winner can choose the site.", ephemeral=True)
        return

    match.initial_site = site.value
    await interaction.followup.send(f"{interaction.user.mention} chose to start with **Site {site.value}**.")


# ------------------------------
# /report_map
# ------------------------------
@bot.tree.command(name="report_map", description="Report the winner of the current map and the round score (e.g. 13/10).")
@app_commands.describe(winner="Player who won this map", rounds="Round score, e.g., '13/10'")
async def report_map(interaction: discord.Interaction, winner: discord.Member, rounds: str) -> None:
    await interaction.response.defer(ephemeral=False)
    channel_id = interaction.channel.id  # type: ignore
    match = active_matches.get(channel_id)

    if not match:
        await interaction.followup.send("No active match in this channel.", ephemeral=True)
        return
    if match.initial_site is None:
        await interaction.followup.send("A site must be chosen with `/choose_site` before reporting a map.", ephemeral=True)
        return
    if winner.id not in (match.p1_id, match.p2_id):
        await interaction.followup.send("Winner must be one of the match players.", ephemeral=True)
        return

    try:
        winner_rounds_str, loser_rounds_str = rounds.split("/")
        winner_rounds = int(winner_rounds_str)
        loser_rounds = int(loser_rounds_str)
    except ValueError:
        await interaction.followup.send("Invalid rounds format. Use `winner_rounds/loser_rounds` (e.g., `13/10`).", ephemeral=True)
        return

    if winner.id == match.p1_id:
        match.p1_score += 1
        match.p1_total_rounds += winner_rounds
        match.p2_total_rounds += loser_rounds
    else:
        match.p2_score += 1
        match.p2_total_rounds += winner_rounds
        match.p1_total_rounds += loser_rounds

    match.current_map += 1

    # End conditions (best of 3)
    if match.p1_score == 2:
        await update_player_stats(match.p1_id, match.p2_id, match.p1_total_rounds, match.p2_total_rounds)
        await interaction.followup.send(f"<@{match.p1_id}> wins the match! 🎉")
        del active_matches[channel_id]
        return

    if match.p2_score == 2:
        await update_player_stats(match.p2_id, match.p1_id, match.p2_total_rounds, match.p1_total_rounds)
        await interaction.followup.send(f"<@{match.p2_id}> wins the match! 🎉")
        del active_matches[channel_id]
        return

    (player1, site1), (player2, site2) = sites_for_map(match, match.current_map)
    await interaction.followup.send(
        f"Map reported: {winner.display_name} won this map.\n\n"
        f"**Score:** <@{match.p1_id}> {match.p1_score} - {match.p2_score} <@{match.p2_id}>\n"
        f"**Next map ({match.current_map}):**\n"
        f"📍 <@{player1}>: Site **{site1}**\n"
        f"📍 <@{player2}>: Site **{site2}**"
    )


# ------------------------------
# /stats
# ------------------------------
@bot.tree.command(name="stats", description="View a player's stats and rank.")
@app_commands.describe(player="Player to view stats for")
async def stats(interaction: discord.Interaction, player: discord.Member) -> None:
    await interaction.response.defer(ephemeral=False)

    await get_or_create_player(player.id)
    player_data = db["players"].get(str(player.id), {})

    wins = player_data.get("wins", 0)
    losses = player_data.get("losses", 0)
    elo = player_data.get("elo", STARTING_ELO)
    rank = player_data.get("rank", get_rank(STARTING_ELO))
    rounds_won = player_data.get("rounds_won", 0)
    rounds_lost = player_data.get("rounds_lost", 0)
    win_history = player_data.get("win_history", {})

    total_games = wins + losses
    win_pct = (wins / total_games * 100) if total_games > 0 else 0.0

    win_history_str = "No recorded wins yet."
    if win_history:
        sorted_history = sorted(win_history.items(), key=lambda item: item[1], reverse=True)
        lines: List[str] = []
        for user_id, count in sorted_history[:5]:
            try:
                user = await bot.fetch_user(int(user_id))
                lines.append(f"- vs {user.display_name}: **{count}** wins")
            except discord.NotFound:
                lines.append(f"- vs Unknown User (`{user_id}`): **{count}** wins")
        win_history_str = "\n".join(lines)

    embed = discord.Embed(title=f"Stats for {player.display_name}", color=player.color)
    embed.add_field(name="Rank", value=f"**{rank}** ({elo} Elo)", inline=False)
    embed.add_field(name="Win/Loss Record", value=f"`{wins}` Wins / `{losses}` Losses", inline=True)
    embed.add_field(name="Win Percentage", value=f"`{win_pct:.2f}%`", inline=True)
    embed.add_field(name="Total Rounds", value=f"`{rounds_won}` Won / `{rounds_lost}` Lost", inline=False)
    embed.add_field(name="Most Frequent Wins", value=win_history_str, inline=False)

    await interaction.followup.send(embed=embed)


# ------------------------------
# /leaderboard
# ------------------------------
@bot.tree.command(name="leaderboard", description="Displays the top players by Elo.")
async def leaderboard(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=False)

    players = db.get("players", {})
    if not players:
        await interaction.followup.send("There are no players with stats yet.")
        return

    sorted_players = sorted(players.items(), key=lambda item: item[1].get("elo", STARTING_ELO), reverse=True)

    embed = discord.Embed(title="🏆 Leaderboard", color=discord.Color.gold())
    description = ""

    for i, (player_id, player_data) in enumerate(sorted_players[:10]):
        try:
            user = await bot.fetch_user(int(player_id))
            username = user.display_name
        except discord.NotFound:
            username = f"Unknown User ({player_id})"

        elo = player_data.get("elo", STARTING_ELO)
        rank = player_data.get("rank", get_rank(STARTING_ELO))
        wins = player_data.get("wins", 0)
        losses = player_data.get("losses", 0)

        description += (
            f"**{i+1}. {username}**\n"
            f"> Rank: **{rank}** ({elo} Elo)\n"
            f"> W/L: `{wins}/{losses}`\n\n"
        )

    embed.description = description
    await interaction.followup.send(embed=embed)


# ------------------------------
# /prediction
# ------------------------------
@bot.tree.command(name="prediction", description="Predicts match outcome based on Elo.")
@app_commands.describe(p1="First player", p2="Second player")
async def prediction(interaction: discord.Interaction, p1: discord.Member, p2: discord.Member) -> None:
    await interaction.response.defer(ephemeral=False)

    await get_or_create_player(p1.id)
    await get_or_create_player(p2.id)

    p1_data = db["players"][str(p1.id)]
    p2_data = db["players"][str(p2.id)]

    p1_elo = p1_data.get("elo", STARTING_ELO)
    p2_elo = p2_data.get("elo", STARTING_ELO)

    expected_p1 = 1 / (1 + 10 ** ((p2_elo - p1_elo) / 400))
    p1_win_pct = round(expected_p1 * 100)
    p2_win_pct = 100 - p1_win_pct

    embed = discord.Embed(title="Match Prediction", color=discord.Color.blue())
    embed.add_field(name=p1.display_name, value=f"Elo: `{p1_elo}`\nWin Chance: **{p1_win_pct}%**", inline=True)
    embed.add_field(name=p2.display_name, value=f"Elo: `{p2_elo}`\nWin Chance: **{p2_win_pct}%**", inline=True)

    if p1_win_pct > p2_win_pct:
        footer = f"{p1.display_name} is favored to win."
    elif p2_win_pct > p1_win_pct:
        footer = f"{p2.display_name} is favored to win."
    else:
        footer = "The match is predicted to be extremely close!"

    embed.set_footer(text=footer)
    await interaction.followup.send(embed=embed)


# ------------------------------
# /cancel_match
# ------------------------------
@bot.tree.command(name="cancel_match", description="Cancel the active match in this channel.")
@app_commands.checks.has_permissions(manage_channels=True)
async def cancel_match(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True)
    channel_id = interaction.channel.id  # type: ignore

    if channel_id in active_matches:
        del active_matches[channel_id]
        await interaction.followup.send("The active match in this channel has been cancelled.", ephemeral=True)
        await interaction.channel.send("The match in this channel was cancelled by a moderator.")  # type: ignore
    else:
        await interaction.followup.send("There is no active match in this channel to cancel.", ephemeral=True)


# ------------------------------
# !sync (optional manual sync)
# ------------------------------
@bot.command()
async def sync(ctx: commands.Context) -> None:
    """Manually sync slash commands."""
    try:
        if TARGET_GUILD_ID:
            guild = discord.Object(id=TARGET_GUILD_ID)
            synced = await bot.tree.sync(guild=guild)
            await ctx.send(f"Synced {len(synced)} command(s) for guild {TARGET_GUILD_ID}")
        else:
            synced = await bot.tree.sync()
            await ctx.send(f"Synced {len(synced)} command(s) globally")
    except Exception as e:
        await ctx.send(f"Error syncing commands: {e}")


# ------------------------------
# Run
# ------------------------------
def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise ValueError("DISCORD_TOKEN environment variable not set. Create a .env (see .env.example) or export it.")
    bot.run(token)


if __name__ == "__main__":
    main()
