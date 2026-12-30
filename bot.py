import asyncio
import io
import json
import os
import random
import re
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord
from aiohttp import web
from discord.ext import commands, tasks

FICHIER = "data.json"
ROLE_PROPRIO = 1587633134953037824  # whitelist + propriétaire du bot, en permanence
ROLE_ARRIVEE = 1584427007595258048  # donné à chaque arrivant, en permanence
AUTORISES = {365865004429213697}  # avec le propriétaire : peuvent ajouter un bot / changer le lien
PERMS_LOCK = ("send_messages", "send_messages_in_threads", "create_public_threads",
              "create_private_threads", "attach_files")


def charger():
    base = {"staff": {}, "arrivee": {}, "locks": {}, "giveaways": {},
            "protect": {}, "whitelist": {}, "bienvenue": {}}
    if os.path.exists(FICHIER):
        with open(FICHIER, encoding="utf-8") as f:
            base.update(json.load(f))
    return base


data = charger()
DATA_CHANNEL_ID = int(os.environ.get("DATA_CHANNEL_ID", 0))
stockage = {"msg": None, "actif": False, "sale": False}


def sauver():
    with open(FICHIER + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(FICHIER + ".tmp", FICHIER)
    stockage["sale"] = True


def est_proprio(member):
    """Propriétaire du serveur ou porteur du rôle propriétaire du bot."""
    return member.id == member.guild.owner_id or any(r.id == ROLE_PROPRIO for r in member.roles)


def role_proprio(guild, uid):
    membre = guild.get_member(uid)
    return bool(membre and est_proprio(membre))


def est_autorise(member):
    """Propriétaire, rôle propriétaire ou personne whitelistée."""
    return est_proprio(member) or member.id in data["whitelist"].get(str(member.guild.id), [])


def perm(**perms):
    """Comme has_permissions, mais le propriétaire et les whitelistés passent toujours."""
    base = commands.has_permissions(**perms)

    async def predicate(ctx):
        if est_autorise(ctx.author):
            return True
        return await discord.utils.maybe_coroutine(base.predicate, ctx)
    return commands.check(predicate)


def est_staff(member):
    role_id = data["staff"].get(str(member.guild.id))
    return est_autorise(member) or member.guild_permissions.manage_channels or any(r.id == role_id for r in member.roles)


def verifier_role(ctx, role):
    """Empêche de distribuer un rôle dangereux ou impossible à donner."""
    p = role.permissions
    if role.is_default() or role.managed:
        return "Ce rôle ne peut pas être attribué."
    if (p.administrator or p.manage_guild or p.manage_roles or p.manage_channels
            or p.ban_members or p.kick_members or p.manage_webhooks or p.mention_everyone):
        return "Refusé : ce rôle a des permissions dangereuses."
    if role >= ctx.guild.me.top_role:
        return "Mets mon rôle au-dessus de celui-ci."
    if ctx.author != ctx.guild.owner and role >= ctx.author.top_role:
        return "Ce rôle est au-dessus ou égal au tien."
    return None


# ---------- TICKETS ----------
verrou_ticket = asyncio.Lock()


class PanelTicket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Ouvrir un ticket", emoji="🎫", custom_id="ticket:ouvrir")
    async def ouvrir(self, inter: discord.Interaction, button):
        await inter.response.defer(ephemeral=True)
        guild, user = inter.guild, inter.user
        async with verrou_ticket:
            marque = f"ticket:{user.id}"
            existant = discord.utils.get(guild.text_channels, topic=marque)
            if existant:
                return await inter.followup.send(f"Tu as déjà un ticket : {existant.mention}", ephemeral=True)
            categorie = discord.utils.get(guild.categories, name="Tickets")
            if categorie is None:
                categorie = await guild.create_category("Tickets")
            acces = discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                read_message_history=True, attach_files=True)
            perms = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                user: acces,
                guild.me: acces,
            }
            staff = guild.get_role(data["staff"].get(str(guild.id), 0))
            if staff:
                perms[staff] = acces
            salon = await guild.create_text_channel(
                f"ticket-{user.name}", category=categorie, topic=marque, overwrites=perms)
        ping = f"{staff.mention} " if staff else ""
        await salon.send(f"{ping}{user.mention} explique ton problème, le staff arrive.",
                         view=FermerTicket(),
                         allowed_mentions=discord.AllowedMentions(users=True, roles=True, everyone=False))
        await inter.followup.send(f"Ticket créé : {salon.mention}", ephemeral=True)


class FermerTicket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Fermer", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="ticket:fermer")
    async def fermer(self, inter: discord.Interaction, button):
        if inter.channel.topic != f"ticket:{inter.user.id}" and not est_staff(inter.user):
            return await inter.response.send_message("Tu ne peux pas fermer ce ticket.", ephemeral=True)
        await inter.response.send_message("Fermeture dans 5 secondes...")
        await asyncio.sleep(5)
        await inter.channel.delete()


# ---------- GIVEAWAY ----------
class BoutonGiveaway(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Participer", emoji="🎉", style=discord.ButtonStyle.success, custom_id="giveaway:join")
    async def participer(self, inter: discord.Interaction, button):
        g = data["giveaways"].get(str(inter.message.id))
        if not g or g["fini"] or time.time() >= g["fin"]:
            return await inter.response.send_message("Ce giveaway est terminé.", ephemeral=True)
        if inter.user.id in g["participants"]:
            g["participants"].remove(inter.user.id)
            texte = "Participation retirée."
        else:
            g["participants"].append(inter.user.id)
            texte = "Participation enregistrée 🎉"
        sauver()
        await inter.response.send_message(texte, ephemeral=True)


async def tirer(salon, g):
    gagnants = random.sample(g["participants"], min(g["gagnants"], len(g["participants"])))
    if gagnants:
        noms = ", ".join(f"<@{i}>" for i in gagnants)
        await salon.send(f"🎉 Bravo {noms} ! Vous gagnez : **{g['prix']}**",
                         allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False))
    else:
        await salon.send(f"Aucun participant pour **{g['prix']}**.",
                         allowed_mentions=discord.AllowedMentions.none())


# ---------- SAUVEGARDE PERMANENTE (salon Discord privé) ----------
def nouveau_fichier():
    return discord.File(io.BytesIO(json.dumps(data, indent=2).encode()), "data.json")


async def charger_distant():
    if not DATA_CHANNEL_ID:
        print("DATA_CHANNEL_ID absent : la config ne survivra pas aux redémarrages.")
        return
    try:
        salon = await bot.fetch_channel(DATA_CHANNEL_ID)
        async for m in salon.history(limit=100):
            pj = m.attachments[0] if m.attachments else None
            if m.author.id == bot.user.id and pj and pj.filename == "data.json":
                data.update(json.loads(await pj.read()))
                stockage["msg"] = m
                break
        stockage["actif"] = True
    except (discord.HTTPException, ValueError) as e:
        print("Chargement distant impossible, sauvegarde distante désactivée :", e)


async def envoyer_distant():
    salon = bot.get_channel(DATA_CHANNEL_ID) or await bot.fetch_channel(DATA_CHANNEL_ID)
    if stockage["msg"]:
        try:
            stockage["msg"] = await stockage["msg"].edit(attachments=[nouveau_fichier()])
            return
        except discord.NotFound:
            pass
    stockage["msg"] = await salon.send("Sauvegarde de la configuration (ne pas supprimer).",
                                       file=nouveau_fichier())


@tasks.loop(seconds=5)
async def synchroniser():
    if stockage["actif"] and stockage["sale"]:
        stockage["sale"] = False
        try:
            await envoyer_distant()
        except discord.HTTPException as e:
            stockage["sale"] = True
            print("Sauvegarde distante échouée :", e)


# ---------- BOT ----------
class Bot(commands.Bot):
    async def close(self):
        if stockage["actif"] and stockage["sale"]:
            try:
                await envoyer_distant()
            except Exception as e:
                print("Dernière sauvegarde échouée :", e)
        await super().close()

    async def setup_hook(self):
        await charger_distant()
        synchroniser.start()
        for vue in (PanelTicket(), FermerTicket(), BoutonGiveaway()):
            self.add_view(vue)
        verifier_giveaways.start()
        # Petit serveur web demandé par Render
        app = web.Application()
        app.router.add_get("/", lambda request: repondre())
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 10000))).start()


async def repondre():
    return web.Response(text="Bot en ligne")


intents = discord.Intents.default()
intents.members = True
intents.message_content = True
bot = Bot(command_prefix="+", intents=intents, help_command=None,
          status=discord.Status.dnd)


@bot.check
async def role_requis(ctx):
    return ctx.guild is not None and est_autorise(ctx.author)


@tasks.loop(seconds=10)
async def verifier_giveaways():
    for gid, g in list(data["giveaways"].items()):
        if not g["fini"] and time.time() >= g["fin"]:
            salon = bot.get_channel(g["salon"])
            g["fini"] = True
            sauver()
            if salon:
                try:
                    await tirer(salon, g)
                except discord.HTTPException as e:
                    print("Giveaway", gid, e)


@verifier_giveaways.before_loop
async def attendre():
    await bot.wait_until_ready()


@bot.command()
@perm(administrator=True)
async def staff(ctx, role: discord.Role):
    data["staff"][str(ctx.guild.id)] = role.id
    sauver()
    await ctx.send(f"Rôle staff des tickets : **{role.name}**")


@bot.command()
@perm(administrator=True)
async def ticket(ctx):
    embed = discord.Embed(title="Support", description="Clique sur le bouton pour ouvrir un ticket.")
    embed.color = discord.Color.dark_grey()
    if os.path.exists("intelseek.png"):
        embed.set_image(url="attachment://intelseek.png")
        await ctx.send(embed=embed, view=PanelTicket(), file=discord.File("intelseek.png"))
    else:
        await ctx.send(embed=embed, view=PanelTicket())


@bot.command()
@perm(administrator=True)
@commands.bot_has_permissions(manage_channels=True)
async def renew(ctx):
    ancien = ctx.channel
    if not isinstance(ancien, discord.TextChannel):
        return await ctx.send("Uniquement dans un salon textuel.")
    nouveau = await ancien.clone(reason=f"+renew par {ctx.author}")
    try:
        await nouveau.edit(position=ancien.position)
        await ancien.delete()
    except discord.HTTPException:
        await nouveau.delete()
        raise
    if str(ancien.id) in data["locks"]:
        data["locks"][str(nouveau.id)] = data["locks"].pop(str(ancien.id))
        sauver()
    await nouveau.send(f"Salon recréé par {ctx.author.mention}.")


@bot.command()
@perm(manage_channels=True)
@commands.bot_has_permissions(manage_roles=True)
async def lock(ctx):
    salon = ctx.channel
    if str(salon.id) in data["locks"]:
        return await ctx.send("Salon déjà verrouillé.")
    cibles = set(salon.overwrites) | {ctx.guild.default_role, ctx.guild.me}
    avant = {}
    data["locks"][str(salon.id)] = avant
    for cible in cibles:
        if not isinstance(cible, (discord.Role, discord.Member)):
            continue
        ow = salon.overwrites_for(cible)
        avant[str(cible.id)] = {p: getattr(ow, p) for p in PERMS_LOCK}
        sauver()
        valeur = cible == ctx.guild.me
        ow.update(**{p: valeur for p in PERMS_LOCK})
        await salon.set_permissions(cible, overwrite=ow)
    await ctx.send("🔒 Salon verrouillé.")


@bot.command()
@perm(manage_channels=True)
@commands.bot_has_permissions(manage_roles=True)
async def unlock(ctx):
    salon = ctx.channel
    avant = data["locks"].get(str(salon.id))
    if avant is None:
        return await ctx.send("Ce salon n'est pas verrouillé.")
    for cid, valeurs in avant.items():
        cible = ctx.guild.get_role(int(cid)) or ctx.guild.get_member(int(cid))
        if cible:
            ow = salon.overwrites_for(cible)
            ow.update(**valeurs)
            await salon.set_permissions(cible, overwrite=None if ow.is_empty() else ow)
    del data["locks"][str(salon.id)]
    sauver()
    await ctx.send("🔓 Salon déverrouillé.")


@bot.command()
@perm(ban_members=True)
@commands.bot_has_permissions(ban_members=True)
async def ban(ctx, cible: discord.User, *, raison="Aucune raison"):
    membre = ctx.guild.get_member(cible.id)
    if cible in (ctx.author, ctx.guild.me, ctx.guild.owner):
        return await ctx.send("Impossible de bannir cette personne.")
    if membre:
        if ctx.author != ctx.guild.owner and membre.top_role >= ctx.author.top_role:
            return await ctx.send("Son rôle est au-dessus ou égal au tien.")
        if membre.top_role >= ctx.guild.me.top_role:
            return await ctx.send("Son rôle est au-dessus ou égal au mien.")
    await ctx.guild.ban(cible, reason=f"{ctx.author}: {raison}"[:500])
    await ctx.send(f"🔨 {cible} a été banni.")


@bot.command()
@perm(administrator=True)
@commands.bot_has_permissions(manage_roles=True)
@commands.max_concurrency(1, commands.BucketType.guild)
async def roleall(ctx, role: discord.Role):
    erreur = verifier_role(ctx, role)
    if erreur:
        return await ctx.send(erreur)
    await ctx.send("Attribution en cours...")
    ok = rate = 0
    for membre in ctx.guild.members:
        if membre.bot or role in membre.roles:
            continue
        try:
            await membre.add_roles(role)
            ok += 1
        except discord.HTTPException:
            rate += 1
    await ctx.send(f"Terminé : {ok} ajoutés, {rate} échecs.")


@bot.command(aliases=["roledariver"])
@perm(administrator=True)
async def rolearrivee(ctx, role: discord.Role):
    erreur = verifier_role(ctx, role)
    if erreur:
        return await ctx.send(erreur)
    data["arrivee"][str(ctx.guild.id)] = role.id
    sauver()
    await ctx.send(f"Rôle d'arrivée : **{role.name}**")


@bot.event
async def on_member_join(membre):
    ids = {ROLE_ARRIVEE, data["arrivee"].get(str(membre.guild.id), 0)}
    roles = [r for r in (membre.guild.get_role(i) for i in ids) if r]
    if roles and not membre.bot:
        try:
            await membre.add_roles(*roles, reason="Rôle d'arrivée")
        except discord.HTTPException as e:
            print("Rôle d'arrivée :", e)


@bot.command(aliases=["giveway"])
@perm(manage_guild=True)
async def giveaway(ctx, duree: str, gagnants: int, *, prix: str):
    m = re.fullmatch(r"(\d+)([smhj])", duree.lower())
    if not m or not 1 <= gagnants <= 20 or len(prix) > 200:
        return await ctx.send("Exemple : `+giveaway 1h 1 Nitro` (s, m, h, j)")
    secondes = int(m[1]) * {"s": 1, "m": 60, "h": 3600, "j": 86400}[m[2]]
    if not 10 <= secondes <= 60 * 86400:
        return await ctx.send("Durée entre 10s et 60j.")
    fin = int(time.time()) + secondes
    embed = discord.Embed(title=f"🎉 {prix}",
                          description=f"Fin : <t:{fin}:R>\nGagnants : {gagnants}")
    msg = await ctx.send(embed=embed, view=BoutonGiveaway())
    data["giveaways"][str(msg.id)] = {"salon": ctx.channel.id, "fin": fin, "gagnants": gagnants,
                                      "prix": prix, "participants": [], "fini": False}
    sauver()


@bot.command()
@perm(manage_guild=True)
async def reroll(ctx, message_id: str):
    g = data["giveaways"].get(message_id)
    if not g or not g["fini"] or g["salon"] != ctx.channel.id:
        return await ctx.send("Giveaway terminé introuvable dans ce salon.")
    await tirer(ctx.channel, g)


# ---------- PROTECTION ----------
LIEN = re.compile(r"(https?://|www\.|discord\.gg/|discord(app)?\.com/invite/)", re.I)
messages_recents = defaultdict(deque)
actions_recentes = defaultdict(deque)
ACTIONS_DANGEREUSES = (
    discord.AuditLogAction.channel_delete, discord.AuditLogAction.role_delete,
    discord.AuditLogAction.ban, discord.AuditLogAction.kick,
    discord.AuditLogAction.webhook_create,
)


def actif(guild, module):
    return data["protect"].get(str(guild.id), {}).get(module, False)


def trop(file, limite, secondes):
    maintenant = time.monotonic()
    file.append(maintenant)
    while maintenant - file[0] > secondes:
        file.popleft()
    return len(file) >= limite


async def filtrer_lien(message):
    if actif(message.guild, "antilink") and LIEN.search(message.content):
        await message.delete()
        await message.channel.send(f"{message.author.mention} les liens sont interdits.", delete_after=5)
        return True
    return False


def exempte(message):
    return (not message.guild or message.author.bot
            or (isinstance(message.author, discord.Member) and est_autorise(message.author))
            or not isinstance(message.author, discord.Member)
            or message.author.guild_permissions.manage_messages)


@bot.listen("on_message")
async def proteger_message(message):
    if exempte(message):
        return
    if await filtrer_lien(message):
        return
    cle = (message.guild.id, message.author.id)
    if actif(message.guild, "antispam") and trop(messages_recents[cle], 6, 5):
        messages_recents[cle].clear()
        await message.author.timeout(timedelta(minutes=5), reason="Anti-spam")
        await message.channel.send(f"{message.author.mention} mute 5 minutes pour spam.", delete_after=10)


@bot.listen("on_message_edit")
async def proteger_edition(avant, apres):
    if not exempte(apres):
        await filtrer_lien(apres)


@bot.listen("on_audit_log_entry_create")
async def antinuke(entree):
    guild = entree.guild
    if not actif(guild, "antinuke") or entree.action not in ACTIONS_DANGEREUSES:
        return
    uid = entree.user_id
    if (uid in (None, bot.user.id, guild.owner_id) or uid in data["whitelist"].get(str(guild.id), [])
            or role_proprio(guild, uid)):
        return
    if not trop(actions_recentes[(guild.id, uid)], 3, 15):
        return
    actions_recentes[(guild.id, uid)].clear()
    membre = guild.get_member(uid)
    if not membre:
        return
    try:
        if membre.bot:
            await membre.kick(reason="Anti-nuke")
        else:
            roles = [r for r in membre.roles
                     if not r.is_default() and not r.managed and r < guild.me.top_role]
            await membre.remove_roles(*roles, reason="Anti-nuke")
        resultat = "a été neutralisé"
    except discord.HTTPException:
        resultat = "n'a pas pu être neutralisé (rôle trop haut ?)"
    try:
        await guild.owner.send(f"⚠️ Anti-nuke sur {guild.name} : {membre} {resultat}.")
    except (discord.HTTPException, AttributeError):
        print("Anti-nuke :", membre, resultat)


# ---------- CONTRÔLE DU SERVEUR (ajout de bots, lien personnalisé) ----------
async def retirer_roles(guild, uid):
    membre = guild.get_member(uid)
    if not membre or membre.bot:
        return "responsable introuvable ou bot"
    roles = [r for r in membre.roles if not r.is_default() and not r.managed and r < guild.me.top_role]
    try:
        await membre.remove_roles(*roles, reason="Action réservée au propriétaire")
        return f"{len(roles)} rôle(s) retiré(s)"
    except discord.HTTPException:
        return "impossible de retirer ses rôles (rôle trop haut ?)"


async def prevenir_proprio(guild, texte):
    try:
        await guild.owner.send(f"⚠️ {guild.name} : {texte}")
    except (discord.HTTPException, AttributeError):
        print("Alerte :", texte)


@bot.listen("on_audit_log_entry_create")
async def controle_serveur(entree):
    guild = entree.guild
    uid = entree.user_id
    if uid is None or uid == bot.user.id or uid == guild.owner_id or uid in AUTORISES or role_proprio(guild, uid):
        return
    if entree.action == discord.AuditLogAction.bot_add:
        cible = guild.get_member(entree.target.id)
        kick = "bot non trouvé"
        if cible:
            try:
                await cible.kick(reason="Ajout de bot non autorisé")
                kick = "bot expulsé"
            except discord.HTTPException:
                kick = "bot NON expulsé (mon rôle est trop bas ?)"
        sanction = await retirer_roles(guild, uid)
        await prevenir_proprio(guild, f"<@{uid}> a ajouté un bot : {kick} ; {sanction}.")
    elif entree.action == discord.AuditLogAction.guild_update and hasattr(entree.after, "vanity_url_code"):
        sanction = await retirer_roles(guild, uid)
        ancien = getattr(entree.before, "vanity_url_code", None)
        await prevenir_proprio(guild, f"<@{uid}> a modifié le lien personnalisé (avant : {ancien}) ; "
                                      f"{sanction}. Remets le lien à la main.")


@bot.command()
@perm(administrator=True)
async def protect(ctx, module: str, etat: str):
    if not est_proprio(ctx.author) and module.lower() == "antinuke":
        return await ctx.send("Seul le propriétaire peut régler l'anti-nuke.")
    if module.lower() not in ("antispam", "antilink", "antinuke") or etat.lower() not in ("on", "off"):
        return await ctx.send("Exemple : `+protect antispam on`")
    data["protect"].setdefault(str(ctx.guild.id), {})[module.lower()] = etat.lower() == "on"
    sauver()
    await ctx.send(f"{module.lower()} : **{etat.lower()}**")


@bot.command()
async def whitelist(ctx, membre: discord.User):
    if not est_proprio(ctx.author):
        return await ctx.send("Réservé au propriétaire.")
    liste = data["whitelist"].setdefault(str(ctx.guild.id), [])
    if membre.id in liste:
        liste.remove(membre.id)
        texte = "retiré de"
    else:
        liste.append(membre.id)
        texte = "ajouté à"
    sauver()
    await ctx.send(f"{membre} {texte} la whitelist.")


@bot.command()
@perm(manage_messages=True)
async def say(ctx, *, texte: str):
    await ctx.message.delete()
    await ctx.send(texte, allowed_mentions=discord.AllowedMentions.none())


@bot.command()
@perm(manage_messages=True)
async def embed(ctx, *, texte: str):
    """+embed Titre | Message (le titre est facultatif)"""
    titre, separateur, corps = texte.partition("|")
    if not separateur:
        titre, corps = "", texte
    e = discord.Embed(title=titre.strip()[:256] or None, description=corps.strip(),
                      color=discord.Color.blurple())
    await ctx.message.delete()
    await ctx.send(embed=e)


# ---------- BIENVENUE / INVITATIONS ----------
invitations = {}
supprimees = {}
verrou_invite = asyncio.Lock()


async def lire_invitations(guild):
    try:
        return {i.code: (i.uses or 0, i.max_uses or 0, i.inviter) for i in await guild.invites()}
    except discord.HTTPException:
        return None


@bot.listen("on_ready")
async def charger_invitations():
    for guild in bot.guilds:
        actuelles = await lire_invitations(guild)
        if actuelles is not None:
            invitations[guild.id] = actuelles


@bot.listen("on_invite_create")
async def invitation_creee(i):
    invitations.setdefault(i.guild.id, {})[i.code] = (i.uses or 0, i.max_uses or 0, i.inviter)


@bot.listen("on_invite_delete")
async def invitation_supprimee(i):
    supprimees[i.code] = time.monotonic()


async def trouver_invitation(guild):
    async with verrou_invite:
        avant = invitations.get(guild.id)
        apres = await lire_invitations(guild)
        if apres is None:
            return None
        invitations[guild.id] = apres
        if avant is None:
            return None
        for code, (uses, _, auteur) in apres.items():
            if uses > avant.get(code, (0,))[0]:
                return code, auteur
        # Invitation à usage limité, supprimée par sa dernière utilisation
        for code, (uses, maxi, auteur) in avant.items():
            recente = time.monotonic() - supprimees.get(code, time.monotonic()) < 10
            if code not in apres and maxi and uses == maxi - 1 and recente:
                return code, auteur
        return None


@bot.listen("on_member_join")
async def souhaiter_bienvenue(membre):
    trouve = await trouver_invitation(membre.guild)
    salon = membre.guild.get_channel(data["bienvenue"].get(str(membre.guild.id), 0))
    if not salon:
        return
    if trouve:
        code, auteur = trouve
        origine = f"Lien : `discord.gg/{code}`\nInvité par : {auteur.mention if auteur else 'inconnu'}"
    else:
        origine = "Lien : introuvable (lien personnalisé, découverte ou autre)"
    e = discord.Embed(title="👋 Bienvenue !",
                      description=f"{membre.mention} a rejoint **{membre.guild.name}**.\n{origine}\n"
                                  f"Nous sommes {membre.guild.member_count}.",
                      color=discord.Color.blurple())
    e.set_thumbnail(url=membre.display_avatar.url)
    await salon.send(content=membre.mention, embed=e,
                     allowed_mentions=discord.AllowedMentions(users=[membre]))


@bot.command()
@perm(administrator=True)
async def invite(ctx, salon: discord.TextChannel):
    data["bienvenue"][str(ctx.guild.id)] = salon.id
    sauver()
    await ctx.send(f"Messages de bienvenue dans {salon.mention}")


@bot.command()
async def help(ctx):
    e = discord.Embed(title="📖 Commandes du bot", color=discord.Color.blurple())
    sections = {
        "🎫 Tickets": "`+staff @role` rôle staff\n`+ticket` panneau de tickets",
        "🔨 Modération": "`+ban @membre raison`\n`+lock` / `+unlock`\n`+renew` recrée le salon",
        "👥 Rôles": "`+roleall @role` à tout le monde\n`+rolearrivee @role` à l'arrivée",
        "🎉 Giveaway": "`+giveaway 1h 1 prix`\n`+reroll id_message`",
        "👋 Bienvenue": "`+invite #salon`",
        "💬 Messages": "`+say message`\n`+embed Titre | Message`",
        "🛡️ Protection": "`+protect antispam|antilink|antinuke on|off`\n`+whitelist @membre`",
    }
    for nom, valeur in sections.items():
        e.add_field(name=nom, value=valeur, inline=False)
    e.set_footer(text=f"Demandé par {ctx.author.display_name}")
    await ctx.send(embed=e)


@bot.event
async def on_command_error(ctx, erreur):
    if isinstance(erreur, commands.CommandNotFound):
        return
    if isinstance(erreur, commands.MissingPermissions):
        texte = "Tu n'as pas la permission."
    elif isinstance(erreur, commands.BotMissingPermissions):
        texte = "Il me manque une permission."
    elif isinstance(erreur, (commands.UserInputError,)):
        texte = "Commande mal écrite, regarde `+help`."
    elif isinstance(erreur, commands.CheckFailure):
        return  # pas le rôle requis : le bot ignore la commande
    else:
        print("Erreur :", repr(erreur))
        texte = "Une erreur est survenue (voir la console)."
    await ctx.send(texte)


bot.run(os.environ["DISCORD_TOKEN"])
