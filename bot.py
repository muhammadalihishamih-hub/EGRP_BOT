import re
import asyncio
import datetime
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
INVITES_FILE = "invites_data.json"
# ==========================================

online_since = None
latest_players_status = "EGRP | Online"
presence_idx = 0
stats_tick = 0
last_online_state = None
invite_cache: dict[int, dict[str, int]] = {}


def load_json(path: str) -> dict:
    if os.path.exists(path):
        try:
            with open(path, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_json(path: str, data: dict):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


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
        pos = 12
        players, max_players = struct.unpack_from("<HH", data, pos)
        return {"online": True, "players": players, "max_players": max_players}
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
    return f"{hrs} hrs, {mins} mins" if hrs > 0 else f"{mins} mins"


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
        title="EMERALD GRAND ROLEPLAY",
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

    @discord.ui.button(label="Copy IP", emoji="📋", style=discord.ButtonStyle.secondary, custom_id="egrp_copy_ip")
    async def copy_ip(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(f"`{SERVER_IP}:{SERVER_PORT}`", ephemeral=True)

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.primary, custom_id="egrp_refresh")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        info = await asyncio.to_thread(query_samp, SERVER_IP, SERVER_PORT)
        await interaction.message.edit(embed=build_embed(info), view=self)
        await interaction.followup.send("Server status refreshed!", ephemeral=True)


async def open_ticket_channel(interaction: discord.Interaction, ticket_type: str):
    guild = interaction.guild
    user = interaction.user
    safe_name = "".join(c for c in user.name.lower() if c.isalnum() or c == "-")[:15] or "user"
    ch_name = f"{ticket_type.lower().replace(' ', '-')}-{safe_name}"

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
    }
    if guild.owner:
        overwrites[guild.owner] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

    cfg = load_json(CONFIG_FILE)
    admin_role_id = cfg.get("admin_role_id")
    if admin_role_id:
        role = guild.get_role(admin_role_id)
        if role:
            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

    channel = await guild.create_text_channel(name=ch_name, overwrites=overwrites, reason=f"{ticket_type} Ticket")
    embed = discord.Embed(
        title=f"{ticket_type} Ticket",
        description=f"Hello {user.mention}, please explain your **{ticket_type}** details below. Staff will assist you shortly.",
        color=0x00E676,
    )
    embed.set_footer(text="Emerald Grand RP Ticket System")
    await channel.send(content=user.mention, embed=embed, view=CloseTicketView())
    await interaction.followup.send(f"Ticket created: {channel.mention}", ephemeral=True)


class CloseTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close Ticket", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="egrp_close_ticket")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Closing ticket in 3 seconds...")
        await asyncio.sleep(3)
        await interaction.channel.delete(reason="Ticket closed")


class FRPTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="FRP", style=discord.ButtonStyle.primary, custom_id="egrp_t_frp")
    async def frp(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await open_ticket_channel(interaction, "FRP")

    @discord.ui.button(label="GANG FRP", style=discord.ButtonStyle.secondary, custom_id="egrp_t_gfrp")
    async def gang_frp(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await open_ticket_channel(interaction, "GANG FRP")

    @discord.ui.button(label="FACTION FRP", style=discord.ButtonStyle.secondary, custom_id="egrp_t_ffrp")
    async def faction_frp(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await open_ticket_channel(interaction, "FACTION FRP")


class VIPTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="VIP", style=discord.ButtonStyle.danger, custom_id="egrp_t_vip")
    async def vip(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await open_ticket_channel(interaction, "VIP Donation")


class FactionTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="FACTION APPLICATION", style=discord.ButtonStyle.primary, custom_id="egrp_t_faction")
    async def faction(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await open_ticket_channel(interaction, "Faction Application")



class WhitelistReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Approve", emoji="✅", style=discord.ButtonStyle.success, custom_id="egrp_wl_approve")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_wl_staff(interaction):
            await interaction.response.send_message("Only Admins or the Server Owner can approve whitelists.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        emb = interaction.message.embeds[0]
        dc_val = ""
        for fld in emb.fields:
            if fld.name.lower() == "discord":
                dc_val = (fld.value or "").strip()
                break

        role_status = ""
        if interaction.guild and dc_val and dc_val != "-":
            q = dc_val.lstrip("@").lower()
            target_member = None
            if q.isdigit():
                target_member = interaction.guild.get_member(int(q))
            elif q.startswith("<@") and q.endswith(">"):
                uid = q.strip("<@!>")
                if uid.isdigit():
                    target_member = interaction.guild.get_member(int(uid))
            if target_member is None:
                for m in interaction.guild.members:
                    if (
                        m.name.lower() == q
                        or (m.global_name and m.global_name.lower() == q)
                        or m.display_name.lower() == q
                        or str(m).lower() == q
                    ):
                        target_member = m
                        break

            wl_role = discord.utils.get(interaction.guild.roles, name="ᴅᴄ ᴡʜɪᴛᴇʟɪꜱᴛᴇᴅ")
            if wl_role is None:
                for r in interaction.guild.roles:
                    if r.name.strip().lower() in ("dc whitelisted", "ᴅᴄ ᴡʜɪᴛᴇʟɪꜱᴛᴇᴅ"):
                        wl_role = r
                        break

            if wl_role is None:
                role_status = " (Warning: Role 'ᴅᴄ ᴡʜɪᴛᴇʟɪꜱᴛᴇᴅ' not found)"
            elif target_member is None:
                role_status = f" (Warning: Member '{dc_val}' not found in server)"
            else:
                try:
                    await target_member.add_roles(wl_role, reason=f"Whitelist approved by {interaction.user}")
                    role_status = f" & gave {wl_role.name} to {target_member.mention}"
                except discord.Forbidden:
                    role_status = " (Warning: Bot role is below 'ᴅᴄ ᴡʜɪᴛᴇʟɪꜱᴛᴇᴅ' — move Bot role higher in Server Settings)"
                except Exception as e:
                    role_status = f" (Role error: {e})"

        emb.color = 0x00E676
        emb.title = "✅ WHITELIST APPROVED"
        emb.set_footer(text=f"Approved by {interaction.user.display_name}")
        await interaction.message.edit(embed=emb, view=None)
        await interaction.followup.send(f"Whitelist Approved!{role_status}", ephemeral=True)

    @discord.ui.button(label="Reject", emoji="❌", style=discord.ButtonStyle.danger, custom_id="egrp_wl_reject")
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_wl_staff(interaction):
            await interaction.response.send_message("Only Admins or the Server Owner can reject whitelists.", ephemeral=True)
            return
        emb = interaction.message.embeds[0]
        emb.color = 0xFF3B30
        emb.title = "❌ WHITELIST REJECTED"
        emb.set_footer(text=f"Rejected by {interaction.user.display_name}")
        await interaction.message.edit(embed=emb, view=None)
        await interaction.response.send_message("Whitelist Rejected.", ephemeral=True)

def is_server_owner(i: discord.Interaction) -> bool:
    return i.guild is not None and i.user.id == i.guild.owner_id

def is_wl_staff(i: discord.Interaction) -> bool:
    if i.guild is None:
        return False
    if i.user.id == i.guild.owner_id:
        return True
    if isinstance(i.user, discord.Member):
        if i.user.guild_permissions.administrator:
            return True
        if any("admin" in r.name.lower() for r in i.user.roles):
            return True
    return False

def is_wl_staff(i: discord.Interaction) -> bool:
    if i.guild is None:
        return False
    if i.user.id == i.guild.owner_id:
        return True
    if isinstance(i.user, discord.Member):
        if i.user.guild_permissions.administrator:
            return True
        if any("admin" in r.name.lower() for r in i.user.roles):
            return True
    return False

def is_wl_staff(i: discord.Interaction) -> bool:
    if i.guild is None:
        return False
    if i.user.id == i.guild.owner_id:
        return True
    if isinstance(i.user, discord.Member):
        if i.user.guild_permissions.administrator:
            return True
        if any("admin" in r.name.lower() for r in i.user.roles):
            return True
    return False


class SelfRoleView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _toggle(self, interaction: discord.Interaction, key: str, opposite_key: str):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        cfg = load_json(CONFIG_FILE)
        roles_cfg = cfg.get("self_roles", {})
        rid = roles_cfg.get(key)
        opp_id = roles_cfg.get(opposite_key)
        role = interaction.guild.get_role(rid) if rid else None
        if not role:
            await interaction.response.send_message("Self-role is not configured yet. Ask an Admin to run /self-role-panel.", ephemeral=True)
            return
        try:
            if role in interaction.user.roles:
                await interaction.user.remove_roles(role, reason="Self-role toggle")
                await interaction.response.send_message(f"Removed {role.mention}", ephemeral=True)
            else:
                if opp_id:
                    opp_role = interaction.guild.get_role(opp_id)
                    if opp_role and opp_role in interaction.user.roles:
                        await interaction.user.remove_roles(opp_role, reason="Self-role switch")
                await interaction.user.add_roles(role, reason="Self-role toggle")
                await interaction.response.send_message(f"Added {role.mention}", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("Bot role must be higher than self-roles in Server Settings -> Roles.", ephemeral=True)

    @discord.ui.button(label="Male", emoji="👦", style=discord.ButtonStyle.secondary, custom_id="egrp_sr_male")
    async def sr_male(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._toggle(interaction, "male", "female")

    @discord.ui.button(label="Female", emoji="👧", style=discord.ButtonStyle.secondary, custom_id="egrp_sr_female")
    async def sr_female(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._toggle(interaction, "female", "male")

    @discord.ui.button(label="Mobile Player", emoji="📱", style=discord.ButtonStyle.secondary, custom_id="egrp_sr_mobile")
    async def sr_mobile(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._toggle(interaction, "mobile", "pc")

    @discord.ui.button(label="PC Player", emoji="🖥️", style=discord.ButtonStyle.secondary, custom_id="egrp_sr_pc")
    async def sr_pc(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._toggle(interaction, "pc", "mobile")


# ==================== STAFF APPLICATION SYSTEM ====================
STAFF_CONFIG_FILE = "staff_config.json"
staff_part1_cache = {}

def load_staff_cfg():
    try:
        with open(STAFF_CONFIG_FILE, "r") as f:
            return json.load(f)
    except Exception:
        return {}

def save_staff_cfg(data):
    with open(STAFF_CONFIG_FILE, "w") as f:
        json.dump(data, f)

class StaffApplyPart2Modal(discord.ui.Modal, title="EGRP Staff Application (Part 2/2)"):
    q6 = discord.ui.TextInput(
        label="6. How to handle a toxic/abusive player?",
        placeholder="Calmly warn, gather proof, or mute/punish?",
        style=discord.TextStyle.paragraph,
        max_length=350,
        required=True
    )
    q7 = discord.ui.TextInput(
        label="7. What if your friend breaks a rule?",
        placeholder="Will you punish them equally without bias?",
        style=discord.TextStyle.paragraph,
        max_length=350,
        required=True
    )
    q8 = discord.ui.TextInput(
        label="8. Two players argue with no proof?",
        placeholder="How will you resolve a situation with no evidence?",
        style=discord.TextStyle.paragraph,
        max_length=350,
        required=True
    )
    q9 = discord.ui.TextInput(
        label="9. Why should we choose you as Staff?",
        placeholder="Your strengths: patience, fairness, activity...",
        style=discord.TextStyle.paragraph,
        max_length=350,
        required=True
    )
    q10 = discord.ui.TextInput(
        label="10. Agree to follow all Owner rules?",
        placeholder="Type 'Yes, I agree' and add any final note...",
        max_length=150,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        p1 = staff_part1_cache.pop(interaction.user.id, None)
        if not p1:
            return await interaction.response.send_message("❌ Session expired. Please click **Apply for Staff** again.", ephemeral=True)

        cfg = load_staff_cfg()
        ch_id = cfg.get(str(interaction.guild_id))
        ch = interaction.guild.get_channel(ch_id) if ch_id else None
        if not ch:
            ch = next((c for c in interaction.guild.text_channels if "staff-app" in c.name.lower() or "application" in c.name.lower()), None) or interaction.channel
        if not ch:
            return await interaction.response.send_message("❌ Review channel not found. Ask Owner to run `/staffpanel` again.", ephemeral=True)

        emb = discord.Embed(
            title="📋 New Staff Application",
            color=discord.Color.gold(),
            timestamp=datetime.datetime.utcnow()
        )
        emb.set_author(name=f"{interaction.user} ({interaction.user.id})", icon_url=interaction.user.display_avatar.url)
        emb.add_field(name="1. In-Game Name, Level & Age", value=p1["q1"], inline=False)
        emb.add_field(name="2. Timezone & Active Hours", value=p1["q2"], inline=False)
        emb.add_field(name="3. Previous Staff Experience", value=p1["q3"], inline=False)
        emb.add_field(name="4. RDM, VDM, MG & FailRP", value=p1["q4"], inline=False)
        emb.add_field(name="5. Powergaming & FearRP", value=p1["q5"], inline=False)
        emb.add_field(name="6. Handling Toxic Players", value=self.q6.value, inline=False)
        emb.add_field(name="7. Friend Breaking Rules", value=self.q7.value, inline=False)
        emb.add_field(name="8. Dispute With No Proof", value=self.q8.value, inline=False)
        emb.add_field(name="9. Why Choose You?", value=self.q9.value, inline=False)
        emb.add_field(name="10. Staff Rules Agreement", value=self.q10.value, inline=False)
        emb.add_field(name="Status", value="⏳ Pending Owner Review", inline=False)
        emb.set_footer(text=f"Applicant ID: {interaction.user.id}")

        await ch.send(embed=emb, view=StaffReviewView())
        await interaction.response.send_message("✅ Your complete 10-question staff application has been submitted! The Server Owner will review it soon.", ephemeral=True)

class StaffPart2View(discord.ui.View):
    def __init__(self, user_id: int):
        super().__init__(timeout=600)
        self.user_id = user_id

    @discord.ui.button(label="Continue to Part 2 (Final Step)", style=discord.ButtonStyle.success, emoji="➡️")
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("❌ This button is not for you.", ephemeral=True)
        await interaction.response.send_modal(StaffApplyPart2Modal())

class StaffApplyModal(discord.ui.Modal, title="EGRP Staff Application (Part 1/2)"):
    q1 = discord.ui.TextInput(
        label="1. In-Game Name, Level & Real Age",
        placeholder="Example: Jos_Perero | Level 5 | 19",
        max_length=100,
        required=True
    )
    q2 = discord.ui.TextInput(
        label="2. Timezone & Daily Active Hours",
        placeholder="Example: India (IST) | 4-5 hours daily",
        max_length=120,
        required=True
    )
    q3 = discord.ui.TextInput(
        label="3. Previous Staff / Admin Experience",
        placeholder="List previous servers/ranks or write 'None'",
        style=discord.TextStyle.paragraph,
        max_length=300,
        required=True
    )
    q4 = discord.ui.TextInput(
        label="4. Define: RDM, VDM, MG & FailRP",
        placeholder="Explain each rule clearly in your own words...",
        style=discord.TextStyle.paragraph,
        max_length=400,
        required=True
    )
    q5 = discord.ui.TextInput(
        label="5. Explain Powergaming & FearRP",
        placeholder="Define both with a short example...",
        style=discord.TextStyle.paragraph,
        max_length=400,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        staff_part1_cache[interaction.user.id] = {
            "q1": self.q1.value,
            "q2": self.q2.value,
            "q3": self.q3.value,
            "q4": self.q4.value,
            "q5": self.q5.value,
        }
        await interaction.response.send_message(
            "✅ **Part 1 saved!** Click the button below to complete **Part 2 (Questions 6–10)**:",
            view=StaffPart2View(interaction.user.id),
            ephemeral=True
        )

class StaffReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _handle_decision(self, interaction: discord.Interaction, accepted: bool):
        if not interaction.guild or interaction.user.id != interaction.guild.owner_id:
            return await interaction.response.send_message("❌ Only the Server Owner can accept or reject staff applications!", ephemeral=True)

        emb = interaction.message.embeds[0]
        applicant_id = None
        if emb.footer and emb.footer.text and "Applicant ID:" in emb.footer.text:
            try:
                applicant_id = int(emb.footer.text.split("Applicant ID:")[1].strip())
            except Exception:
                pass

        for idx, field in enumerate(emb.fields):
            if field.name == "Status":
                emb.set_field_at(
                    idx,
                    name="Status",
                    value=f"{'✅ ACCEPTED' if accepted else '❌ REJECTED'} by {interaction.user.mention}",
                    inline=False
                )
                break
        emb.color = discord.Color.green() if accepted else discord.Color.red()

        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(embed=emb, view=self)

        if applicant_id:
            member = interaction.guild.get_member(applicant_id)
            if member:
                try:
                    msg = (
                        "🎉 **Congratulations!** Your Staff Application for **Emerald Grand Roleplay** has been **ACCEPTED** by the Owner!"
                        if accepted else
                        "❌ Your Staff Application for **Emerald Grand Roleplay** was **REJECTED** this time. You can improve and apply again later."
                    )
                    await member.send(msg)
                except Exception:
                    pass

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success, emoji="✅", custom_id="egrp_staff_accept")
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handle_decision(interaction, True)

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger, emoji="❌", custom_id="egrp_staff_reject")
    async def reject_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handle_decision(interaction, False)

class StaffApplyPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Apply for Staff", style=discord.ButtonStyle.primary, emoji="📝", custom_id="egrp_staff_apply")
    async def apply_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(StaffApplyModal())

class EGRPBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.invites = True
        intents.message_content = True
        super().__init__(command_prefix=";", intents=intents)

    async def setup_hook(self):
        for v in [StatusView(), CloseTicketView(), FRPTicketView(), VIPTicketView(), FactionTicketView(), WhitelistReviewView(), SelfRoleView(), StaffApplyPanelView(), StaffReviewView()]:
            self.add_view(v)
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
        global latest_players_status, last_online_state, stats_tick
        stats_tick += 1
        if stats_tick % 10 == 0:
            for g in self.guilds:
                await update_dc_stats_channels(g)
        info = await asyncio.to_thread(query_samp, SERVER_IP, SERVER_PORT)
        is_online = bool(info and info.get("online"))
        if is_online:
            latest_players_status = f"EGRP | {info['players']}/{info['max_players']} Players"
        else:
            latest_players_status = "EGRP | Server Offline"

        cfg = load_json(CONFIG_FILE)

        # Back Online / Offline announcement
        if last_online_state is not None and is_online != last_online_state:
            ann_ch_id = cfg.get("announce_channel_id")
            if ann_ch_id:
                try:
                    ach = self.get_channel(ann_ch_id) or await self.fetch_channel(ann_ch_id)
                    if is_online:
                        emb = discord.Embed(
                            title="CITY ANNOUNCEMENT",
                            description=f"**EMERALD GRAND ROLEPLAY IS BACK ONLINE!**\nConnect: `{SERVER_IP}:{SERVER_PORT}`",
                            color=0x00E676,
                        )
                        emb.set_footer(text="Emerald Grand Roleplay")
                        await ach.send(content="**EMERALD GRAND ROLEPLAY is Back Online!**", embed=emb)
                    else:
                        emb = discord.Embed(
                            title="CITY ANNOUNCEMENT",
                            description="**EMERALD GRAND ROLEPLAY IS CURRENTLY OFFLINE / RESTARTING.**",
                            color=0xFF3B30,
                        )
                        await ach.send(embed=emb)
                except Exception as e:
                    print("Announce error:", e)
        last_online_state = is_online

        # 24/7 VC auto-reconnect
        vc_id = cfg.get("vc_id")
        if vc_id:
            try:
                vc = self.get_channel(vc_id) or await self.fetch_channel(vc_id)
                if isinstance(vc, discord.VoiceChannel) and (not vc.guild.voice_client or not vc.guild.voice_client.is_connected()):
                    await vc.connect(self_deaf=True, self_mute=False, reconnect=True)
            except Exception as e:
                print("VC reconnect error:", e)

        # Admin Voice Status auto-update
        avc_ch = cfg.get("admin_vc_channel_id")
        avc_msg = cfg.get("admin_vc_msg_id")
        admin_role_id = cfg.get("admin_role_id")
        if avc_ch and avc_msg:
            try:
                ch = self.get_channel(avc_ch) or await self.fetch_channel(avc_ch)
                m = await ch.fetch_message(avc_msg)
                guild = ch.guild
                admins_in_vc = []
                for vc in guild.voice_channels:
                    for mem in vc.members:
                        if (admin_role_id and any(r.id == admin_role_id for r in mem.roles)) or mem.guild_permissions.administrator:
                            if not mem.bot:
                                admins_in_vc.append(f"• {mem.mention} — in **{vc.name}**")
                desc = "\n".join(admins_in_vc) if admins_in_vc else "No admins currently connected to voice."
                aemb = discord.Embed(title="Admin Voice Status", description=desc, color=0x00E676 if admins_in_vc else 0x2B2D31, timestamp=discord.utils.utcnow())
                aemb.set_footer(text=f"{len(admins_in_vc)} admins online in VC")
                await m.edit(embed=aemb)
            except Exception as e:
                print("Admin VC update error:", e)

        # Server Status embed auto-update
        ch_id = cfg.get("channel_id")
        msg_id = cfg.get("message_id")
        if ch_id and msg_id:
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

@bot.tree.command(name="staffpanel", description="Post the Staff Application panel (Owner Only)")
@app_commands.describe(review_channel="Channel where submitted applications will be sent")
async def staffpanel(interaction: discord.Interaction, review_channel: discord.TextChannel = None):
    if not interaction.guild or interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("❌ Only the Server Owner can use this command!", ephemeral=True)
    target = review_channel or interaction.channel
    cfg = load_staff_cfg()
    cfg[str(interaction.guild_id)] = target.id
    save_staff_cfg(cfg)

    emb = discord.Embed(
        title="🛡️ Emerald Grand Roleplay — Staff Applications",
        description=(
            "Want to help keep **EGRP** fair, fun, and rule-abiding? Apply for the Staff Team below!\n\n"
            "**Requirements:**\n"
            "• Know basic RP rules (RDM, VDM, FailRP, Metagaming)\n"
            "• Active daily in-game and on Discord\n"
            "• Polite, mature, and unbiased attitude\n\n"
            "Click **Apply for Staff** below to fill out the form."
        ),
        color=discord.Color.from_rgb(46, 204, 113)
    )
    emb.set_footer(text="Emerald Grand Roleplay | Staff Recruitment")
    await interaction.channel.send(embed=emb, view=StaffApplyPanelView())
    await interaction.response.send_message(f"✅ Staff panel posted! Applications will be sent to {target.mention}.", ephemeral=True)



@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    for g in bot.guilds:
        try:
            invs = await g.invites()
            invite_cache[g.id] = {inv.code: inv.uses or 0 for inv in invs}
        except Exception:
            pass


@bot.event

@bot.event
async def on_invite_create(invite: discord.Invite):
    if invite.guild:
        invite_cache.setdefault(invite.guild.id, {})[invite.code] = invite.uses or 0


async def _egrp_get_ch(guild: discord.Guild, ch_id: int):
    ch = guild.get_channel(ch_id)
    if ch is None:
        try:
            ch = await bot.fetch_channel(ch_id)
        except Exception as e:
            print(f"[EGRP] fetch_channel({ch_id}) failed: {e}")
    return ch

@bot.event
async def on_invite_delete(invite: discord.Invite):
    if invite.guild and invite.guild.id in invite_cache:
        invite_cache[invite.guild.id].pop(invite.code, None)

async def on_member_join(member: discord.Member):
    print(f"[EGRP JOIN] {member} joined {member.guild.name}")
    g = member.guild
    try:
        wch = (await _egrp_get_ch(g, 1578381754807615632)) or await bot.fetch_channel(1578381754807615632)
        if wch:
            emb = discord.Embed(
                title="\U0001f451 Welcome to Emerald Grand Roleplay [EGRP]!",
                description=(
                    f"Hey {member.mention}, welcome to the **EGRP Family**! \U0001f389\n\n"
                    "We're excited to have you here. Get ready for an amazing roleplay experience!\n\n"
                    "\U0001f4dc **Read the Server Rules** before jumping in\n"
                    "\U0001f465 **Meet our Community** in general chat\n"
                    "\U0001f3ae **Get Whitelisted** & start your RP journey!\n\n"
                    f"**Member Count:** #{g.member_count}"
                ),
                color=0x00FF66,
            )
            emb.set_thumbnail(url=member.display_avatar.url)
            emb.set_footer(text="EMERALD GRAND ROLEPLAY [EGRP] \u2022 Enjoy your stay!")
            if os.path.exists("welcome.png") and os.path.getsize("welcome.png") > 0:
                f = discord.File("welcome.png", filename="welcome.png")
                emb.set_image(url="attachment://welcome.png")
                await wch.send(content=f"Welcome {member.mention}!", embed=emb, file=f)
            else:
                await wch.send(content=f"Welcome {member.mention}!", embed=emb)
    except Exception as e:
        print("Welcome error:", e)
    try:
        new_invs = await g.invites()
    except Exception:
        return
    old_map = invite_cache.get(g.id, {})
    inviter = None
    for inv in new_invs:
        if (inv.uses or 0) > old_map.get(inv.code, 0):
            inviter = inv.inviter
            break
    invite_cache[g.id] = {inv.code: inv.uses or 0 for inv in new_invs}
    if inviter:
        data = load_json(INVITES_FILE)
        gdata = data.setdefault(str(g.id), {})
        u = gdata.setdefault(str(inviter.id), {"total": 0, "left": 0, "fake": 0, "invited": []})
        is_fake = (discord.utils.utcnow() - member.created_at).days < 7
        u["total"] += 1
        if is_fake:
            u["fake"] += 1
        if member.id not in u["invited"]:
            u["invited"].append(member.id)
        gdata[f"by_{member.id}"] = inviter.id
        save_json(INVITES_FILE, data)

    try:
        cfg = load_json(CONFIG_FILE)
        inv_ch_id = cfg.get("invite_channel_id")
        ich = ((await _egrp_get_ch(g, inv_ch_id)) or await bot.fetch_channel(inv_ch_id)) if inv_ch_id else None
        if not ich:
            ich = next((c for c in g.text_channels if "invite" in c.name.lower()), None)
        if ich:
                emb = discord.Embed(
                    title="📥 Member Joined",
                    color=0x00E676,
                    timestamp=discord.utils.utcnow(),
                )
                emb.set_thumbnail(url=member.display_avatar.url)
                emb.add_field(name="👤 User", value=member.mention, inline=False)
                emb.add_field(name="🏷️ Name", value=f"{member.display_name} (@{member.name})", inline=False)
                if inviter:
                    data = load_json(INVITES_FILE)
                    u = data.get(str(g.id), {}).get(str(inviter.id), {"total": 1, "left": 0, "fake": 0})
                    pts = max(0, u.get("total", 0) - u.get("left", 0) - u.get("fake", 0))
                    emb.add_field(name="👥 Invited By", value=inviter.mention, inline=False)
                    emb.add_field(name="📊 Total Invites", value=str(pts), inline=False)
                else:
                    emb.add_field(name="👥 Invited By", value="Unknown / Direct Link", inline=False)
                emb.add_field(name="👥 Member Count", value=str(g.member_count), inline=False)
                emb.set_footer(text="Emerald Grand Roleplay [EGRP]")
                await ich.send(embed=emb)
    except Exception as e:
        print("Invite log error:", e)




@bot.tree.command(name="set-invite-channel", description="Set channel for Invite Tracker logs (Admin/Owner only)")
async def set_invite_channel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not is_wl_staff(interaction):
        await interaction.response.send_message("Only Admins or the Server Owner can set the invite channel.", ephemeral=True)
        return
    cfg = load_json(CONFIG_FILE)
    cfg["invite_channel_id"] = channel.id
    save_json(CONFIG_FILE, cfg)
    await interaction.response.send_message(f"Invite Tracker logs will be sent to {channel.mention}.", ephemeral=True)



@bot.tree.command(name="self-role-panel", description="Post the EGRP Self-Role panel (Admin/Owner only)")
async def self_role_panel(
    interaction: discord.Interaction,
    male: discord.Role,
    female: discord.Role,
    mobile: discord.Role,
    pc: discord.Role,
):
    if not is_wl_staff(interaction):
        await interaction.response.send_message("Only Admins or the Server Owner can post the self-role panel.", ephemeral=True)
        return
    cfg = load_json(CONFIG_FILE)
    cfg["self_roles"] = {
        "male": male.id,
        "female": female.id,
        "mobile": mobile.id,
        "pc": pc.id,
    }
    save_json(CONFIG_FILE, cfg)
    emb = discord.Embed(
        title="🎭 TAKE YOUR ROLE",
        description=(
            "Click the buttons below to assign or remove your roles:\n\n"
            f"👦 ─ {male.mention}\n"
            f"👧 ─ {female.mention}\n"
            f"📱 ─ {mobile.mention}\n"
            f"🖥️ ─ {pc.mention}"
        ),
        color=0x00E676,
    )
    emb.set_footer(text="Emerald Grand Roleplay [EGRP] Self-Role System")
    if os.path.exists("welcome.png") and os.path.getsize("welcome.png") > 0:
        f = discord.File("welcome.png", filename="welcome.png")
        emb.set_image(url="attachment://welcome.png")
        await interaction.channel.send(embed=emb, file=f, view=SelfRoleView())
    else:
        await interaction.channel.send(embed=emb, view=SelfRoleView())
    await interaction.response.send_message("Self-role panel posted!", ephemeral=True)

def build_ign_sticky_embed(guild: discord.Guild | None) -> discord.Embed:
    emb = discord.Embed(
        title="📝 Firstname_Lastname",
        description=(
            "**Allowed Names Like This:** `Jos_Perero`, `Ameen_Khan`\n"
            "Always use a realistic name. The names should be real-life based RP names.\n\n"
            "**Not Allowed Names:**\n"
            "Using words like `God`, `Gaming`, `Jod`, `Bro`, `Mr`, `Yt`, `Lord`, `Toxic`, "
            "numbers, or single-word names are **not allowed!**\n\n"
            "✅ - Whitelisted In-Game\n"
            "❌ - Non-RP Name\n"
            "🔒 - Name Already Taken\n"
            "⚠️ - Account Not Registered In-Game\n\n"
            "**PUT YOUR IN-GAME NAME HERE AFTER REGISTERING TO GET WHITELIST**"
        ),
        color=0x00E676,
    )
    if guild and guild.icon:
        emb.set_thumbnail(url=guild.icon.url)
    emb.set_footer(text="Emerald Grand Roleplay [EGRP] • In-Game Name Guide")
    return emb

@bot.tree.command(name="set-ig-wl-role", description="Set the Discord IG Whitelist role (Admin/Owner only)")
async def set_ig_wl_role(interaction: discord.Interaction, role: discord.Role):
    if not is_wl_staff(interaction):
        await interaction.response.send_message("Only Admins or the Server Owner can set this role.", ephemeral=True)
        return
    cfg = load_json(CONFIG_FILE)
    cfg["ig_wl_role_id"] = role.id
    save_json(CONFIG_FILE, cfg)
    await interaction.response.send_message(f"IG Whitelist role set to {role.mention}!", ephemeral=True)

@bot.tree.command(name="ig-whitelist", description="Whitelist a player In-Game by Firstname_Lastname (Admin/Owner only)")
async def ig_whitelist_cmd(interaction: discord.Interaction, username: str):
    if not is_wl_staff(interaction):
        await interaction.response.send_message("Only Admins or the Server Owner can use this.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    res = await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"igwl {username.strip()}")
    await interaction.followup.send(f"Sent In-Game Whitelist for `{username.strip()}` (`{res or 'OK'}`)", ephemeral=True)

@bot.tree.command(name="set-ign-channel", description="Set sticky In-Game Names channel (Admin/Owner only)")
async def set_ign_channel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not is_wl_staff(interaction):
        await interaction.response.send_message("Only Admins or the Server Owner can set this channel.", ephemeral=True)
        return
    cfg = load_json(CONFIG_FILE)
    cfg["ign_channel_id"] = channel.id
    msg = await channel.send(embed=build_ign_sticky_embed(interaction.guild))
    cfg["ign_sticky_msg_id"] = msg.id
    save_json(CONFIG_FILE, cfg)
    await interaction.response.send_message(f"In-Game Names sticky guide set in {channel.mention}!", ephemeral=True)

OTHER_RP_SAFE_SINGLE = {
    "egrp", "sharp", "warp", "corp", "harp", "carp", "tarp", "chirp",
    "slurp", "burp", "usurp", "scarp", "rearp", "group",
}
OTHER_RP_SAFE_PREV = {
    "emerald", "grand", "egrp", "fear", "fail", "non", "power", "meta",
    "pd", "egpd", "ems", "gang", "mafia", "police", "doctor", "good",
    "real", "best", "proper", "serious", "quality", "hard", "fun",
    "start", "new", "full", "ic", "ooc", "text", "voice", "samp",
    "in", "for", "the", "this", "that", "our", "my", "your", "any",
    "some", "no", "do", "to", "of", "with", "about", "like", "is",
    "was", "are", "be", "get", "got", "join", "play", "playing",
    "love", "enjoy", "great", "amazing", "nice", "bad", "poor", "low",
    "high", "heavy", "light", "strict", "lite", "mini", "super", "pure",
    "true", "basic", "normal", "regular", "daily", "active", "passive",
    "combat", "random", "casual", "actual", "clean", "smooth", "slow", "fast",
}

def detects_other_rp(text: str) -> str | None:
    t = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    words = t.split()
    for idx, w in enumerate(words):
        if len(w) >= 4 and w.endswith("rp") and w not in OTHER_RP_SAFE_SINGLE:
            return w
        if w in ("rp", "roleplay") and idx > 0:
            prev = words[idx - 1]
            if prev not in OTHER_RP_SAFE_PREV and not prev.isdigit():
                return f"{prev} {w}"
    return None

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    if message.guild and isinstance(message.author, discord.Member):
        is_staff = (
            message.author.id == message.guild.owner_id
            or message.author.guild_permissions.administrator
            or any("admin" in r.name.lower() for r in message.author.roles)
        )
        if not is_staff:
            hit = detects_other_rp(message.content or "")
            if hit:
                try:
                    await message.delete()
                except Exception:
                    pass
                try:
                    wemb = discord.Embed(
                        title="⚠️ WARNING • OTHER RP SERVER MENTION",
                        description=(
                            f"{message.author.mention}, mentioning other RP servers (`{hit}`) is not allowed here!\n"
                            "Only **Emerald Grand Roleplay [EGRP]** is permitted. Repeated violations may lead to a mute or ban."
                        ),
                        color=0xFF3B30,
                    )
                    wemb.set_footer(text="Emerald Grand Roleplay [EGRP] Auto-Mod")
                    await message.channel.send(content=message.author.mention, embed=wemb)
                except Exception as e:
                    print("RP warn error:", e)
                return
    try:
        cfg = load_json(CONFIG_FILE)
        if message.guild and message.channel.id == cfg.get("ign_channel_id"):
            ign_text = (message.content or "").strip()
            if re.fullmatch(r"[A-Za-z]{2,15}_[A-Za-z]{2,15}", ign_text):
                ig_role_id = cfg.get("ig_wl_role_id")
                has_ig_role = isinstance(message.author, discord.Member) and (
                    (ig_role_id and any(r.id == ig_role_id for r in message.author.roles))
                    or any("ig" in r.name.lower() and "whitelist" in r.name.lower() for r in message.author.roles)
                    or message.author.id == message.guild.owner_id
                    or message.author.guild_permissions.administrator
                )
                if has_ig_role:
                    await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"igwl {ign_text}")
                    try:
                        await message.add_reaction("✅")
                    except Exception:
                        pass
                else:
                    try:
                        await message.add_reaction("❌")
                        await message.reply(f"{message.author.mention} You need the **IG Whitelist** role in Discord first!", delete_after=15)
                    except Exception:
                        pass
            old_id = cfg.get("ign_sticky_msg_id")
            if old_id:
                try:
                    old_msg = await message.channel.fetch_message(old_id)
                    await old_msg.delete()
                except Exception:
                    pass
            new_msg = await message.channel.send(embed=build_ign_sticky_embed(message.guild))
            cfg["ign_sticky_msg_id"] = new_msg.id
            save_json(CONFIG_FILE, cfg)
    except Exception as e:
        print("IGN sticky error:", e)
    await bot.process_commands(message)

@bot.event
async def on_member_remove(member: discord.Member):
    data = load_json(INVITES_FILE)
    gdata = data.get(str(member.guild.id), {})
    inviter_id = gdata.get(f"by_{member.id}")
    if inviter_id and str(inviter_id) in gdata:
        gdata[str(inviter_id)]["left"] += 1
        save_json(INVITES_FILE, data)


def get_invite_embed(guild: discord.Guild, target: discord.Member) -> discord.Embed:
    data = load_json(INVITES_FILE).get(str(guild.id), {})
    u = data.get(str(target.id), {"total": 0, "left": 0, "fake": 0})
    pts = max(0, u["total"] - u["left"] - u["fake"])
    emb = discord.Embed(
        title=f"Invites for {target.display_name}",
        description=f"{target.mention} has **{pts}** invites",
        color=0x00E676,
    )
    emb.set_thumbnail(url=target.display_avatar.url)
    emb.add_field(name="Total Invites", value=f"**{u['total']}**", inline=False)
    emb.add_field(name="Fake Invites", value=f"**{u['fake']}**", inline=False)
    emb.add_field(name="Left Invites", value=f"**{u['left']}**", inline=False)
    emb.add_field(name="⭐ Points", value=f"**{pts}**", inline=False)
    return emb


@bot.command(name="myinv")
async def myinv_prefix(ctx: commands.Context, member: discord.Member = None):
    target = member or ctx.author
    await ctx.reply(embed=get_invite_embed(ctx.guild, target))


@bot.tree.command(name="invites", description="Check invite stats for yourself or a member")
async def invites_slash(interaction: discord.Interaction, member: discord.Member = None):
    target = member or interaction.user
    await interaction.response.send_message(embed=get_invite_embed(interaction.guild, target))


@bot.tree.command(name="invite-leaderboard", description="Show top inviters leaderboard")
async def invite_lb(interaction: discord.Interaction):
    gdata = load_json(INVITES_FILE).get(str(interaction.guild_id), {})
    rows = []
    for k, v in gdata.items():
        if k.startswith("by_") or not isinstance(v, dict):
            continue
        pts = max(0, v.get("total", 0) - v.get("left", 0) - v.get("fake", 0))
        rows.append((pts, v.get("total", 0), int(k)))
    rows.sort(reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for idx, (pts, tot, uid) in enumerate(rows[:10], 1):
        prefix = medals[idx - 1] if idx <= 3 else f"**{idx}.**"
        lines.append(f"{prefix} <@{uid}>\n✉️ **{tot}** • ⭐ **{pts}**")
    emb = discord.Embed(
        title="🏆 Invite Leaderboard",
        description="\n\n".join(lines) if lines else "No invites tracked yet.",
        color=0x00E676,
    )
    await interaction.response.send_message(embed=emb)


@bot.tree.command(name="setup-status", description="Post live EGRP server status panel (Owner only)")
@app_commands.check(is_server_owner)
async def setup_status(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    info = await asyncio.to_thread(query_samp, SERVER_IP, SERVER_PORT)
    msg = await interaction.channel.send(embed=build_embed(info), view=StatusView())
    cfg = load_json(CONFIG_FILE)
    cfg["channel_id"] = interaction.channel_id
    cfg["message_id"] = msg.id
    save_json(CONFIG_FILE, cfg)
    await interaction.followup.send("Live server status panel created!", ephemeral=True)


@bot.tree.command(name="set-announce-channel", description="Set channel for Back Online announcements (Owner only)")
@app_commands.check(is_server_owner)
async def set_ann(interaction: discord.Interaction, channel: discord.TextChannel):
    cfg = load_json(CONFIG_FILE)
    cfg["announce_channel_id"] = channel.id
    save_json(CONFIG_FILE, cfg)
    await interaction.response.send_message(f"Server status announcements set to {channel.mention}", ephemeral=True)


@bot.tree.command(name="setup-admin-vc", description="Post live Admin Voice Status panel (Owner only)")
@app_commands.check(is_server_owner)
async def setup_admin_vc(interaction: discord.Interaction, admin_role: discord.Role = None):
    await interaction.response.defer(ephemeral=True)
    emb = discord.Embed(title="Admin Voice Status", description="Checking admin voice channels...", color=0x2B2D31)
    msg = await interaction.channel.send(embed=emb)
    cfg = load_json(CONFIG_FILE)
    cfg["admin_vc_channel_id"] = interaction.channel_id
    cfg["admin_vc_msg_id"] = msg.id
    if admin_role:
        cfg["admin_role_id"] = admin_role.id
    save_json(CONFIG_FILE, cfg)
    await interaction.followup.send("Admin Voice Status panel created!", ephemeral=True)


@bot.tree.command(name="setup-frp-ticket", description="Post FRP Ticket panel (Owner only)")
@app_commands.check(is_server_owner)
async def setup_frp(interaction: discord.Interaction):
    emb = discord.Embed(title="FRP Tickets", description="Click a button below to open an FRP report ticket.", color=0x5865F2)
    emb.set_footer(text="Emerald Grand RP Ticket System")
    await interaction.channel.send(embed=emb, view=FRPTicketView())
    await interaction.response.send_message("FRP Ticket panel posted!", ephemeral=True)


@bot.tree.command(name="setup-vip-ticket", description="Post VIP Donation Ticket panel (Owner only)")
@app_commands.check(is_server_owner)
async def setup_vip(interaction: discord.Interaction):
    emb = discord.Embed(title="Donation Ticket", description="Click **VIP** below to open a donation/VIP ticket.", color=0xFF3B30)
    emb.set_footer(text="Emerald Grand RP Ticket System")
    await interaction.channel.send(embed=emb, view=VIPTicketView())
    await interaction.response.send_message("VIP Ticket panel posted!", ephemeral=True)


@bot.tree.command(name="setup-faction-ticket", description="Post Faction Application Ticket panel (Owner only)")
@app_commands.check(is_server_owner)
async def setup_faction(interaction: discord.Interaction):
    emb = discord.Embed(title="Faction Apply", description="Click **FACTION APPLICATION** below to apply for a faction.", color=0x5865F2)
    emb.set_footer(text="Emerald Grand RP Ticket System")
    await interaction.channel.send(embed=emb, view=FactionTicketView())
    await interaction.response.send_message("Faction Apply panel posted!", ephemeral=True)


@bot.tree.command(name="official-links", description="Post Official Links embed (Owner only)")
@app_commands.check(is_server_owner)
async def official_links(
    interaction: discord.Interaction,
    discord_url: str,
    whatsapp_channel: str = "",
    whatsapp_group: str = "",
    instagram: str = "",
    store_url: str = "",
):
    lines = []
    if whatsapp_channel:
        lines.append(f"**WHATSAPP CHANNEL**\n[Click to join]({whatsapp_channel})")
    if whatsapp_group:
        lines.append(f"**WHATSAPP GROUP**\n[Click to join]({whatsapp_group})")
    lines.append(f"**DISCORD**\n[Click to join]({discord_url})")
    if store_url:
        lines.append(f"**EGRP STORE**\n[Click to join]({store_url})")
    if instagram:
        lines.append(f"**INSTAGRAM**\n[Click to join]({instagram})")
    emb = discord.Embed(
        title="EMERALD GRAND ROLEPLAY — OFFICIAL LINKS",
        description="\n\n".join(lines),
        color=0x00E676,
    )
    emb.set_footer(text="Emerald Grand Roleplay Management")
    await interaction.channel.send(embed=emb)
    await interaction.response.send_message("Official links posted!", ephemeral=True)



@bot.tree.command(name="rule", description="Post formatted rules in any channel (Owner only)")
@app_commands.check(is_server_owner)
async def rule_cmd(
    interaction: discord.Interaction,
    title: str,
    rules_text: str,
    channel: discord.TextChannel = None,
    color: str = "red",
):
    target = channel or interaction.channel
    colors = {"red": 0xFF3B30, "green": 0x00E676, "blue": 0x5865F2, "gold": 0xF1C40F}
    col = colors.get(color.lower(), 0xFF3B30)
    parts = [p.strip() for p in rules_text.replace("\\n", "|").replace("\n", "|").split("|") if p.strip()]
    formatted = "\n\n".join(f"🔴 {p}" for p in parts)
    emb = discord.Embed(title=title.upper(), description=formatted, color=col)
    emb.set_author(name="EGRP MANAGEMENT")
    await target.send(embed=emb)
    await interaction.response.send_message(f"Rules posted in {target.mention}!", ephemeral=True)

@bot.tree.command(name="pd-rules", description="Post Police Rules embed (Owner only)")
@app_commands.check(is_server_owner)
async def pd_rules(interaction: discord.Interaction):
    rules = [
        "🔴 **BEING A POLICE OFFICER IS A PRIVILEGE:** Experience diverse and engaging RP scenarios.",
        "🔴 **STRICT RULE COMPLIANCE:** Police officers must strictly adhere to all PD rules.",
        "🔴 **NO ILLEGAL ACTIVITIES:** Officers are prohibited from engaging in illegal activities.",
        "🔴 **FEARLESS ROLEPLAY:** Remain fearless and professional in RP scenarios.",
        "🔴 **AVOID FAVOURITISM:** Never use the police role to assist friends unfairly.",
        "🔴 **ACTIVE MICROPHONE REQUIRED:** An active microphone is mandatory for all officers.",
        "🔴 **EQUIPMENT MANAGEMENT:** Store all equipment in the locker before going off duty.",
        "🔴 **LIMITED EXECUTION RIGHTS:** Allowed only under rare circumstances by senior officers.",
    ]
    emb = discord.Embed(title="POLICE RULES", description="\n\n".join(rules), color=0xFF3B30)
    emb.set_author(name="EGRP MANAGEMENT")
    await interaction.channel.send(embed=emb)
    await interaction.response.send_message("Police Rules posted!", ephemeral=True)


@bot.tree.command(name="unban-log", description="Post an Unban Notice log (Owner only)")
@app_commands.check(is_server_owner)
async def unban_log(interaction: discord.Interaction, player_name: str, channel: discord.TextChannel = None):
    target_ch = channel or interaction.channel
    now_str = datetime.datetime.utcnow().strftime("%A, %d %B %Y %H:%M UTC")
    emb = discord.Embed(
        title="UNBAN NOTICE",
        description=f"**Player:** {player_name}\n**Unbanned By:** {interaction.user.mention}\n**Unbanned Date:** {now_str}",
        color=0x00E676,
    )
    emb.set_footer(text="Emerald Grand Roleplay | Admin Logs")
    await target_ch.send(embed=emb)
    await interaction.response.send_message(f"Unban notice posted in {target_ch.mention}", ephemeral=True)



async def update_dc_stats_channels(guild: discord.Guild):
    cfg = load_json(CONFIG_FILE)
    fam_id = cfg.get("fam_vc_id")
    bots_id = cfg.get("bots_vc_id")
    if not fam_id and not bots_id:
        return
    humans = sum(1 for m in guild.members if not m.bot)
    bots = sum(1 for m in guild.members if m.bot)
    try:
        if fam_id:
            ch = guild.get_channel(fam_id)
            if ch and ch.name != f"｜EGRP FAM: {humans}":
                await ch.edit(name=f"｜EGRP FAM: {humans}")
        if bots_id:
            ch = guild.get_channel(bots_id)
            if ch and ch.name != f"｜EGRP BOTS: {bots}":
                await ch.edit(name=f"｜EGRP BOTS: {bots}")
    except Exception as e:
        print("DC stats update error:", e)


@bot.tree.command(name="setup-dc-stats", description="Create styled 『 DC STATS 』 category with live member/bot counters (Owner only)")
@app_commands.check(is_server_owner)
async def setup_dc_stats(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    ow = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True),
    }
    cat = await guild.create_category("『 DC STATS 』", overwrites=ow, position=0)
    vc_online = await guild.create_voice_channel("🟢online", category=cat, overwrites=ow)
    await guild.create_voice_channel("╭──────────☪", category=cat, overwrites=ow)
    humans = sum(1 for m in guild.members if not m.bot)
    bots = sum(1 for m in guild.members if m.bot)
    vc_fam = await guild.create_voice_channel(f"｜EGRP FAM: {humans}", category=cat, overwrites=ow)
    vc_bots = await guild.create_voice_channel(f"｜EGRP BOTS: {bots}", category=cat, overwrites=ow)
    await guild.create_voice_channel("╰──────────☪", category=cat, overwrites=ow)

    if guild.voice_client:
        await guild.voice_client.move_to(vc_online)
    else:
        await vc_online.connect(self_deaf=True, self_mute=False, reconnect=True)

    cfg = load_json(CONFIG_FILE)
    cfg["vc_id"] = vc_online.id
    cfg["fam_vc_id"] = vc_fam.id
    cfg["bots_vc_id"] = vc_bots.id
    save_json(CONFIG_FILE, cfg)
    await interaction.followup.send("Created `『 DC STATS 』` and joined `🟢online`!", ephemeral=True)

@bot.tree.command(name="joinvc", description="Join a Voice Channel 24/7 (Owner only)")
@app_commands.check(is_server_owner)
async def joinvc_cmd(interaction: discord.Interaction, channel: discord.VoiceChannel):
    await interaction.response.defer(ephemeral=True)
    if interaction.guild.voice_client:
        await interaction.guild.voice_client.move_to(channel)
    else:
        await channel.connect(self_deaf=True, self_mute=False, reconnect=True)
    cfg = load_json(CONFIG_FILE)
    cfg["vc_id"] = channel.id
    save_json(CONFIG_FILE, cfg)
    await interaction.followup.send(f"Joined **{channel.name}** 24/7!", ephemeral=True)


@bot.tree.command(name="leavevc", description="Leave the Voice Channel (Owner only)")
@app_commands.check(is_server_owner)
async def leavevc_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    cfg = load_json(CONFIG_FILE)
    cfg.pop("vc_id", None)
    save_json(CONFIG_FILE, cfg)
    if interaction.guild.voice_client:
        await interaction.guild.voice_client.disconnect(force=True)
    await interaction.followup.send("Left Voice Channel.", ephemeral=True)


@bot.tree.command(name="players", description="Show online players in Emerald Grand RP")
async def players_cmd(interaction: discord.Interaction):
    await interaction.response.defer()
    plist = await asyncio.to_thread(query_players, SERVER_IP, SERVER_PORT)
    if not plist:
        await interaction.followup.send("No players online (or server offline).")
        return
    lines = [f"`[{p['id']}]` **{p['name']}** — Score: {p['score']} | Ping: {p['ping']}ms" for p in plist[:25]]
    embed = discord.Embed(title=f"Online Players ({len(plist)})", description="\n".join(lines), color=0x00E676)
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="rcon", description="Run any SA-MP RCON command (Owner only)")
@app_commands.check(is_server_owner)
async def rcon_cmd(interaction: discord.Interaction, command: str):
    await interaction.response.defer(ephemeral=True)
    res = await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, command)
    out = "\n".join(res) if res else "Command sent (no output)."
    await interaction.followup.send(f"```\n{out[:1900]}\n```", ephemeral=True)


@bot.tree.command(name="say", description="Send an in-game announcement (Owner only)")
@app_commands.check(is_server_owner)
async def say_cmd(interaction: discord.Interaction, message: str):
    await interaction.response.defer(ephemeral=True)
    await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"say {message}")
    await interaction.followup.send(f"Sent to server: `{message}`", ephemeral=True)


@bot.tree.command(name="kick-ingame", description="Kick a player ID in-game (Owner only)")
@app_commands.check(is_server_owner)
async def kick_ig(interaction: discord.Interaction, player_id: int):
    await interaction.response.defer(ephemeral=True)
    res = await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"kick {player_id}")
    await interaction.followup.send(f"Kick sent for ID {player_id}: `{' '.join(res) or 'OK'}`", ephemeral=True)


@bot.tree.command(name="ban-ingame", description="Ban a player ID in-game (Owner only)")
@app_commands.check(is_server_owner)
async def ban_ig(interaction: discord.Interaction, player_id: int):
    await interaction.response.defer(ephemeral=True)
    res = await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, f"ban {player_id}")
    await interaction.followup.send(f"Ban sent for ID {player_id}: `{' '.join(res) or 'OK'}`", ephemeral=True)


@bot.tree.command(name="restart-ingame", description="Restart SA-MP gamemode (Owner only)")
@app_commands.check(is_server_owner)
async def restart_ig(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await asyncio.to_thread(send_rcon, SERVER_IP, SERVER_PORT, RCON_PASSWORD, "gmx")
    await interaction.followup.send("SA-MP gamemode restart (`gmx`) sent!", ephemeral=True)


@bot.tree.command(name="clear", description="Delete messages in this channel (Owner only)")
@app_commands.check(is_server_owner)
async def clear_cmd(interaction: discord.Interaction, amount: int = 10):
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=min(max(1, amount), 100))
    await interaction.followup.send(f"Deleted {len(deleted)} messages.", ephemeral=True)



@bot.tree.command(name="set-whitelist-channel", description="Set channel to receive website whitelist applications (Owner only)")
@app_commands.check(is_server_owner)
async def set_wl_ch(interaction: discord.Interaction, channel: discord.TextChannel):
    cfg = load_json(CONFIG_FILE)
    cfg["wl_channel_id"] = channel.id
    save_json(CONFIG_FILE, cfg)
    await interaction.response.send_message(f"Whitelist applications will be sent to {channel.mention}", ephemeral=True)


@bot.tree.command(name="whitelist-panel", description="Post the Whitelist Apply website link panel (Owner only)")
@app_commands.check(is_server_owner)
async def wl_panel(interaction: discord.Interaction, website_url: str = "https://egrp-bot.onrender.com/whitelist"):
    emb = discord.Embed(
        title="EMERALD GRAND ROLEPLAY — WHITELIST APPLY",
        description="Click the button below to submit your **EGRP Whitelist Application** on our official website.",
        color=0x00E676,
    )
    emb.set_footer(text="Emerald Grand Roleplay Management")
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Apply for Whitelist", emoji="📝", url=website_url))
    await interaction.channel.send(embed=emb, view=view)
    await interaction.response.send_message("Whitelist panel posted!", ephemeral=True)

@bot.tree.error
async def on_app_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    msg = "Only the Server Owner can use this command." if isinstance(error, app_commands.CheckFailure) else f"Error: {error}"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)



WHITELIST_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Emerald Grand Roleplay — Whitelist Application</title>
<style>
  body { margin:0; font-family: 'Segoe UI', sans-serif; background: #07140f; color: #e8f5e9; display:flex; justify-content:center; padding:24px 12px; }
  .card { width:100%; max-width:560px; background:#0d2119; border:1px solid #1b4332; border-radius:14px; padding:26px; box-shadow:0 10px 30px rgba(0,0,0,0.5); }
  h1 { margin:0 0 6px; color:#00e676; font-size:22px; text-align:center; letter-spacing:1px; }
  p.sub { margin:0 0 20px; color:#95b8a8; text-align:center; font-size:13px; }
  label { display:block; margin:12px 0 6px; font-size:13px; font-weight:600; color:#b7e4c7; }
  input, textarea { width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px; border:1px solid #2d6a4f; background:#081610; color:#fff; font-size:14px; }
  textarea { min-height:76px; resize:vertical; }
  button { width:100%; margin-top:18px; padding:12px; border:none; border-radius:8px; background:#00c853; color:#04150c; font-weight:700; font-size:15px; cursor:pointer; }
  button:hover { background:#00e676; }
  .ok { background:#1b4332; color:#b7e4c7; padding:14px; border-radius:8px; text-align:center; margin-top:14px; font-weight:600; }
</style>
</head>
<body>
  <div class="card">
    <h1>EMERALD GRAND ROLEPLAY</h1>
    <p class="sub">Official Whitelist Application Portal</p>
        <form method="POST" action="/whitelist">
            <label>OOC Name (Real Name)</label>
            <input name="ooc_name" placeholder="Enter your real name" required />
            <label>OOC Age</label>
            <input name="ooc_age" type="number" min="13" max="99" placeholder="e.g. 19" required />
            <label>Discord Username</label>
            <input name="discord_user" placeholder="e.g. jos_perero" required />
            <label>In-Game RP Name (Firstname_Lastname)</label>
            <input name="rp_name" placeholder="e.g. Jos_Perero (Realistic name only)" required />
            <label>Character Age</label>
            <input name="age" type="number" min="16" max="80" placeholder="22" required />
            <label>Previous RP Experience</label>
            <textarea name="experience" placeholder="Share your previous SA-MP / FiveM RP experience, servers played, or if you are new..." required></textarea>
            <label>1. What is IC &amp; OOC, and when should you use (( ))?</label>
            <textarea name="ic_ooc" placeholder="Explain In-Character vs Out-Of-Character..." required></textarea>
            <label>2. Explain Powergaming (PG) &amp; Metagaming (MG) with examples</label>
            <textarea name="mg_pg" placeholder="Explain PG and MG..." required></textarea>
            <label>3. What is the New Life Rule (NLR)?</label>
            <textarea name="nlr" placeholder="What should you do if your character dies or gets knocked unconscious?" required></textarea>
            <label>4. Explain RDM &amp; VDM</label>
            <textarea name="rdm_vdm" placeholder="Explain Random Deathmatch and Vehicle Deathmatch..." required></textarea>
            <label>5. What is Cop Baiting &amp; Combat Logging?</label>
            <textarea name="cop_combat" placeholder="Explain Cop Baiting, Combat Logging, and what to do if you crash..." required></textarea>
            <label>6. Explain Fear RP</label>
            <textarea name="fear_rp" placeholder="How should your character act when facing weapons or multiple threats?" required></textarea>
            <label>7. Name Rules, Exploiting &amp; Community Rules</label>
            <textarea name="rules_behavior" placeholder="What should you do if you find a bug/glitch or see harassment? Give a valid RP name example." required></textarea>
            <label>8. Character Backstory</label>
            <textarea name="story" placeholder="Write a short backstory for your character..." required></textarea>
            <button type="submit">Submit Whitelist Application</button>
        </form>
    </div>
</body>
</html>"""

async def handle_wl_get(request):
    return web.Response(text=WHITELIST_HTML, content_type="text/html")

async def handle_wl_post(request):
    data = await request.post()
    ooc_name = str(data.get("ooc_name", "")).strip()
    ooc_age = str(data.get("ooc_age", "")).strip()
    dc_user = str(data.get("discord_user", "")).strip()
    rp_name = str(data.get("rp_name", "")).strip()
    age = str(data.get("age", "")).strip()
    experience = str(data.get("experience", "")).strip()
    ic_ooc = str(data.get("ic_ooc", "")).strip()
    mg_pg = str(data.get("mg_pg", "")).strip()
    nlr = str(data.get("nlr", "")).strip()
    rdm_vdm = str(data.get("rdm_vdm", "")).strip()
    cop_combat = str(data.get("cop_combat", "")).strip()
    fear_rp = str(data.get("fear_rp", "")).strip()
    rules_behavior = str(data.get("rules_behavior", "")).strip()
    story = str(data.get("story", "")).strip()

    cfg = load_json(CONFIG_FILE)
    ch_id = cfg.get("wl_channel_id")
    if ch_id:
        try:
            ch = bot.get_channel(ch_id) or await bot.fetch_channel(ch_id)
            emb = discord.Embed(title="📝 NEW WHITELIST APPLICATION", color=0xF1C40F, timestamp=discord.utils.utcnow())
            emb.add_field(name="OOC Name", value=ooc_name or "-", inline=True)
            emb.add_field(name="OOC Age", value=ooc_age or "-", inline=True)
            emb.add_field(name="Discord", value=dc_user or "-", inline=True)
            emb.add_field(name="RP Name", value=rp_name or "-", inline=True)
            emb.add_field(name="IC Age", value=age or "-", inline=True)
            emb.add_field(name="RP Experience", value=experience[:450] or "-", inline=False)
            emb.add_field(name="IC & OOC", value=ic_ooc[:450] or "-", inline=False)
            emb.add_field(name="PG & MG", value=mg_pg[:450] or "-", inline=False)
            emb.add_field(name="New Life Rule (NLR)", value=nlr[:450] or "-", inline=False)
            emb.add_field(name="RDM & VDM", value=rdm_vdm[:450] or "-", inline=False)
            emb.add_field(name="Cop Baiting & Combat Logging", value=cop_combat[:450] or "-", inline=False)
            emb.add_field(name="Fear RP", value=fear_rp[:450] or "-", inline=False)
            emb.add_field(name="Name, Exploits & Community Rules", value=rules_behavior[:450] or "-", inline=False)
            emb.add_field(name="Backstory", value=story[:450] or "-", inline=False)
            emb.set_footer(text="Emerald Grand RP Whitelist System")
            await ch.send(embed=emb, view=WhitelistReviewView())
        except Exception as e:
            print("Whitelist post error:", e)

    done_html = WHITELIST_HTML.replace(
        "</form>",
        '</form><div class="ok">✅ Application submitted! Staff will review it in Discord soon.</div>',
    )
    return web.Response(text=done_html, content_type="text/html")


async def handle_health(request):
    return web.Response(text="EGRP Bot is Online!")


async def main():
    if not BOT_TOKEN:
        print("ERROR: Set DISCORD_TOKEN environment variable!")
        return

    app = web.Application()
    app.router.add_route("*", "/", handle_health)
    app.router.add_get("/whitelist", handle_wl_get)
    app.router.add_post("/whitelist", handle_wl_post)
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



# === EGRP_ADMIN_LOG_WATCHER ===
import ftplib
import io
import re
from datetime import datetime, timezone, timedelta

EGRP_ADMIN_LOG_CH = 1583602435648135199
EGRP_FTP_HOST = "eu1.ultra-h.com"
EGRP_FTP_USER = "server812_JOS720"
EGRP_FTP_PASS = "3wkf97vh05"
EGRP_IST = timezone(timedelta(hours=5, minutes=30))
_egrp_watcher_started = False

def _egrp_fetch_admin_lines():
    buf = io.BytesIO()
    with ftplib.FTP(EGRP_FTP_HOST, timeout=10) as ftp:
        ftp.login(EGRP_FTP_USER, EGRP_FTP_PASS)
        for fname in ("scriptfiles/egrp_admin_log.txt", "server_log.txt"):
            try:
                tmp = io.BytesIO()
                ftp.retrbinary(f"RETR {fname}", tmp.write)
                buf.write(tmp.getvalue() + b"\n")
            except Exception:
                pass
    text = buf.getvalue().decode("latin1", errors="ignore")
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if "AdmCmd:" in line or "[ADMCMD]" in line:
            # Remove SA-MP timestamp prefix like [12:34:56]
            clean = re.sub(r"^\[\d{2}:\d{2}:\d{2}\]\s*", "", line)
            out.append(clean)
    return out

def _egrp_build_admin_embed(entry: str):
    low = entry.lower()
    if any(k in low for k in ("ban", "kick", "jail", "prison", "warn", "slap", "freeze", "remove", "delete")):
        color, tag = 0xEF4444, "MODERATION"
    elif any(k in low for k in ("makeadmin", "makeleader", "editfaction", "locker", "fgarage", "give", "set", "money", "cash")):
        color, tag = 0xF59E0B, "MANAGEMENT"
    elif any(k in low for k in ("goto", "gethere", "tp", "spec", "recon", "int", "world", "pos")):
        color, tag = 0x3B82F6, "TELEPORT"
    elif "mysql error" in low:
        color, tag = 0xDC2626, "SYSTEM ALERT"
    else:
        color, tag = 0x10B981, "ADMIN ACTION"

    body = re.sub(r"^AdmCmd:\s*", "", entry).strip()
    now_ist = datetime.now(EGRP_IST).strftime("%d %b %Y • %I:%M:%S %p IST")

    emb = discord.Embed(
        title=f"🛡️ {tag}",
        description=f"```yaml\n{body}\n```",
        color=color,
    )
    emb.set_author(name="EMERALD GRAND ROLEPLAY • ADMIN LOG")
    emb.set_footer(text=f"EGRP Live Audit • {now_ist}")
    return emb

async def _egrp_admin_log_loop():
    await bot.wait_until_ready()
    ch = bot.get_channel(EGRP_ADMIN_LOG_CH)
    if ch is None:
        try:
            ch = await bot.fetch_channel(EGRP_ADMIN_LOG_CH)
        except Exception as e:
            print(f"[EGRP ADMIN LOG] Cannot access channel {EGRP_ADMIN_LOG_CH}: {e}")
            return

    last_lines = None
    while not bot.is_closed():
        try:
            lines = await asyncio.to_thread(_egrp_fetch_admin_lines)
            if last_lines is None:
                last_lines = len(lines)
                print(f"[EGRP ADMIN LOG] Watcher active. Baseline={last_lines} lines.")
            elif len(lines) < last_lines:
                # Log file rotated/restarted
                last_lines = len(lines)
            elif len(lines) > last_lines:
                new_entries = lines[last_lines:]
                last_lines = len(lines)
                for entry in new_entries[-10:]:
                    await ch.send(embed=_egrp_build_admin_embed(entry))
                    await asyncio.sleep(0.5)
        except Exception as e:
            print(f"[EGRP ADMIN LOG] Poll error: {e}")
        await asyncio.sleep(15)

@bot.command(name="testadminlog")
async def _egrp_test_admin_log(ctx):
    ch = bot.get_channel(EGRP_ADMIN_LOG_CH) or await bot.fetch_channel(EGRP_ADMIN_LOG_CH)
    await ch.send(embed=_egrp_build_admin_embed("AdmCmd: Jos Perero has adjusted the locker point of faction ID 2."))
    await ctx.send("✅ Test admin log sent!")

@bot.listen("on_ready")
async def _egrp_start_admin_watcher():
    global _egrp_watcher_started
    if not _egrp_watcher_started:
        _egrp_watcher_started = True
        asyncio.create_task(_egrp_admin_log_loop())
# === END EGRP_ADMIN_LOG_WATCHER ===
