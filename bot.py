import asyncio
import json
import os
import socket
import struct
import time
from aiohttp import web
import discord
from discord import app_commands
from discord.ext import commands, tasks

# ================= CONFIG =================
BOT_TOKEN = os.getenv("DISCORD_TOKEN", "")
SERVER_IP = os.getenv("SAMP_IP", "188.165.192.24")
SERVER_PORT = int(os.getenv("SAMP_PORT", "3505"))
RCON_PASSWORD = os.getenv("SAMP_RCON", "")
CONFIG_FILE = "status_config.json"
# ==========================================

online_since = None
latest_players_status = "EGRP | Online"
presence_idx = 0


def query_samp(ip: str, port: int, timeout: float = 3.0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        ip_bytes = bytes(int(x) for x in ip.split("."))
        packet = b"SAMP" + ip_bytes + struct.pack("<H", port) + b"i"
        sock.sendto(packet, (ip, port))
        data, _ = sock.recvfrom(4096)
        if len(data) < 11 or data[:4] != b"SAMP" or data[10:11] != b"i":
            return None
        pos = 11
        passworded = data[pos]
        pos += 1
        players, max_players = struct.unpack_from("<HH", data, pos)
        pos += 4

        def read_str():
            nonlocal pos
            (length,) = struct.unpack_from("<I", data, pos)
            pos += 4
            s = data[pos : pos + length].decode("latin1", errors="replace")
            pos += length
            return s

        hostname = read_str()
        gamemode = read_str()
        language = read_str()
        return {
            "online": True,
            "passworded": bool(passworded),
            "players": players,
            "max_players": max_players,
            "hostname": hostname,
            "gamemode": gamemode,
            "language": language,
        }
    except Exception:
        return None
    finally:
        sock.close()


def query_players(ip: str, port: int, timeout: float = 3.0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        ip_bytes = bytes(int(x) for x in ip.split("."))
        packet = b"SAMP" + ip_bytes + struct.pack("<H", port) + b"d"
        sock.sendto(packet, (ip, port))
        data, _ = sock.recvfrom(8192)
        if len(data) < 13 or data[:4] != b"SAMP" or data[10:11] != b"d":
            return []
        (count,) = struct.unpack_from("<H", data, 11)
        pos = 13
        result = []
        for _ in range(count):
            if pos >= len(data):
                break
            pid = data[pos]
            nlen = data[pos + 1]
            pos += 2
            name = data[pos : pos + nlen].decode("latin1", errors="replace")
            pos += nlen
            score, ping = struct.unpack_from("<iI", data, pos)
            pos += 8
            result.append({"id": pid, "name": name, "score": score, "ping": ping})
        return result
    except Exception:
        return []
    finally:
        sock.close()


def send_rcon(ip: str, port: int, password: str, cmd: str, timeout: float = 1.5):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        ip_bytes = bytes(int(x) for x in ip.split("."))
        pw_b = password.encode("latin1")
        cmd_b = cmd.encode("latin1")
        packet = (
            b"SAMP"
            + ip_bytes
            + struct.pack("<H", port)
            + b"x"
            + struct.pack("<H", len(pw_b))
            + pw_b
            + struct.pack("<H", len(cmd_b))
            + cmd_b
        )
        sock.sendto(packet, (ip, port))
        lines = []
        while True:
            try:
                data, _ = sock.recvfrom(4096)
                if len(data) >= 13 and data[:4] == b"SAMP" and data[10:11] == b"x":
                    (slen,) = struct.unpack_from("<H", data, 11)
                    if slen > 0:
                        lines.append(data[13 : 13 + slen].decode("latin1", errors="replace"))
            except socket.timeout:
                break
        return lines
    except Exception as e:
        return [f"Error: {e}"]
    finally:
        sock.close()


def format_uptime(start_ts: float | None) -> str:
    if not start_ts:
        return "0 mins"
    secs = max(0, int(time.time() - start_ts))
    hrs, rem = divmod(secs, 3600)
    mins = rem // 60
    if hrs > 0:
        return f"{hrs} hrs, {mins} mins"
    return f"{mins} mins"


def build_embed(info: dict | None) -> discord.Embed:
    global online_since
    if info and info.get("online"):
        if online_since is None:
            online_since = time.time()
        color = 0x00E676
        status_text = "```🟢 Online```"
        players_text = f"```{info['players']}/{info['max_players']}```"
        uptime_text = f"```{format_uptime(online_since)}```"
    else:
        online_since = None
        color = 0xFF3B30
        status_text = "```🔴 Offline```"
        players_text = "```0/0```"
        uptime_text = "```Offline```"

    embed = discord.Embed(
        title="E M E R A L D   G R A N D   R O L E P L A Y",
        description="The ultimate roleplay experience where your story comes to life",
        color=color,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="STATUS", value=status_text, inline=False)
    embed.add_field(name="PLAYERS", value=players_text, inline=False)
    embed.add_field(name="CONNECT IP", value=f"```{SERVER_IP}:{SERVER_PORT}```", inline=False)
    embed.add_field(name="UPTIME", value=uptime_text, inline=False)
    embed.add_field(name="NEXT RESTART", value="```Not Scheduled```", inline=False)
    embed.set_footer(text="Emerald Grand RP • Updated every 30 sec")
    return embed


class StatusView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Copy IP",
        emoji="📋",
        style=discord.ButtonStyle.secondary,
        custom_id="egrp_copy_ip",
    )
    async def copy_ip(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(
            f"`{SERVER_IP}:{SERVER_PORT}`", ephemeral=True
        )

    @discord.ui.button(
        label="Refresh",
        emoji="🔄",
        style=discord.ButtonStyle.primary,
        custom_id="egrp_refresh",
    )
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        info = await asyncio.to_thread(query_samp, SERVER_IP, SERVER_PORT)
        embed = build_embed(info)
        await interaction.message.edit(embed=embed, view=self)
        await interaction.followup.send("Server status refreshed!", ephemeral=True)


def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    return {}


def save_config(cfg):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f)


def is_server_owner(i: discord.Interaction) -> bool:
    return i.guild is not None and i.user.id == i.guild.owner_id


class EGRPBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        self.add_view(StatusView())
        await self.tree.sync()
        self.update_status_loop.start()
        self.rotate_presence_loop.start()

    @tasks.loop(seconds=10)
    async def rotate_presence_loop(self):
        global presence_idx
        statuses = [
            latest_players_status,
            "Emerald Grand Roleplay",
            "👑 Owner • JOS_PERERO",
            "Official EGRP Bot",
        ]
        text = statuses[presence_idx % len(statuses)]
        presence_idx += 1
        await self.change_presence(activity=discord.Game(name=text))

    @rotate_presence_loop.before_loop
    async def before_rotate_loop(self):
        await self.wait_until_ready()

    @tasks.loop(seconds=30)
    async def update_status_loop(self):
        global latest_players_status
        info = await asyncio.to_thread(query_samp, SERVER_IP, SERVER_PORT)
        if info and info.get("online"):
            latest_players_status = f"EGRP | {info['players']}/{info['max_players']} Players"
        else:
            latest_players_status = "EGRP | Server Offline"

        cfg = load_config()
        ch_id = cfg.get("channel_id")
        msg_id = cfg.get("message_id")
        if not ch_id or not msg_id:
            return
        try:
            channel = self.get_channel(ch_id) or await self.fetch_channel(ch_id)
            msg = await channel.fetch_message(msg_id)
            await msg.edit(embed=build_embed(info), view=StatusView())
        except Exception as e:
            print("Failed to update status message:", e)

    @update_status_loop.before_loop
    async def before_loop(self):
        await self.wait_until_ready()


bot = EGRPBot()


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")


@bot.tree.command(name="setup-status", description="Post the live Emerald Grand RP server status panel")
@app_commands.check(is_server_owner)
async def setup_status(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    info = await asyncio.to_thread(query_samp, SERVER_IP, SERVER_PORT)
    msg = await interaction.channel.send(embed=build_embed(info), view=StatusView())
    save_config({"channel_id": interaction.channel_id, "message_id": msg.id})
    await interaction.followup.send("Live server status panel created!", ephemeral=True)


@bot.tree.command(name="players", description="Show online players in Emerald Grand RP")
async def players_cmd(interaction: discord.Interaction):
    await interaction.response.defer()
    plist = await asyncio.to_thread(query_players, SERVER_IP, SERVER_PORT)
    if not plist:
        await interaction.followup.send("No players online (or server offline).")
        return
    lines = [f"`[{p['id']}]` **{p['name']}** — Score: {p['score']} | Ping: {p['ping']}ms" for p in plist[:25]]
    embed = discord.Embed(
        title=f"Online Players ({len(plist)})",
        description="\n".join(lines),
        color=0x00E676,
    )
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="rcon", description="Run any SA-MP RCON command on the server (Owner only)")
@app_commands.check(is_server_owner)
async def rcon_cmd(interaction: discord.Interaction, command: str):
    await interaction.response.defer(ephemeral=True)
    res = await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, command)
    out = "\n".join(res) if res else "Command sent (no output)."
    await interaction.followup.send(f"```\n{out[:1900]}\n```", ephemeral=True)


@bot.tree.command(name="say", description="Send an in-game server announcement (Owner only)")
@app_commands.check(is_server_owner)
async def say_cmd(interaction: discord.Interaction, message: str):
    await interaction.response.defer(ephemeral=True)
    await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"say {message}")
    await interaction.followup.send(f"Sent to server: `{message}`", ephemeral=True)


@bot.tree.command(name="kick-ingame", description="Kick a player ID from the SA-MP server (Owner only)")
@app_commands.check(is_server_owner)
async def kick_ig(interaction: discord.Interaction, player_id: int):
    await interaction.response.defer(ephemeral=True)
    res = await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"kick {player_id}")
    await interaction.followup.send(f"Kick sent for ID {player_id}: `{' '.join(res) or 'OK'}`", ephemeral=True)


@bot.tree.command(name="ban-ingame", description="Ban a player ID from the SA-MP server (Owner only)")
@app_commands.check(is_server_owner)
async def ban_ig(interaction: discord.Interaction, player_id: int):
    await interaction.response.defer(ephemeral=True)
    res = await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"ban {player_id}")
    await interaction.followup.send(f"Ban sent for ID {player_id}: `{' '.join(res) or 'OK'}`", ephemeral=True)


@bot.tree.command(name="restart-ingame", description="Restart SA-MP gamemode (gmx) (Owner only)")
@app_commands.check(is_server_owner)
async def restart_ig(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, "gmx")
    await interaction.followup.send("SA-MP gamemode restart (`gmx`) sent!", ephemeral=True)


@bot.tree.command(name="clear", description="Delete messages in this Discord channel (Owner only)")
@app_commands.check(is_server_owner)
async def clear_cmd(interaction: discord.Interaction, amount: int = 10):
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=min(max(1, amount), 100))
    await interaction.followup.send(f"Deleted {len(deleted)} messages.", ephemeral=True)


@bot.tree.error
async def on_app_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    msg = "Only the Server Owner can use this command." if isinstance(error, app_commands.CheckFailure) else f"Error: {error}"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


async def handle_health(request):
    return web.Response(text="EGRP Bot is Online!")


async def main():
    if not BOT_TOKEN:
        print("ERROR: Set DISCORD_TOKEN environment variable!")
        return

    app = web.Application()
    app.router.add_route("*", "/", handle_health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Health server listening on port {port}")

    async with bot:
        await bot.start(BOT_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
