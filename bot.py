import asyncio
import json
import os
import re
import time
import traceback
from pathlib import Path
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands


TOKEN = os.environ.get("DISCORD_TOKEN")
GUILD_ID_RAW = os.environ.get("DISCORD_GUILD_ID")
SUPPORT_ROLE_ID_RAW = os.environ.get("DISCORD_SUPPORT_ROLE_ID")
TICKET_CATEGORY_ID_RAW = os.environ.get("DISCORD_TICKET_CATEGORY_ID")
CONFIG_PATH = Path(__file__).with_name("config.json")
MEMBER_ROLE_NAME = "member"
INVITER_ROLE_NAME = "inviter"
INVITER_THRESHOLD = 5
INVITE_STATE_PATH = Path(__file__).with_name("invite_tracking.json")

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN non è configurato nei Secrets.")
if not GUILD_ID_RAW:
    raise RuntimeError("DISCORD_GUILD_ID non è configurato.")

GUILD_ID = int(GUILD_ID_RAW)
SUPPORT_ROLE_ID = int(SUPPORT_ROLE_ID_RAW) if SUPPORT_ROLE_ID_RAW else None
TICKET_CATEGORY_ID = int(TICKET_CATEGORY_ID_RAW) if TICKET_CATEGORY_ID_RAW else None
GUILD_OBJECT = discord.Object(id=GUILD_ID)

MAIN_TICKET_TYPES = {
    "boost": ("Boost", "Richiesta relativa a un servizio di boost."),
    "matcherino": ("Matcherino", "Richiesta relativa a Matcherino o a un prodotto collegato."),
    "sell_account": (
        "Accounts",
        "Open a private ticket to sell a Brawl Stars account.",
    ),
}

BOOST_TYPES = {
    "p2": ("P2", "Boost Prestigio 2"),
    "p3": ("P3", "Boost Prestigio 3"),
    "ranked": ("Ranked", "Boost Ranked"),
}

DEFAULT_TICKET_EMOJIS = {
    "boost": "🚀",
    "matcherino": "🎯",
    "sell_account": "🛒",
    "p2": "⚡",
    "p3": "🔥",
    "ranked": "🏆",
}

TICKET_CATEGORY_NAMES = {"ticket", "tickets"}
DECORATION_BRANCHES = {"╭", "│", "╰", "├", "└", "┌", "┐", "┘"}
SELLING_TIER_EMOJIS = {
    "tier a": "🅰️",
    "tier b": "🅱️",
}


def undecorated_name(name: str) -> str:
    name = name.strip()
    for opening, closing in (("「", "」"), ("『", "』"), ("【", "】")):
        if name.startswith(opening) and closing in name:
            return name.split(closing, 1)[1].lstrip(" ・│┃|").strip()

    parts = [part.strip() for part in name.split("・")]
    if len(parts) >= 2 and parts[0] in DECORATION_BRANCHES:
        return parts[-1].strip()
    return name


def is_ticket_category_name(name: str) -> bool:
    return undecorated_name(name).casefold() in TICKET_CATEGORY_NAMES


def load_bot_config() -> dict:
    if not CONFIG_PATH.exists():
        return {
            "ticket_emojis": DEFAULT_TICKET_EMOJIS.copy(),
            "panel_message_id": None,
            "panel_channel_id": None,
        }

    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as config_file:
            raw_config = json.load(config_file)
    except (OSError, json.JSONDecodeError) as error:
        print(f"Configurazione non leggibile, uso i valori predefiniti: {error!r}")
        return {
            "ticket_emojis": DEFAULT_TICKET_EMOJIS.copy(),
            "panel_message_id": None,
            "panel_channel_id": None,
        }

    configured_emojis = raw_config.get("ticket_emojis", {})
    emojis = {
        key: configured_emojis.get(key, default)
        for key, default in DEFAULT_TICKET_EMOJIS.items()
    }
    return {
        "ticket_emojis": emojis,
        "panel_message_id": raw_config.get("panel_message_id"),
        "panel_channel_id": raw_config.get("panel_channel_id"),
    }


BOT_CONFIG = load_bot_config()
TICKET_EMOJIS = BOT_CONFIG["ticket_emojis"]


def load_invite_state() -> dict:
    default_state = {
        "invite_uses": {},
        "invited_by": {},
        "auto_assigned_inviter_roles": [],
        "historically_qualified_inviter_ids": [],
    }
    if not INVITE_STATE_PATH.exists():
        return default_state

    try:
        with INVITE_STATE_PATH.open("r", encoding="utf-8") as state_file:
            raw_state = json.load(state_file)
    except (OSError, json.JSONDecodeError) as error:
        print(f"Stato inviti non leggibile, riparto senza dati precedenti: {error!r}")
        return default_state

    return {
        "invite_uses": raw_state.get("invite_uses", {}),
        "invited_by": raw_state.get("invited_by", {}),
        "auto_assigned_inviter_roles": raw_state.get(
            "auto_assigned_inviter_roles",
            [],
        ),
        "historically_qualified_inviter_ids": raw_state.get(
            "historically_qualified_inviter_ids",
            [],
        ),
    }


INVITE_STATE = load_invite_state()
INVITE_LOCK = asyncio.Lock()
INVITE_CACHE_READY = False
STYLE_TASKS: set[asyncio.Task] = set()


def retain_style_task(task: asyncio.Task) -> None:
    STYLE_TASKS.add(task)

    def on_done(completed_task: asyncio.Task) -> None:
        STYLE_TASKS.discard(completed_task)
        if completed_task.cancelled():
            return
        error = completed_task.exception()
        if error is not None:
            print(f"Errore imprevisto nello stile Selling Accounts: {error!r}")
            traceback.print_exception(error)

    task.add_done_callback(on_done)


def save_bot_config() -> None:
    BOT_CONFIG["ticket_emojis"] = TICKET_EMOJIS
    with CONFIG_PATH.open("w", encoding="utf-8") as config_file:
        json.dump(BOT_CONFIG, config_file, ensure_ascii=False, indent=2)


def save_invite_state() -> None:
    try:
        with INVITE_STATE_PATH.open("w", encoding="utf-8") as state_file:
            json.dump(INVITE_STATE, state_file, ensure_ascii=False, indent=2)
    except OSError as error:
        print(f"Impossibile salvare lo stato degli inviti: {error!r}")


async def fetch_invite_snapshot(guild: discord.Guild) -> Optional[dict[str, dict]]:
    try:
        invites = await guild.invites()
    except (discord.Forbidden, discord.HTTPException) as error:
        print(
            f"Impossibile leggere gli inviti di {guild.name}: {error!r}. "
            "Serve il permesso Gestisci server."
        )
        return None

    return {
        invite.code: {
            "uses": invite.uses or 0,
            "inviter_id": invite.inviter.id if invite.inviter else None,
        }
        for invite in invites
    }


def active_invite_count(inviter_id: int) -> int:
    return sum(
        1
        for invited_id, stored_inviter_id in INVITE_STATE["invited_by"].items()
        if int(stored_inviter_id) == inviter_id
        and not (
            isinstance(invited_id, str)
            and invited_id.startswith("bot:")
        )
    )


def find_role(guild: discord.Guild, role_name: str) -> Optional[discord.Role]:
    return discord.utils.find(
        lambda role: role.name.casefold() == role_name.casefold(),
        guild.roles,
    )


async def update_inviter_role(
    guild: discord.Guild,
    inviter_id: Optional[int],
) -> None:
    if inviter_id is None:
        return

    inviter = guild.get_member(inviter_id)
    role = find_role(guild, INVITER_ROLE_NAME)
    if inviter is None or inviter.bot or role is None:
        if role is None:
            print(
                f"Ruolo {INVITER_ROLE_NAME!r} non trovato nel server "
                f"{guild.name!r}; nessun ruolo assegnato."
            )
        return

    bot_member = guild.me
    if bot_member is None or role >= bot_member.top_role:
        print(
            f"Impossibile gestire il ruolo {role.name!r}: deve stare sotto "
            "il ruolo più alto del bot."
        )
        return

    count = active_invite_count(inviter_id)
    auto_assigned_ids = {
        int(member_id)
        for member_id in INVITE_STATE["auto_assigned_inviter_roles"]
    }
    historically_qualified_ids = {
        int(member_id)
        for member_id in INVITE_STATE["historically_qualified_inviter_ids"]
    }

    try:
        if (
            (
                count >= INVITER_THRESHOLD
                or inviter_id in historically_qualified_ids
            )
            and role not in inviter.roles
        ):
            await inviter.add_roles(
                role,
                reason=(
                    (
                        "Soglia storica di inviti raggiunta"
                        if inviter_id in historically_qualified_ids
                        else f"{count} membri attivi invitati; soglia automatica "
                        f"di {INVITER_THRESHOLD}"
                    )
                ),
            )
            if inviter_id not in historically_qualified_ids:
                auto_assigned_ids.add(inviter_id)
            print(
                f"Ruolo {role.name!r} assegnato a {inviter} "
                f"({count} invitati attivi o soglia storica raggiunta)."
            )
        elif (
            count < INVITER_THRESHOLD
            and inviter_id in auto_assigned_ids
            and inviter_id not in historically_qualified_ids
            and role in inviter.roles
        ):
            await inviter.remove_roles(
                role,
                reason=(
                    f"Conteggio inviti attivi sceso a {count}; "
                    f"soglia automatica di {INVITER_THRESHOLD}"
                ),
            )
            auto_assigned_ids.discard(inviter_id)
            print(
                f"Ruolo {role.name!r} rimosso da {inviter}: "
                f"{count} invitati attivi."
            )
    except (discord.Forbidden, discord.HTTPException) as error:
        print(f"Impossibile aggiornare il ruolo inviter per {inviter}: {error!r}")

    INVITE_STATE["auto_assigned_inviter_roles"] = sorted(auto_assigned_ids)
    save_invite_state()


async def assign_historical_inviter_roles(
    guild: discord.Guild,
    snapshot: dict[str, dict],
) -> None:
    totals_by_inviter: dict[int, int] = {}
    for invite_data in snapshot.values():
        inviter_id = invite_data.get("inviter_id")
        if inviter_id is None:
            continue
        inviter_id = int(inviter_id)
        totals_by_inviter[inviter_id] = totals_by_inviter.get(inviter_id, 0) + int(
            invite_data.get("uses", 0)
        )

    qualified_ids = {
        inviter_id
        for inviter_id, total in totals_by_inviter.items()
        if total >= INVITER_THRESHOLD
    }
    stored_qualified_ids = {
        int(inviter_id)
        for inviter_id in INVITE_STATE["historically_qualified_inviter_ids"]
    }
    all_qualified_ids = stored_qualified_ids | qualified_ids
    INVITE_STATE["historically_qualified_inviter_ids"] = sorted(all_qualified_ids)

    for inviter_id in qualified_ids:
        await update_inviter_role(guild, inviter_id)


async def initialize_invite_tracking(guild: discord.Guild) -> None:
    global INVITE_CACHE_READY
    snapshot = await fetch_invite_snapshot(guild)
    if snapshot is None:
        return

    INVITE_STATE["invite_uses"] = snapshot
    save_invite_state()
    INVITE_CACHE_READY = True
    await assign_historical_inviter_roles(guild, snapshot)
    print(f"Tracciamento inviti attivo per {guild.name}: {len(snapshot)} inviti letti.")


async def process_member_join_for_invites(member: discord.Member) -> None:
    global INVITE_CACHE_READY
    if member.guild.id != GUILD_ID:
        return

    async with INVITE_LOCK:
        snapshot = await fetch_invite_snapshot(member.guild)
        if snapshot is None:
            return

        previous_snapshot = INVITE_STATE.get("invite_uses", {})
        INVITE_STATE["invite_uses"] = snapshot

        if not INVITE_CACHE_READY:
            INVITE_CACHE_READY = True
            save_invite_state()
            return

        changed_invites = [
            (code, data)
            for code, data in snapshot.items()
            if data.get("inviter_id")
            and int(data.get("uses", 0)) > int(
                previous_snapshot.get(code, {}).get("uses", 0)
            )
        ]
        changed_invites.sort(
            key=lambda entry: (
                int(entry[1].get("uses", 0))
                - int(previous_snapshot.get(entry[0], {}).get("uses", 0))
            ),
            reverse=True,
        )
        inviter_id = (
            int(changed_invites[0][1]["inviter_id"])
            if changed_invites
            else None
        )

        if not member.bot and inviter_id is not None:
            INVITE_STATE["invited_by"][str(member.id)] = inviter_id
            print(
                f"{member} è entrato tramite l'invito di "
                f"{member.guild.get_member(inviter_id) or inviter_id}."
            )
            await update_inviter_role(member.guild, inviter_id)
        elif member.bot:
            print(f"{member} escluso dal conteggio perché è un bot.")
        else:
            print(f"Invitante non identificato per {member}.")

        save_invite_state()


async def process_member_remove_for_invites(member: discord.Member) -> None:
    if member.guild.id != GUILD_ID or member.bot:
        return

    async with INVITE_LOCK:
        inviter_id = INVITE_STATE["invited_by"].pop(str(member.id), None)
        if inviter_id is not None:
            await update_inviter_role(member.guild, int(inviter_id))
            save_invite_state()


def ticket_label(ticket_type: str) -> str:
    if ticket_type in MAIN_TICKET_TYPES:
        text, _ = MAIN_TICKET_TYPES[ticket_type]
    else:
        text, _ = BOOST_TYPES[ticket_type]
    return f"{TICKET_EMOJIS[ticket_type]} {text}"


def ticket_owner_id(channel: discord.TextChannel) -> Optional[int]:
    if not channel.topic:
        return None
    match = re.search(r"ticket-owner:(\d+)", channel.topic)
    return int(match.group(1)) if match else None


def is_ticket(channel: discord.abc.GuildChannel) -> bool:
    return isinstance(channel, discord.TextChannel) and bool(ticket_owner_id(channel))


def has_ticket_access(interaction: discord.Interaction, channel: discord.TextChannel) -> bool:
    owner_id = ticket_owner_id(channel)
    if owner_id == interaction.user.id:
        return True
    if interaction.user.guild_permissions.manage_channels or interaction.user.guild_permissions.administrator:
        return True
    return SUPPORT_ROLE_ID is not None and any(role.id == SUPPORT_ROLE_ID for role in interaction.user.roles)


async def get_ticket_category(guild: discord.Guild) -> discord.CategoryChannel:
    if TICKET_CATEGORY_ID:
        configured = guild.get_channel(TICKET_CATEGORY_ID)
        if isinstance(configured, discord.CategoryChannel):
            return configured

    for category in guild.categories:
        if is_ticket_category_name(category.name):
            return category

    return await guild.create_category(
        "Tickets",
        reason="Creazione automatica della categoria ticket",
    )


def ticket_content(
    ticket_type: str,
) -> tuple[str, str]:
    if ticket_type in MAIN_TICKET_TYPES:
        return ticket_label(ticket_type), MAIN_TICKET_TYPES[ticket_type][1]

    boost_type = ticket_type.removeprefix("boost-")
    if boost_type not in BOOST_TYPES:
        return "Ticket", "Richiesta generica."
    return ticket_label(boost_type), BOOST_TYPES[boost_type][1]


async def create_ticket_channel(
    guild: discord.Guild,
    user: discord.Member,
    ticket_type: str,
    details: Optional[dict[str, str]] = None,
) -> discord.TextChannel:
    existing = next(
        (
            channel
            for channel in guild.text_channels
            if ticket_owner_id(channel) == user.id and not channel.name.startswith("closed-")
        ),
        None,
    )
    if existing:
        return existing

    category = await get_ticket_category(guild)
    safe_name = re.sub(r"[^a-z0-9-]+", "-", user.display_name.casefold()).strip("-")[:24]
    safe_name = safe_name or "utente"
    ticket_slug = ticket_type.replace("_", "-")
    channel_name = f"ticket-{ticket_slug}-{safe_name}"[:90]

    if discord.utils.get(guild.text_channels, name=channel_name):
        channel_name = f"{channel_name}-{str(user.id)[-4:]}"

    bot_member = guild.me
    if bot_member is None:
        raise RuntimeError("Il bot non è ancora disponibile nel server.")

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
        ),
        bot_member: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
            manage_messages=True,
        ),
    }

    if SUPPORT_ROLE_ID:
        support_role = guild.get_role(SUPPORT_ROLE_ID)
        if support_role:
            overwrites[support_role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True,
            )

    title, description = ticket_content(ticket_type)
    channel = await guild.create_text_channel(
        name=channel_name,
        category=category,
        overwrites=overwrites,
        topic=f"ticket-owner:{user.id};ticket-type:{ticket_type}",
        reason=f"Ticket aperto da {user} ({title})",
    )

    embed = discord.Embed(
        title=f"Ticket: {title}",
        description=(
            f"Ciao {user.mention}, grazie per aver aperto un ticket.\n\n"
            f"Hai aperto una richiesta per **{description}**.\n"
            "Un membro dello staff ti risponderà appena possibile."
        ),
        colour=discord.Colour.blurple(),
    )
    if details:
        for field_name, field_value in details.items():
            embed.add_field(
                name=field_name,
                value=field_value[:1024],
                inline=False,
            )
    embed.set_footer(text="Usa il pulsante qui sotto per chiudere il ticket.")
    await channel.send(embed=embed, view=TicketControlsView())
    return channel


async def send_interaction_error(
    interaction: discord.Interaction,
    message: str,
    error: Optional[BaseException] = None,
) -> None:
    if error is not None:
        print(f"Errore interazione Discord: {error!r}")
        traceback.print_exception(error)

    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException as response_error:
        print(f"Impossibile inviare il messaggio di errore Discord: {response_error!r}")


class SafeView(discord.ui.View):
    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[discord.ui.View],
    ) -> None:
        await send_interaction_error(
            interaction,
            "The bot encountered an error while processing this action. Please try again.",
            error,
        )


class SafeModal(discord.ui.Modal):
    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
    ) -> None:
        await send_interaction_error(
            interaction,
            "The bot encountered an error while submitting this form. Please try again.",
            error,
        )


class MainTicketButton(discord.ui.Button):
    def __init__(self, ticket_type: str):
        text, _ = MAIN_TICKET_TYPES[ticket_type]
        super().__init__(
            label=text,
            style=discord.ButtonStyle.primary,
            emoji=TICKET_EMOJIS[ticket_type],
            custom_id=f"ticket:type:{ticket_type}",
        )
        self.ticket_type = ticket_type

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        if self.ticket_type == "boost":
            await interaction.response.defer(ephemeral=True)
            await interaction.followup.send(
                "Choose a boost type:",
                view=BoostTypeView(),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel = await create_ticket_channel(
                interaction.guild,
                interaction.user,
                self.ticket_type,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "I can't create the ticket. Make sure the bot has the `Manage Channels` permission.",
                ephemeral=True,
            )
            return
        except (discord.HTTPException, RuntimeError) as error:
            print(f"Errore apertura ticket {self.ticket_type}: {error!r}")
            await interaction.followup.send(
                "I couldn't open the ticket. Check the ticket category and the bot permissions.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"Your ticket is ready: {channel.mention}",
            ephemeral=True,
        )


class TicketTypeView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(MainTicketButton("boost"))
        self.add_item(MainTicketButton("matcherino"))
        self.add_item(MainTicketButton("sell_account"))


class BoostTypeButton(discord.ui.Button):
    def __init__(self, boost_type: str):
        text, _ = BOOST_TYPES[boost_type]
        super().__init__(
            label=text,
            style=discord.ButtonStyle.primary,
            emoji=TICKET_EMOJIS[boost_type],
            custom_id=f"ticket:boost:{boost_type}",
        )
        self.boost_type = boost_type

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await interaction.response.send_modal(BoostOrderModal(self.boost_type))
        except discord.HTTPException as error:
            print(f"Errore apertura modulo {self.boost_type}: {error!r}")
            await interaction.response.send_message(
                "I couldn't open the form. Please try again in a few seconds.",
                ephemeral=True,
            )


class BoostTypeView(SafeView):
    def __init__(self):
        super().__init__(timeout=180)
        for boost_type in BOOST_TYPES:
            self.add_item(BoostTypeButton(boost_type))


class BoostOrderModal(SafeModal):
    def __init__(self, boost_type: str):
        # Il titolo del modal ha un limite Discord di 45 caratteri.
        # Le emoji personalizzate includono anche nome e ID, quindi usiamo
        # soltanto il nome del servizio nel titolo.
        service_name, _ = BOOST_TYPES[boost_type]
        super().__init__(title=f"{service_name} - dettagli")
        self.boost_type = boost_type

        if boost_type in {"p2", "p3"}:
            self.starting_cups = discord.ui.TextInput(
                label="Starting trophies",
                placeholder="Example: 500",
                required=True,
                max_length=100,
            )
            self.target_cups = discord.ui.TextInput(
                label="Target trophies",
                placeholder="Example: 1000",
                required=True,
                max_length=100,
            )
            self.estimated_time = discord.ui.TextInput(
                label="Estimated time",
                placeholder="Example: 2 days",
                required=True,
                max_length=100,
            )
            self.add_item(self.starting_cups)
            self.add_item(self.target_cups)
            self.add_item(self.estimated_time)
        else:
            self.current_rank = discord.ui.TextInput(
                label="Current rank",
                placeholder="Example: Gold II",
                required=True,
                max_length=100,
            )
            self.target_rank = discord.ui.TextInput(
                label="Target rank",
                placeholder="Example: Diamond I",
                required=True,
                max_length=100,
            )
            self.max_brawlers = discord.ui.TextInput(
                label="Max-level brawlers",
                placeholder="Example: 12",
                required=True,
                max_length=100,
            )
            self.add_item(self.current_rank)
            self.add_item(self.target_rank)
            self.add_item(self.max_brawlers)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This form can only be used inside a server.",
                ephemeral=True,
            )
            return

        if self.boost_type in {"p2", "p3"}:
            details = {
                "Starting trophies": self.starting_cups.value,
                "Target trophies": self.target_cups.value,
                "Estimated time": self.estimated_time.value,
            }
        else:
            details = {
                "Current rank": self.current_rank.value,
                "Target rank": self.target_rank.value,
                "Max-level brawlers": self.max_brawlers.value,
            }

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel = await create_ticket_channel(
                interaction.guild,
                interaction.user,
                f"boost-{self.boost_type}",
                details,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "I can't create the ticket. Make sure the bot has the `Manage Channels` permission.",
                ephemeral=True,
            )
            return
        except (discord.HTTPException, RuntimeError) as error:
            print(f"Errore apertura ticket {self.boost_type}: {error!r}")
            await interaction.followup.send(
                "I couldn't open the ticket. Check the ticket category and the bot permissions.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"Your ticket is ready: {channel.mention}",
            ephemeral=True,
        )


class OpenTicketButton(discord.ui.Button):
    def __init__(self):
        super().__init__(
            label="Apri un ticket",
            style=discord.ButtonStyle.primary,
            emoji=TICKET_EMOJIS["boost"],
            custom_id="ticket:open",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(
            "Choose one of the available ticket types:",
            view=TicketTypeView(),
            ephemeral=True,
        )


class TicketPanelView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(OpenTicketButton())


class DeleteTicketButton(discord.ui.Button):
    def __init__(self):
        super().__init__(
            label="Delete ticket",
            style=discord.ButtonStyle.danger,
            custom_id="ticket:delete",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or not has_ticket_access(interaction, channel):
            await interaction.response.send_message(
                "You do not have permission to delete this ticket.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "This ticket will be deleted in 3 seconds.",
            ephemeral=True,
        )
        await asyncio.sleep(3)
        await channel.delete(reason=f"Ticket eliminato da {interaction.user}")


class TicketDeleteView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(DeleteTicketButton())


class CloseTicketButton(discord.ui.Button):
    def __init__(self):
        super().__init__(
            label="Close ticket",
            style=discord.ButtonStyle.secondary,
            custom_id="ticket:close",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or not has_ticket_access(interaction, channel):
            await interaction.response.send_message(
                "You do not have permission to close this ticket.",
                ephemeral=True,
            )
            return

        owner_id = ticket_owner_id(channel)
        if owner_id:
            owner = channel.guild.get_member(owner_id)
            if owner:
                await channel.set_permissions(
                    owner,
                    send_messages=False,
                    reason=f"Ticket chiuso da {interaction.user}",
                )

        if not channel.name.startswith("closed-"):
            await channel.edit(name=f"closed-{channel.name}"[:100])

        await interaction.response.send_message(
            "Ticket closed. An authorized staff member can delete it with the button below.",
            view=TicketDeleteView(),
        )


class TicketControlsView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(CloseTicketButton())


class TicketBot(commands.Bot):
    async def setup_hook(self) -> None:
        self.add_view(TicketPanelView())
        self.add_view(TicketTypeView())
        self.add_view(TicketControlsView())
        self.add_view(TicketDeleteView())

        self.tree.copy_global_to(guild=GUILD_OBJECT)
        synced_commands = await self.tree.sync(guild=GUILD_OBJECT)
        print(f"Comandi slash sincronizzati: {len(synced_commands)}")


def build_ticket_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Welcome to the ticket system",
        description=(
            "Choose one of the options below.\n\n"
            "Select the service you need and fill in the requested information. "
            "A private ticket will be created for you and the staff."
        ),
        colour=discord.Colour.blurple(),
    )
    embed.add_field(
        name=ticket_label("boost"),
        value=(
            "Choose a boost service: **P2**, **P3**, or **Ranked**."
        ),
        inline=False,
    )
    embed.add_field(
        name=ticket_label("matcherino"),
        value="Open a ticket for Matcherino requests and available products.",
        inline=False,
    )
    embed.add_field(
        name=ticket_label("sell_account"),
        value="Open a private ticket to sell a Brawl Stars account.",
        inline=False,
    )
    embed.set_footer(text="Choose an option using the buttons below.")
    return embed


def remember_panel_message(message: discord.Message) -> None:
    BOT_CONFIG["panel_message_id"] = message.id
    BOT_CONFIG["panel_channel_id"] = message.channel.id
    save_bot_config()


async def update_saved_ticket_panel(guild: discord.Guild) -> bool:
    message_id = BOT_CONFIG.get("panel_message_id")
    channel_id = BOT_CONFIG.get("panel_channel_id")
    if not message_id or not channel_id:
        return False

    channel = guild.get_channel(int(channel_id))
    if not isinstance(channel, discord.TextChannel):
        return False

    try:
        message = await channel.fetch_message(int(message_id))
        await message.edit(embed=build_ticket_panel_embed(), view=TicketTypeView())
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return False
    return True


async def find_existing_ticket_panel(channel: discord.TextChannel) -> Optional[discord.Message]:
    if bot.user is None:
        return None

    async for message in channel.history(limit=100):
        if message.author.id != bot.user.id:
            continue
        if any(
            embed.title and "Welcome to the ticket system" in embed.title
            for embed in message.embeds
        ):
            return message
    return None


async def publish_ticket_panel(channel: discord.TextChannel) -> bool:
    if (
        BOT_CONFIG.get("panel_message_id")
        and BOT_CONFIG.get("panel_channel_id") == channel.id
    ):
        if await update_saved_ticket_panel(channel.guild):
            return True

    existing = await find_existing_ticket_panel(channel)
    if existing:
        await existing.edit(embed=build_ticket_panel_embed(), view=TicketTypeView())
        remember_panel_message(existing)
        return True

    message = await channel.send(embed=build_ticket_panel_embed(), view=TicketTypeView())
    remember_panel_message(message)
    return False


def custom_emoji_id(value: str) -> Optional[int]:
    parsed = discord.PartialEmoji.from_str(value)
    return parsed.id


class ServerEmojiSelect(discord.ui.Select):
    def __init__(
        self,
        guild: discord.Guild,
        config_key: str,
        label: str,
        row: int,
    ) -> None:
        self.config_key = config_key
        server_emojis = sorted(guild.emojis, key=lambda emoji: emoji.name.casefold())
        current_id = custom_emoji_id(TICKET_EMOJIS[config_key])
        current = next(
            (emoji for emoji in server_emojis if emoji.id == current_id),
            None,
        )
        if current:
            server_emojis.remove(current)
            server_emojis.insert(0, current)

        options = [
            discord.SelectOption(
                label=emoji.name[:100],
                value=str(emoji.id),
                emoji=emoji,
                default=emoji.id == current_id,
            )
            for emoji in server_emojis[:25]
        ]
        super().__init__(
            placeholder=f"Choose {label} emoji",
            min_values=1,
            max_values=1,
            options=options,
            row=row,
        )
        self.guild = guild
        self.display_label = label

    async def callback(self, interaction: discord.Interaction) -> None:
        emoji = self.guild.get_emoji(int(self.values[0]))
        if emoji is None:
            await interaction.response.send_message(
                "This emoji is no longer available on the server.",
                ephemeral=True,
            )
            return

        TICKET_EMOJIS[self.config_key] = str(emoji)
        save_bot_config()
        panel_updated = await update_saved_ticket_panel(self.guild)
        panel_message = " The ticket panel was also updated." if panel_updated else ""
        await interaction.response.send_message(
            f"{self.display_label} emoji set to {emoji}.{panel_message}",
            ephemeral=True,
        )


class TicketEmojiPageButton(discord.ui.Button):
    def __init__(
        self,
        guild: discord.Guild,
        page: int,
        label: str,
    ) -> None:
        super().__init__(
            label=label,
            style=discord.ButtonStyle.secondary,
            row=4,
        )
        self.guild = guild
        self.page = page

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content=f"Ticket emoji settings — page {self.page + 1} of 2.",
            view=TicketEmojiConfigView(self.guild, self.page),
        )


class TicketEmojiConfigView(SafeView):
    def __init__(self, guild: discord.Guild, page: int = 0) -> None:
        super().__init__(timeout=600)
        all_settings = (
            ("boost", "Boost"),
            ("matcherino", "Matcherino"),
            ("p2", "P2"),
            ("p3", "P3"),
            ("ranked", "Ranked"),
            ("sell_account", "Accounts"),
        )
        page_size = 4
        page_count = (len(all_settings) + page_size - 1) // page_size
        if page < 0 or page >= page_count:
            page = 0
        page_start = page * page_size
        settings = all_settings[page_start : page_start + page_size]

        for row, (config_key, label) in enumerate(settings):
            self.add_item(ServerEmojiSelect(guild, config_key, label, row))

        if page > 0:
            self.add_item(TicketEmojiPageButton(guild, page - 1, "Previous"))
        if page + 1 < page_count:
            self.add_item(TicketEmojiPageButton(guild, page + 1, "Next"))


def is_image_attachment(attachment: discord.Attachment) -> bool:
    content_type = attachment.content_type or ""
    filename = attachment.filename.casefold()
    return content_type.startswith("image/") or filename.endswith(
        (".png", ".jpg", ".jpeg", ".webp", ".gif")
    )


CUSTOM_EMOJI_RE = re.compile(
    r"^<(?P<animated>a?):(?P<name>[A-Za-z0-9_]{2,32}):(?P<id>\d+)>$"
)


def parse_custom_emoji(value: str) -> Optional[tuple[str, str, bool]]:
    match = CUSTOM_EMOJI_RE.fullmatch(value.strip())
    if not match:
        return None
    return (
        match.group("name"),
        match.group("id"),
        bool(match.group("animated")),
    )


def available_emoji_name(guild: discord.Guild, base_name: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_]", "_", base_name).strip("_").lower()
    normalized = (normalized or "emoji")[:32]
    if len(normalized) < 2:
        normalized = f"{normalized}_e"[:32]

    existing_names = {emoji.name.casefold() for emoji in guild.emojis}
    if normalized.casefold() not in existing_names:
        return normalized

    for suffix in range(2, 100):
        candidate = f"{normalized[: 32 - len(str(suffix)) - 1]}_{suffix}"
        if candidate.casefold() not in existing_names:
            return candidate

    raise RuntimeError("Non è disponibile un nome libero per questa emoji.")


CHANNEL_EMOJI_POOL = (
    "🚀",
    "😎",
    "👯",
    "🫂",
    "🤝",
    "📣",
    "⭐",
    "💰",
    "📸",
    "🎉",
    "⚡",
    "🏆",
    "👑",
    "🌟",
    "🎮",
    "💎",
    "🔥",
    "🎯",
    "🛡️",
    "🧿",
    "🦋",
    "🌈",
    "🎁",
    "💡",
    "📌",
    "🎵",
    "🎬",
    "🥳",
    "🤩",
    "💥",
    "🪽",
    "🍀",
)


def channel_emoji(
    name: str,
    category_name: Optional[str] = None,
    position: int = 0,
    used_emojis: Optional[set[str]] = None,
) -> str:
    normalized = undecorated_name(name).casefold()
    category_normalized = (
        undecorated_name(category_name).casefold() if category_name else ""
    )
    preferred_emoji: Optional[str] = None
    if "selling accounts" in category_normalized:
        tier_name = selling_tier_channel_key(normalized)
        preferred_emoji = SELLING_TIER_EMOJIS.get(tier_name, "🛒")

    category_sequences = (
        (("entry", "welcome", "important", "info"), ("🤝", "📣", "⭐", "💰", "📸", "🎉")),
        (("boost", "service", "servizi"), ("🚀", "🏆", "👑")),
        (("proof", "vouch", "recension"), ("🌟", "🪽")),
    )
    if preferred_emoji is None:
        for category_keywords, sequence in category_sequences:
            if any(keyword in category_normalized for keyword in category_keywords):
                if position < len(sequence):
                    preferred_emoji = sequence[position]
                break

    if preferred_emoji is None:
        emoji_rules = (
            (("selling-account", "selling account", "account-sale"), "🛒"),
            (("legit", "are-we-legit", "collab", "partner"), "🤝"),
            (("announcement", "annunci", "news", "announce", "avvis"), "📣"),
            (("flash", "deal", "offert", "promo"), "⚡"),
            (("term", "regol", "rules", "policy"), "⚠️"),
            (("verif", "access", "accesso"), "✅"),
            (("giveaway", "give-away", "premi", "omaggi"), "🎉"),
            (("customer", "client", "review", "recension", "feedback"), "⭐"),
            (("payment", "pay", "pagament", "price", "prezz", "metod"), "💰"),
            (("tiktok", "instagram", "social", "media"), "📸"),
            (("ranked",), "🚀"),
            (("prestige", "p2", "p3"), "🏆"),
            (("matcherino",), "👑"),
            (("voucher", "proof", "completed", "complet"), "🌟"),
            (("ticket",), "🎫"),
        )
        preferred_emoji = next(
            (
                emoji
                for keywords, emoji in emoji_rules
                if any(keyword in normalized for keyword in keywords)
            ),
            "💬",
        )

    if used_emojis is None:
        return preferred_emoji
    if preferred_emoji not in used_emojis:
        used_emojis.add(preferred_emoji)
        return preferred_emoji
    for candidate in CHANNEL_EMOJI_POOL:
        if candidate not in used_emojis:
            used_emojis.add(candidate)
            return candidate
    return preferred_emoji


def category_emoji(name: str) -> str:
    normalized = undecorated_name(name).casefold()
    category_rules = (
        (("selling account",), "🛒"),
        (("entry", "welcome", "important", "info"), "🛡️"),
        (("boost", "service", "servizi"), "📈"),
        (("prestige",), "🏆"),
        (("proof", "vouch", "recension"), "🌟"),
        (("ticket",), "🎫"),
    )
    for keywords, emoji in category_rules:
        if any(keyword in normalized for keyword in keywords):
            return emoji
    return "📁"


def styled_category_name(category_name: str) -> str:
    base_name = undecorated_name(category_name)
    if base_name.startswith("🛒"):
        base_name = base_name[1:].lstrip(" ・").strip()
    if base_name.casefold() == "selling accounts":
        return f"╭・🛒 {base_name}"[:100]
    return f"╭・{base_name}"[:100]


def styled_channel_name(
    channel_name: str,
    position: int,
    total: int,
    category_name: Optional[str] = None,
    used_emojis: Optional[set[str]] = None,
) -> str:
    base_name = undecorated_name(channel_name)
    if category_name and is_selling_accounts_category_name(category_name):
        tier_name = selling_tier_channel_key(base_name)
        if tier_name in SELLING_TIER_EMOJIS:
            return f"{tier_name.upper()} {SELLING_TIER_EMOJIS[tier_name]}"[:100]

    emoji = channel_emoji(base_name, category_name, position, used_emojis)
    return f"「{emoji}」 {base_name}"[:100]


def selling_tier_channel_key(channel_name: str) -> str:
    base_name = undecorated_name(channel_name).casefold().strip()
    for emoji in SELLING_TIER_EMOJIS.values():
        if base_name.endswith(emoji):
            base_name = base_name[: -len(emoji)].rstrip(" -・")
            break
    return re.sub(r"[\s_-]+", " ", base_name).strip()


def is_selling_accounts_category_name(name: str) -> bool:
    base_name = undecorated_name(name)
    if base_name.startswith("🛒"):
        base_name = base_name[1:].lstrip(" ・").strip()
    return base_name.casefold() == "selling accounts"


def is_dynamic_ticket_channel(channel: discord.abc.GuildChannel) -> bool:
    return isinstance(channel, discord.TextChannel) and ticket_owner_id(channel) is not None


intents = discord.Intents.default()
intents.members = True
bot = TicketBot(command_prefix=commands.when_mentioned, intents=intents)


@bot.tree.command(
    name="ticket",
    description="Post the ticket panel in this channel.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.checks.has_permissions(manage_guild=True)
async def ticket_command(interaction: discord.Interaction) -> None:
    await interaction.response.defer()
    message = await interaction.followup.send(
        embed=build_ticket_panel_embed(),
        view=TicketTypeView(),
        wait=True,
    )
    remember_panel_message(message)


@bot.tree.command(
    name="ticket-panel",
    description="Publish or update the ticket panel in this channel.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.checks.has_permissions(manage_guild=True)
async def ticket_panel_command(interaction: discord.Interaction) -> None:
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message(
            "This command can only be used in a text channel.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    updated = await publish_ticket_panel(interaction.channel)
    await interaction.followup.send(
        "Ticket panel updated." if updated else "Ticket panel published.",
        ephemeral=True,
    )


@bot.tree.command(
    name="copia-ruolo",
    description="Create a role from a written name with default permissions.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
@app_commands.checks.has_permissions(manage_roles=True)
@app_commands.describe(
    role_name="Type the role name as text, e.g. Moderator. Don't paste a mention.",
)
async def create_named_role_command(
    interaction: discord.Interaction,
    role_name: str,
) -> None:
    target_guild = interaction.guild
    if target_guild is None:
        await interaction.response.send_message(
            "This command can only be used inside a server.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    name = role_name.strip()
    if name.startswith("<@&") or name.isdecimal():
        await interaction.followup.send(
            "A role mention only contains its server-specific ID. Type the role name as text, "
            "for example `Moderator`.",
            ephemeral=True,
        )
        return
    if name.startswith("@"):
        name = name[1:].strip()
    if not name:
        await interaction.followup.send(
            "Enter a role name, for example `Moderator`.",
            ephemeral=True,
        )
        return
    if len(name) > 100:
        await interaction.followup.send(
            "Role names must be 100 characters or fewer.",
            ephemeral=True,
        )
        return

    target_bot_member = target_guild.me
    if target_bot_member is None or not target_bot_member.guild_permissions.manage_roles:
        await interaction.followup.send(
            "The bot needs Manage Roles permission in this server.",
            ephemeral=True,
        )
        return

    existing_role = next(
        (
            role
            for role in target_guild.roles
            if role.name.casefold() == name.casefold()
        ),
        None,
    )
    if existing_role is not None:
        await interaction.followup.send(
            f"A role named `{existing_role.name}` already exists here; I left it unchanged.",
            ephemeral=True,
        )
        return

    try:
        created_role = await target_guild.create_role(
            name=name,
            permissions=discord.Permissions.none(),
            reason=f"Role created by {interaction.user}",
        )
    except discord.Forbidden:
        await interaction.followup.send(
            "Discord denied role creation. Check the bot's Manage Roles permission and role hierarchy.",
            ephemeral=True,
        )
        return
    except discord.HTTPException as error:
        print(f"Impossibile copiare il ruolo {source_role.name}: {error!r}")
        await interaction.followup.send(
            "Discord couldn't create the role. Check the role name and try again.",
            ephemeral=True,
        )
        return

    await interaction.followup.send(
        f"Created {created_role.mention} with default permissions. "
        "It hasn't been assigned to anyone.",
        ephemeral=True,
    )


@bot.tree.command(
    name="config-ticket",
    description="Configure the emojis used by the ticket panel.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.checks.has_permissions(manage_guild=True)
async def config_ticket_command(interaction: discord.Interaction) -> None:
    if not interaction.guild or not interaction.guild.emojis:
        await interaction.response.send_message(
            "This server does not have any custom emojis available yet.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True)
    await interaction.followup.send(
        "Ticket emoji settings — page 1 of 2. Each selection is saved immediately.",
        view=TicketEmojiConfigView(interaction.guild),
        ephemeral=True,
    )


@bot.tree.command(
    name="stile-canali",
    description="Apply the arrow and emoji style to existing channels.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_channels=True)
@app_commands.checks.has_permissions(manage_channels=True)
async def style_channels_command(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        await interaction.response.send_message(
            "This command can only be used inside a server.",
            ephemeral=True,
        )
        return

    await interaction.response.send_message(
        "Style update started: only existing channel names will be changed.",
        ephemeral=True,
    )

    async def rename_channel(
        channel: discord.abc.GuildChannel,
        new_name: str,
    ) -> tuple[bool, bool]:
        if channel.name == new_name:
            return False, False
        try:
            await channel.edit(
                name=new_name,
                reason=f"Stile canali applicato da {interaction.user}",
            )
            return True, False
        except (discord.Forbidden, discord.HTTPException) as error:
            print(f"Impossibile rinominare {channel.name}: {error!r}")
            return False, True

    rename_operations: list[tuple[discord.abc.GuildChannel, str]] = []
    used_channel_emojis: set[str] = set()
    for category in interaction.guild.categories:
        rename_operations.append((category, styled_category_name(category.name)))

        visible_channels = [
            channel
            for channel in category.channels
            if not is_dynamic_ticket_channel(channel)
        ]
        for position, channel in enumerate(visible_channels):
            rename_operations.append(
                (
                    channel,
                    styled_channel_name(
                        channel.name,
                        position,
                        len(visible_channels),
                        category.name,
                        used_channel_emojis,
                    ),
                )
            )

    uncategorized_channels = [
        channel
        for channel in interaction.guild.channels
        if not isinstance(channel, discord.CategoryChannel)
        and getattr(channel, "category", None) is None
        and not is_dynamic_ticket_channel(channel)
    ]
    for position, channel in enumerate(uncategorized_channels):
        rename_operations.append(
            (
                channel,
                styled_channel_name(
                    channel.name,
                    position,
                    len(uncategorized_channels),
                    used_channel_emojis,
                ),
            )
        )

    async def finish_style_application() -> None:
        results = await asyncio.gather(
            *(rename_channel(channel, name) for channel, name in rename_operations)
        )
        changed = sum(result[0] for result in results)
        failed = sum(result[1] for result in results)
        result = f"Style applied: {changed} items renamed."
        if failed:
            result += f" {failed} items could not be changed because of missing permissions."
        result += (
            " No channels were created or deleted, and active tickets were left unchanged."
        )
        try:
            await interaction.followup.send(result, ephemeral=True)
        except discord.HTTPException as error:
            print(f"Impossibile inviare il riepilogo dello stile canali: {error!r}")

    asyncio.create_task(finish_style_application())


@bot.tree.command(
    name="stile-selling",
    description="Style the Selling Accounts category and its tier channels.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_channels=True)
@app_commands.checks.has_permissions(manage_channels=True)
async def style_selling_accounts_command(
    interaction: discord.Interaction,
) -> None:
    guild = interaction.guild
    if not guild:
        await interaction.response.send_message(
            "This command can only be used inside a server.",
            ephemeral=True,
        )
        return

    await interaction.response.send_message(
        "Updating the Selling Accounts names. Discord may take a few minutes to "
        "process multiple channel changes; I'll send a summary when finished.",
        ephemeral=True,
    )

    async def apply_selling_style() -> None:
        category = next(
            (
                item
                for item in guild.categories
                if is_selling_accounts_category_name(item.name)
            ),
            None,
        )
        if category is None:
            await interaction.followup.send(
                'I could not find the "SELLING ACCOUNTS" category.',
                ephemeral=True,
            )
            return

        changed = 0
        failed = 0
        missing: list[str] = []
        category_name = styled_category_name(category.name)
        if category.name != category_name:
            try:
                await category.edit(
                    name=category_name,
                    reason=f"Selling Accounts style applied by {interaction.user}",
                )
                changed += 1
            except (discord.Forbidden, discord.HTTPException) as error:
                print(f"Impossibile rinominare la categoria Selling Accounts: {error!r}")
                failed += 1

        for tier_name, emoji in SELLING_TIER_EMOJIS.items():
            channel = next(
                (
                    item
                    for item in category.text_channels
                    if selling_tier_channel_key(item.name) == tier_name
                ),
                None,
            )
            if channel is None:
                missing.append(tier_name.upper())
                continue
            decorated_name = f"{tier_name.upper()} {emoji}"
            if channel.name == decorated_name:
                continue
            try:
                await channel.edit(
                    name=decorated_name,
                    reason=f"Selling Accounts style applied by {interaction.user}",
                )
                changed += 1
            except (discord.Forbidden, discord.HTTPException) as error:
                print(f"Impossibile rinominare il canale {channel.name}: {error!r}")
                failed += 1

        result = f"Selling Accounts style applied: {changed} items renamed."
        if missing:
            result += f" Could not find: {', '.join(missing)}."
        if failed:
            result += f" {failed} items could not be renamed because of missing permissions."
        try:
            await interaction.followup.send(result, ephemeral=True)
        except discord.HTTPException as error:
            print(f"Impossibile inviare il riepilogo Selling Accounts: {error!r}")

    retain_style_task(asyncio.create_task(apply_selling_style()))


@bot.tree.command(
    name="boost-completato",
    description="Publish a completed boost summary.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(
    chi_ha_fatto="Name or tag of the person who completed the boost.",
    prezzo="Service price without customer details.",
    cosa_ha_fatto="Completed service, for example P2 1000 → 2000 trophies.",
    tempo="Time taken to complete the service.",
    foto="Result photo to publish.",
)
async def boost_completato_command(
    interaction: discord.Interaction,
    chi_ha_fatto: str,
    prezzo: str,
    cosa_ha_fatto: str,
    tempo: str,
    foto: discord.Attachment,
) -> None:
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message(
            "This command can only be used in a text channel.",
            ephemeral=True,
        )
        return

    if not is_image_attachment(foto):
        await interaction.response.send_message(
            "The attachment must be a PNG, JPG, JPEG, WEBP, or GIF image.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    embed = discord.Embed(
        title="✅ Boost completed",
        description="Service completed successfully.",
        colour=discord.Colour.green(),
    )
    embed.add_field(name="Completed by", value=chi_ha_fatto[:1024], inline=False)
    embed.add_field(name="Price", value=prezzo[:1024], inline=False)
    embed.add_field(name="Service", value=cosa_ha_fatto[:1024], inline=False)
    embed.add_field(name="Time taken", value=tempo[:1024], inline=False)
    embed.set_image(url=foto.url)
    embed.set_footer(text="No customer information is published.")

    await interaction.channel.send(
        embed=embed,
        allowed_mentions=discord.AllowedMentions.none(),
    )
    await interaction.followup.send(
        "Completion summary published in the channel.",
        ephemeral=True,
    )


@bot.tree.command(
    name="emoji",
    description="Import a custom emoji into the server.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_emojis_and_stickers=True)
@app_commands.checks.has_permissions(manage_emojis_and_stickers=True)
@app_commands.describe(
    emoji="Paste the external emoji, for example <:name:1234567890>.",
)
async def emoji_command(
    interaction: discord.Interaction,
    emoji: str,
) -> None:
    if not interaction.guild:
        await interaction.response.send_message(
            "This command can only be used inside a server.",
            ephemeral=True,
        )
        return

    parsed = parse_custom_emoji(emoji)
    if not parsed:
        await interaction.response.send_message(
            "Paste a custom emoji in the format `<:name:ID>` "
            "or `<a:name:ID>`.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        source_name, emoji_id, is_animated = parsed
        extension = "gif" if is_animated else "png"
        source_url = f"https://cdn.discordapp.com/emojis/{emoji_id}.{extension}?size=128"
        new_name = available_emoji_name(interaction.guild, source_name)

        async with aiohttp.ClientSession() as session:
            async with session.get(source_url) as response:
                if response.status != 200:
                    await interaction.followup.send(
                        "I couldn't download this emoji. Make sure it is complete "
                        "and still available.",
                        ephemeral=True,
                    )
                    return
                image_data = await response.read()

        created = await interaction.guild.create_custom_emoji(
            name=new_name,
            image=image_data,
            reason=f"Emoji importata da {interaction.user}",
        )
    except discord.Forbidden:
        await interaction.followup.send(
            "I don't have the `Manage Expressions` permission, or the server has "
            "run out of emoji slots.",
            ephemeral=True,
        )
        return
    except (discord.HTTPException, aiohttp.ClientError, RuntimeError, ValueError) as error:
        print(f"Errore importazione emoji: {error!r}")
        await interaction.followup.send(
            "Discord could not import this emoji. It may be too large, or the server "
            "may have run out of slots.",
            ephemeral=True,
        )
        return

    await interaction.followup.send(
        f"Emoji imported successfully: {created}",
        ephemeral=True,
    )


@bot.tree.command(
    name="inviti",
    description="Show invite statistics for you or another member.",
)
@app_commands.guild_only()
@app_commands.describe(
    member="Optional member whose invite statistics you want to see.",
)
async def invites_command(
    interaction: discord.Interaction,
    member: Optional[discord.Member] = None,
) -> None:
    if not interaction.guild:
        await interaction.response.send_message(
            "This command can only be used inside a server.",
        )
        return

    target = member or interaction.user
    await interaction.response.defer(thinking=True)
    snapshot = await fetch_invite_snapshot(interaction.guild)
    if snapshot is None:
        await interaction.followup.send(
            "I can't read this server's invites. Please check the bot permissions.",
        )
        return

    active_members = active_invite_count(target.id)
    total_entered = sum(
        int(invite_data.get("uses", 0))
        for invite_data in snapshot.values()
        if invite_data.get("inviter_id") == target.id
    )

    embed = discord.Embed(
        title="Invite Statistics",
        description=f"Invite summary for {target.mention}",
        colour=discord.Colour.blurple(),
    )
    embed.add_field(
        name="Total invite uses",
        value=f"**{total_entered}**",
        inline=True,
    )
    embed.add_field(
        name="Current members tracked by the bot",
        value=f"**{active_members}**",
        inline=True,
    )
    embed.set_footer(
        text=(
            "Total invite uses include historical uses from Discord. "
            "The member count includes only joins observed by this bot while tracking "
            "was active, so it can be lower."
        )
    )
    await interaction.followup.send(embed=embed)


@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
) -> None:
    if isinstance(error, app_commands.errors.MissingPermissions):
        message = "You do not have the permissions required to use this command."
    elif isinstance(error, app_commands.errors.CommandOnCooldown):
        message = "This command is temporarily on cooldown. Please try again shortly."
    else:
        message = "Something went wrong. Check the bot permissions and try again."
        original = getattr(error, "original", error)
        print(f"Errore comando Discord: {original!r}")
        traceback.print_exception(original)

    await send_interaction_error(interaction, message)


@bot.event
async def on_ready() -> None:
    if bot.user:
        print(f"Bot online: {bot.user} | server configurato: {GUILD_ID}")
    guild = bot.get_guild(GUILD_ID)
    bot_member = guild.me if guild else None
    if bot_member:
        permissions = bot_member.guild_permissions
        print(
            "Permessi bot: "
            f"server={permissions.manage_guild}, "
            f"canali={permissions.manage_channels}, "
            f"emoji={permissions.manage_emojis_and_stickers}, "
            f"messaggi={permissions.send_messages}, "
            f"embed={permissions.embed_links}, "
            f"ruoli={permissions.manage_roles}"
        )
    else:
        print("Attenzione: il bot non riesce a leggere il server configurato.")

    if guild:
        if await update_saved_ticket_panel(guild):
            print("Ticket panel refreshed with the current options.")
        async with INVITE_LOCK:
            await initialize_invite_tracking(guild)
            known_inviters = {
                int(inviter_id)
                for inviter_id in INVITE_STATE["invited_by"].values()
            }
            for inviter_id in known_inviters:
                await update_inviter_role(guild, inviter_id)


@bot.event
async def on_resumed() -> None:
    print("Connessione Discord ripristinata.")


@bot.event
async def on_disconnect() -> None:
    print("Connessione Discord interrotta; il bot tenterà automaticamente di riconnettersi.")


@bot.event
async def on_error(event_method: str, *args, **kwargs) -> None:
    print(f"Errore non gestito nell'evento Discord {event_method!r}.")
    traceback.print_exc()


@bot.event
async def on_member_join(member: discord.Member) -> None:
    if member.guild.id != GUILD_ID:
        return

    await process_member_join_for_invites(member)

    role = discord.utils.find(
        lambda guild_role: guild_role.name.casefold() == MEMBER_ROLE_NAME,
        member.guild.roles,
    )
    if role is None:
        try:
            role = await member.guild.create_role(
                name="Member",
                reason="Ruolo automatico assegnato ai nuovi membri",
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            print(f"Impossibile creare il ruolo Member: {error!r}")
            return

    if role.managed:
        print("Il ruolo Member è gestito da un'integrazione e non è assegnabile.")
        return

    bot_member = member.guild.me
    if bot_member is None or role >= bot_member.top_role:
        print(
            "Impossibile assegnare il ruolo Member: sposta il ruolo del bot "
            "sopra il ruolo Member."
        )
        return

    try:
        await member.add_roles(
            role,
            reason="Assegnazione automatica del ruolo Member al nuovo utente",
        )
    except (discord.Forbidden, discord.HTTPException) as error:
        print(f"Impossibile assegnare il ruolo Member a {member}: {error!r}")


@bot.event
async def on_member_remove(member: discord.Member) -> None:
    await process_member_remove_for_invites(member)


def run_bot_forever() -> None:
    while True:
        try:
            print("Avvio del bot Discord...")
            bot.run(TOKEN, reconnect=True)
            print("Connessione Discord terminata; nuovo tentativo tra 5 secondi.")
        except KeyboardInterrupt:
            print("Arresto del bot richiesto.")
            return
        except discord.LoginFailure:
            print("Login Discord fallito: controlla il Secret DISCORD_TOKEN.")
            return
        except Exception as error:
            print(f"Il processo del bot si è arrestato: {error!r}")
            traceback.print_exception(error)
            print("Nuovo tentativo di connessione tra 5 secondi.")
        time.sleep(5)


if __name__ == "__main__":
    run_bot_forever()