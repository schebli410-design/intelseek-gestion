import discord
from discord.ext import commands
import json
import os
import re
import time
import datetime
import asyncio
from collections import defaultdict, deque

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ================= CONFIGURATION =================
PREFIX = "+"

# Lecture du token depuis l'environnement (DISCORD_TOKEN ou TOKEN)
TOKEN = os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN") or os.getenv("BOT_TOKEN")

if not TOKEN:
    raise RuntimeError(
        "❌ Token introuvable ! Ajoute une variable d'environnement DISCORD_TOKEN ou TOKEN."
    )

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# IDs whitelist permanents
WL_USERS = {448999584849461270, 1586820332763873460}
WL_ROLES = {1584999722442031134, 1585409634267701318}

# Rôle d'arrivée automatique
AUTO_ROLE_ID = 1584427007595258048

# Logo Datafix
LOGO_FILE = os.path.join(BASE_DIR, "datafix.png")
LOGO_NAME = "datafix.png"

CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

DEFAULT_CONFIG = {
    "wllink_roles": [],
    "wllink_users": [],
    "wlnuke_roles": [],
    "wlnuke_users": [],
    "wleveryone_roles": [],
    "wleveryone_users": [],
    "ghost_channels": [],
    "welcome_channel": None,
    "tickets": {}
}

def load_config():
    if not os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "w") as f:
            json.dump(DEFAULT_CONFIG, f, indent=4)
        return DEFAULT_CONFIG
    with open(CONFIG_FILE, "r") as f:
        return json.load(f)

def save_config(cfg):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=4)

config = load_config()

intents = discord.Intents.all()
bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None)

# Stockages temporaires
snipes = defaultdict(lambda: deque(maxlen=5))
everyone_tracker = defaultdict(list)
nuke_tracker = defaultdict(int)
invites_cache = {}
ticket_counter = 0

# ================= HELPER LOGO DATAFIX =================
def apply_datafix_logo(embed: discord.Embed):
    if os.path.exists(LOGO_FILE):
        embed.set_thumbnail(url=f"attachment://{LOGO_NAME}")

async def send_datafix(destination, content=None, embed=None, **kwargs):
    if embed is not None:
        apply_datafix_logo(embed)
    file = discord.File(LOGO_FILE, filename=LOGO_NAME) if os.path.exists(LOGO_FILE) else None
    if file:
        kwargs["file"] = file
    return await destination.send(content=content, embed=embed, **kwargs)

# ================= UTILITAIRES WL & SÉCURITÉ =================
def is_whitelisted(member: discord.Member, category: str = "all"):
    if member.id in WL_USERS:
        return True
    if any(r.id in WL_ROLES for r in member.roles):
        return True

    if category == "link":
        if member.id in config["wllink_users"]: return True
        if any(r.id in config["wllink_roles"] for r in member.roles): return True
    elif category == "nuke":
        if member.id in config["wlnuke_users"]: return True
        if any(r.id in config["wlnuke_roles"] for r in member.roles): return True
    elif category == "everyone":
        if member.id in config["wleveryone_users"]: return True
        if any(r.id in config["wleveryone_roles"] for r in member.roles): return True
    return False

async def derank(member: discord.Member, reason: str):
    try:
        roles_to_remove = [
            r for r in member.roles
            if r != member.guild.default_role and r < member.guild.me.top_role and r.is_assignable()
        ]
        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason=reason)
    except Exception as e:
        print(f"Erreur derank: {e}")

# ================= EVENTS SECURITE (TOUJOURS ACTIFS) =================
@bot.event
async def on_ready():
    print(f"Bot connecté en tant que {bot.user}")
    for guild in bot.guilds:
        try:
            invites_cache[guild.id] = await guild.invites()
        except:
            invites_cache[guild.id] = []

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    member = message.author

    # 1. ANTI-EVERYONE (max 2 fois / 5 min sinon derank)
    if ("@everyone" in message.content or "@here" in message.content) and not is_whitelisted(member, "everyone"):
        now = time.time()
        everyone_tracker[member.id] = [t for t in everyone_tracker[member.id] if now - t < 300]
        everyone_tracker[member.id].append(now)
        if len(everyone_tracker[member.id]) > 2:
            await message.delete()
            await derank(member, "Anti-Everyone: plus de 2 ping en 5 minutes")
            try:
                await message.channel.send(f"⚠️ {member.mention} a été derank pour spam de @everyone/@here.", delete_after=5)
            except:
                pass
            return

    # 2. ANTI-LINK (toujours actif sauf WL)
    if not is_whitelisted(member, "link"):
        if re.search(r"(https?://|www\.|discord\.gg/)", message.content, re.IGNORECASE):
            try:
                await message.delete()
                await message.channel.send(f"🚫 {member.mention}, les liens ne sont pas autorisés ici.", delete_after=3)
            except:
                pass
            return

    await bot.process_commands(message)

@bot.event
async def on_guild_channel_delete(channel):
    guild = channel.guild
    await asyncio.sleep(1)
    try:
        async for entry in guild.audit_logs(limit=3, action=discord.AuditLogAction.channel_delete):
            if entry.target.id == channel.id and entry.user and not entry.user.bot:
                user = guild.get_member(entry.user.id)
                if user and not is_whitelisted(user, "nuke"):
                    nuke_tracker[user.id] += 1
                    if nuke_tracker[user.id] >= 2:
                        await derank(user, "Anti-Nuke: suppression de salons")
                        nuke_tracker[user.id] = 0
                break
    except Exception as e:
        print(f"Erreur anti-nuke: {e}")

# ================= SNIPE & GHOST =================
@bot.event
async def on_message_delete(message):
    if message.author.bot or not message.guild:
        return
    snipes[message.channel.id].appendleft({
        "author": str(message.author),
        "avatar": message.author.display_avatar.url,
        "content": message.content,
        "time": datetime.datetime.now().strftime("%H:%M:%S")
    })

    if message.mentions or "@everyone" in message.content or "@here" in message.content:
        if config["ghost_channels"]:
            mentions_str = " ".join([m.mention for m in message.mentions])
            if "@everyone" in message.content: mentions_str += " @everyone"
            if "@here" in message.content: mentions_str += " @here"
            embed = discord.Embed(
                title="👻 Ghost Ping détecté",
                description=f"**Auteur :** {message.author.mention} (`{message.author}`)\n**Salon :** {message.channel.mention}\n**Message :** {message.content[:500] or '*(Embed/Media)*'}\n**Cible(s) :** {mentions_str}",
                color=discord.Color.red(),
                timestamp=datetime.datetime.now()
            )
            for cid in config["ghost_channels"]:
                ch = bot.get_channel(cid)
                if ch:
                    try:
                        await send_datafix(ch, content=mentions_str, embed=embed)
                    except:
                        pass

# ================= BIENVENUE + INVITE + AUTOROLE =================
@bot.event
async def on_invite_create(invite):
    if invite.guild.id not in invites_cache:
        invites_cache[invite.guild.id] = []
    invites_cache[invite.guild.id].append(invite)

@bot.event
async def on_member_join(member):
    guild = member.guild

    auto_role = guild.get_role(AUTO_ROLE_ID)
    if auto_role:
        try:
            await member.add_roles(auto_role, reason="Rôle d'arrivée automatique")
        except Exception as e:
            print(f"Impossible d'ajouter le rôle d'arrivée: {e}")

    inviter = None
    try:
        current_invites = await guild.invites()
        old_invites = invites_cache.get(guild.id, [])
        old_map = {inv.code: inv.uses for inv in old_invites}
        for inv in current_invites:
            if inv.uses > old_map.get(inv.code, 0):
                inviter = inv.inviter
                break
        invites_cache[guild.id] = current_invites
    except Exception as e:
        print(f"Erreur invite: {e}")

    wc_id = config.get("welcome_channel")
    if wc_id:
        wc = guild.get_channel(wc_id)
        if wc:
            embed = discord.Embed(
                title="👋 Bienvenue !",
                description=f"Bienvenue à {member.mention} sur le serveur !\n\n**Invité par :** {inviter.mention if inviter else 'Inconnu / Vanity'}",
                color=discord.Color.blurple(),
                timestamp=datetime.datetime.now()
            )
            if inviter:
                embed.set_footer(text=f"Inviteur : {inviter}", icon_url=inviter.display_avatar.url)
            else:
                embed.set_footer(text="Inviteur inconnu")
            await send_datafix(wc, embed=embed)

# ================= COMMANDES =================
@bot.command()
@commands.has_permissions(administrator=True)
async def help(ctx):
    embed = discord.Embed(title="📜 Liste des commandes", color=discord.Color.blurple())
    embed.add_field(
        name="Général & Utils",
        value="`+help` - Affiche l'aide\n`+snipe` - Voir le dernier message supprimé\n`+renew` - Recrée le salon actuel\n`+roleall @role` - Donne le rôle à tout le monde",
        inline=False
    )
    embed.add_field(
        name="Panels & Messages",
        value="`+ticket` - Envoie le panel de tickets\n`+embed` - Crée un panel de configuration d'embed\n`+invite` - Définit le salon de bienvenue",
        inline=False
    )
    embed.add_field(
        name="Giveaway & Ghost",
        value="`+giveway` - Ouvre le panel de configuration de giveaway\n`+ghost #salon1 #salon2` - Configure les salons de ghost ping",
        inline=False
    )
    embed.add_field(
        name="Whitelist (Admin)",
        value="`+wllink @role/@membre` - WL anti-lien\n`+wlnuke @role/@membre` - WL anti-nuke\n`+wleveryone @role/@membre` - WL anti-everyone",
        inline=False
    )
    await send_datafix(ctx, embed=embed)

@bot.command()
@commands.has_permissions(administrator=True)
async def roleall(ctx, role: discord.Role):
    if role >= ctx.guild.me.top_role:
        return await ctx.send("❌ Ce rôle est supérieur au mien.")
    msg = await ctx.send(f"⏳ Attribution du rôle {role.mention} à tous les membres...")
    count = 0
    for member in ctx.guild.members:
        if not member.bot and role not in member.roles:
            try:
                await member.add_roles(role)
                count += 1
            except:
                pass
    await msg.edit(content=f"✅ Rôle {role.mention} ajouté à **{count}** membres.")

@bot.command()
async def snipe(ctx):
    if not snipes[ctx.channel.id]:
        return await ctx.send("Aucun message supprimé récemment dans ce salon.")
    embed = discord.Embed(title="🔎 Snipe", color=discord.Color.dark_grey())
    for i, s in enumerate(snipes[ctx.channel.id], 1):
        embed.add_field(name=f"{i}. {s['author']} ({s['time']})", value=s["content"] or "*[Vide/Media]*", inline=False)
    await send_datafix(ctx, embed=embed)

@bot.command()
@commands.has_permissions(manage_channels=True)
async def renew(ctx):
    ch = ctx.channel
    pos = ch.position
    new_ch = await ch.clone(reason="Renew salon")
    await new_ch.edit(position=pos)
    await ch.delete()
    await new_ch.send("✅ Salon recréé avec succès.")

@bot.command()
@commands.has_permissions(administrator=True)
async def invite(ctx):
    config["welcome_channel"] = ctx.channel.id
    save_config(config)
    await ctx.send("✅ Ce salon a été défini comme salon de bienvenue (avec système d'inviteur).")

@bot.command()
@commands.has_permissions(administrator=True)
async def ghost(ctx, *channels: discord.TextChannel):
    if not channels:
        return await ctx.send("❌ Mentionne au moins un salon : `+ghost #salon1 #salon2`")
    config["ghost_channels"] = [c.id for c in channels]
    save_config(config)
    await ctx.send(f"✅ Ghost-ping activé sur : {', '.join([c.mention for c in channels])}")

def parse_target(ctx, target_str):
    if target_str.startswith("<@&") and target_str.endswith(">"):
        return "role", int(target_str[3:-1])
    if target_str.startswith("<@") and target_str.endswith(">"):
        return "user", int(target_str[2:-1].replace("!", ""))
    if target_str.isdigit():
        return "user", int(target_str)
    return None, None

@bot.command()
@commands.has_permissions(administrator=True)
async def wllink(ctx, target: str):
    ttype, tid = parse_target(ctx, target)
    if ttype == "role" and tid not in config["wllink_roles"]: config["wllink_roles"].append(tid)
    elif ttype == "user" and tid not in config["wllink_users"]: config["wllink_users"].append(tid)
    save_config(config)
    await ctx.send(f"✅ Whitelist lien ajoutée pour {target}.")

@bot.command()
@commands.has_permissions(administrator=True)
async def wlnuke(ctx, target: str):
    ttype, tid = parse_target(ctx, target)
    if ttype == "role" and tid not in config["wlnuke_roles"]: config["wlnuke_roles"].append(tid)
    elif ttype == "user" and tid not in config["wlnuke_users"]: config["wlnuke_users"].append(tid)
    save_config(config)
    await ctx.send(f"✅ Whitelist anti-nuke ajoutée pour {target}.")

@bot.command()
@commands.has_permissions(administrator=True)
async def wleveryone(ctx, target: str):
    ttype, tid = parse_target(ctx, target)
    if ttype == "role" and tid not in config["wleveryone_roles"]: config["wleveryone_roles"].append(tid)
    elif ttype == "user" and tid not in config["wleveryone_users"]: config["wleveryone_users"].append(tid)
    save_config(config)
    await ctx.send(f"✅ Whitelist anti-everyone ajoutée pour {target}.")

# ================= PANEL TICKET (+ticket) =================
class TicketSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label="General Support",
                description="Veuillez nous contacter pour toute question ou préoccupation concernant un membre de notre personnel, une expérience négative...",
                emoji="🌍",
                value="general"
            ),
            discord.SelectOption(
                label="Collaboration",
                description="Contactez-nous si vous souhaitez former un partenariat avec notre serveur.",
                emoji="🔗",
                value="collab"
            ),
            discord.SelectOption(
                label="Bug or else",
                description="Contactez-nous si vous rencontrez un bug avec l'un de nos services, ou pour toute autre demande.",
                emoji="🔑",
                value="bug"
            ),
            discord.SelectOption(
                label="Cancel",
                description="Annuler la sélection",
                emoji="🏠",
                value="cancel"
            )
        ]
        super().__init__(placeholder="Contact Us", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        val = self.values[0]
        if val == "cancel":
            return await interaction.response.send_message("Sélection annulée.", ephemeral=True)

        guild = interaction.guild
        user = interaction.user
        global ticket_counter
        ticket_counter += 1

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            user: discord.PermissionOverwrite(read_messages=True, send_messages=True),
            guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True)
        }
        ch = await guild.create_text_channel(name=f"ticket-{user.name}-{ticket_counter}", overwrites=overwrites)
        config["tickets"][str(ch.id)] = user.id
        save_config(config)

        labels = {"general": "General Support", "collab": "Collaboration", "bug": "Bug or else"}
        embed = discord.Embed(
            title=f"Ticket - {labels[val]}",
            description=f"Bonjour {user.mention}, votre ticket a été ouvert. Un membre du staff va vous répondre rapidement.\n\nPour fermer ce ticket, un staff peut réagir avec 🔒.",
            color=discord.Color.blurple()
        )
        msg = await send_datafix(ch, content=f"{user.mention}", embed=embed)
        await msg.add_reaction("🔒")
        await interaction.response.send_message(f"✅ Ticket créé : {ch.mention}", ephemeral=True)

class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketSelect())

@bot.command()
@commands.has_permissions(administrator=True)
async def ticket(ctx):
    embed = discord.Embed(
        title="xFind - Support",
        description=(
            "To create a ticket, select one of those options.\n\n"
            "🔇 | General Support.\n"
            "🔗 | Collaboration.\n"
            "🔑 | Bugs or else."
        ),
        color=discord.Color.from_rgb(43, 45, 49)
    )
    await send_datafix(ctx, embed=embed, view=TicketView())

@bot.event
async def on_raw_reaction_add(payload):
    if payload.user_id == bot.user.id: return
    if str(payload.emoji) == "🔒":
        ch = bot.get_channel(payload.channel_id)
        if ch and str(ch.id) in config["tickets"]:
            member = ch.guild.get_member(payload.user_id)
            if member and (member.guild_permissions.manage_channels or member.id in WL_USERS):
                await ch.delete()

# ================= PANEL GIVEAWAY (+giveway) =================
class GiveawayModal(discord.ui.Modal, title="Configurer le Giveaway"):
    def __init__(self, channel: discord.TextChannel):
        super().__init__()
        self.channel = channel
        self.prix = discord.ui.TextInput(label="Prix / Description", placeholder="Ex: Nitro 1 mois...", required=True)
        self.duree = discord.ui.TextInput(label="Durée (ex: 1h, 30m, 1j)", placeholder="1h", required=True)
        self.add_item(self.prix)
        self.add_item(self.duree)

    async def on_submit(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="🎉 GIVEAWAY 🎉",
            description=f"**Prix :** {self.prix.value}\n**Durée :** {self.duree.value}\n\nRéagissez avec 🎉 pour participer !",
            color=discord.Color.gold(),
            timestamp=datetime.datetime.now()
        )
        embed.set_footer(text=f"Organisé par {interaction.user}")
        msg = await send_datafix(self.channel, embed=embed)
        await msg.add_reaction("🎉")
        await interaction.response.send_message(f"✅ Giveaway envoyé dans {self.channel.mention} !", ephemeral=True)

class GiveawayConfigView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.selected_channel = None

    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Choisissez le salon du giveaway", channel_types=[discord.ChannelType.text])
    async def select_channel(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        self.selected_channel = select.values[0].resolve()
        await interaction.response.defer()

    @discord.ui.button(label="Configurer Prix & Durée", style=discord.ButtonStyle.green, emoji="🎉")
    async def config_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.selected_channel:
            return await interaction.response.send_message("❌ Sélectionne d'abord un salon.", ephemeral=True)
        await interaction.response.send_modal(GiveawayModal(self.selected_channel))

@bot.command()
@commands.has_permissions(administrator=True)
async def giveway(ctx):
    embed = discord.Embed(
        title="⚙️ Configuration Giveaway",
        description="Sélectionnez le salon ci-dessous puis cliquez sur le bouton pour définir le prix et la durée.",
        color=discord.Color.blurple()
    )
    await send_datafix(ctx, embed=embed, view=GiveawayConfigView())

# ================= PANEL EMBED (+embed) =================
class EmbedModal(discord.ui.Modal, title="Créer un Embed"):
    titre = discord.ui.TextInput(label="Titre", required=False)
    description = discord.ui.TextInput(label="Description", style=discord.TextStyle.paragraph, required=False)
    lien = discord.ui.TextInput(label="Lien (URL globale)", required=False)
    image = discord.ui.TextInput(label="Image (URL)", required=False)
    couleur = discord.ui.TextInput(label="Couleur (HEX ex: #2b2d31)", default="#2b2d31", required=False)

    async def on_submit(self, interaction: discord.Interaction):
        color = discord.Color.from_rgb(43, 45, 49)
        if self.couleur.value:
            try:
                color = discord.Color.from_str(self.couleur.value)
            except:
                pass
        embed = discord.Embed(
            title=self.titre.value or None,
            description=self.description.value or None,
            url=self.lien.value or None,
            color=color
        )
        if self.image.value:
            embed.set_image(url=self.image.value)
        await send_datafix(interaction.channel, embed=embed)
        await interaction.response.send_message("✅ Embed envoyé !", ephemeral=True)

class EmbedPanelView(discord.ui.View):
    @discord.ui.button(label="Configurer l'embed", style=discord.ButtonStyle.blurple, emoji="✏️")
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(EmbedModal())

@bot.command()
@commands.has_permissions(administrator=True)
async def embed(ctx):
    embed = discord.Embed(
        title="Paramètres Embed (Neutre)",
        description="Cliquez sur le bouton ci-dessous pour ouvrir le panneau de configuration de votre embed.",
        color=discord.Color.from_rgb(43, 45, 49)
    )
    await send_datafix(ctx, embed=embed, view=EmbedPanelView())

# ================= LANCEMENT =================
bot.run(TOKEN)
