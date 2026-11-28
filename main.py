
import os
import asyncio
import secrets
from contextlib import asynccontextmanager

import discord
import asyncpg
import psutil

from discord import app_commands
from discord.ext import commands
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel


# =====================================================
# CONFIGURAÇÕES
# =====================================================

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
API_KEY = os.getenv("BOTCONTROL_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")

STORE_OWNER_ID = os.getenv("STORE_OWNER_ID")
STORE_BANNER_URL = os.getenv("STORE_BANNER_URL", "")

STORE_CHANNEL_NAME = "🛍️・loja"
STORE_COLOR = discord.Color.from_rgb(105, 45, 180)

if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN não configurado")

if not API_KEY:
    raise RuntimeError("BOTCONTROL_API_KEY não configurada")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL não configurado")


# =====================================================
# CONFIGURAÇÕES DE BOAS-VINDAS
# =====================================================

config = {
    "welcome_enabled": False,
    "welcome_channel_id": None,
    "welcome_message": "Bem-vindo(a) {user} ao servidor {server}!"
}

db_pool = None
commands_synced = False


# =====================================================
# CATÁLOGO DA MTZX STORE
# =====================================================

CATEGORIES = {
    "cursos": {
        "name": "P. Cursos",
        "emoji": "📚",
        "description": "Cursos e materiais de programação.",
        "products": [
            {"name": "Curso Python", "price": "R$ 9,99"},
            {
                "name": "Curso completo (todas as linguagens)",
                "price": "R$ 24,99"
            },
            {
                "name": "Curso: Criar meu próprio bot",
                "price": "R$ 7,99"
            }
        ]
    },

    "bots": {
        "name": "P. Bots",
        "emoji": "🤖",
        "description": "Bots e soluções para Discord.",
        "products": [
            {
                "name": "Meu bot loja completo",
                "price": "R$ 3,60"
            },
            {
                "name": "Criação de bot personalizado",
                "price": "Sob orçamento"
            }
        ]
    },

    "servicos": {
        "name": "P. Serviços",
        "emoji": "🛠️",
        "description": "Serviços personalizados.",
        "products": [
            {
                "name": "Criação de servidor Discord",
                "price": "R$ 1,50"
            }
        ]
    },

    "assinaturas": {
        "name": "P. Assinaturas",
        "emoji": "💎",
        "description": "Planos exclusivos da MTZX STORE.",
        "products": [
            {
                "name": "Plano Basic",
                "price": "R$ 4,99 / mês"
            },
            {
                "name": "Plano Premium",
                "price": "R$ 9,99 / mês"
            },
            {
                "name": "Plano Elite",
                "price": "R$ 19,99 / mês"
            }
        ]
    },

    "hospedagem": {
        "name": "P. Hospedagem",
        "emoji": "☁️",
        "description": "Hospedagem para seus projetos.",
        "products": []
    }
}


# =====================================================
# MEMÓRIA RAM
# =====================================================

def get_memory():
    memory = psutil.virtual_memory()
    process = psutil.Process()

    used_mb = process.memory_info().rss / (1024 * 1024)
    total_mb = memory.total / (1024 * 1024)

    percent = (used_mb / total_mb) * 100

    return {
        "used_mb": round(used_mb, 2),
        "total_mb": round(total_mb, 2),
        "percent": round(percent, 2)
    }


def memory_bar(percent):
    filled = min(10, int(percent / 10))
    return "▰" * filled + "▱" * (10 - filled)


# =====================================================
# BANCO DE DADOS
# =====================================================

async def setup_database():
    global db_pool

    db_pool = await asyncpg.create_pool(DATABASE_URL)

    async with db_pool.acquire() as connection:

        await connection.execute("""
            CREATE TABLE IF NOT EXISTS bot_config (
                id INTEGER PRIMARY KEY,
                welcome_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                welcome_channel_id TEXT,
                welcome_message TEXT NOT NULL
            )
        """)

        await connection.execute("""
            INSERT INTO bot_config (
                id,
                welcome_enabled,
                welcome_channel_id,
                welcome_message
            )
            VALUES (1, FALSE, NULL, $1)
            ON CONFLICT (id) DO NOTHING
        """, config["welcome_message"])

        row = await connection.fetchrow("""
            SELECT * FROM bot_config WHERE id = 1
        """)

        if row:
            config["welcome_enabled"] = row["welcome_enabled"]
            config["welcome_channel_id"] = row["welcome_channel_id"]
            config["welcome_message"] = row["welcome_message"]

        await connection.execute("""
            CREATE TABLE IF NOT EXISTS store_panels (
                guild_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                message_id TEXT NOT NULL
            )
        """)

    print("PostgreSQL conectado com sucesso!")


# =====================================================
# BOT DISCORD
# =====================================================

intents = discord.Intents.default()
intents.members = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents
)


# =====================================================
# EMBED PRINCIPAL DA LOJA
# =====================================================

def create_store_embed():

    embed = discord.Embed(
        title="✦ MTZX STORE",
        description=(
            "Bem-vindo(a) à nossa loja oficial!\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "✦ Produtos digitais\n"
            "✦ Serviços personalizados\n"
            "✦ Atendimento organizado\n"
            "✦ Experiência premium\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            "**Selecione uma categoria abaixo:**"
        ),
        color=STORE_COLOR
    )

    for category in CATEGORIES.values():
        embed.add_field(
            name=f"{category['emoji']} {category['name']}",
            value=category["description"],
            inline=False
        )

    embed.set_footer(
        text="MTZX STORE • Sua loja premium"
    )

    if STORE_BANNER_URL:
        embed.set_image(url=STORE_BANNER_URL)

    return embed


# =====================================================
# EMBED DE CATEGORIA
# =====================================================

def create_category_embed(category_key):

    category = CATEGORIES[category_key]

    embed = discord.Embed(
        title=f"{category['emoji']} {category['name']}",
        description=(
            f"{category['description']}\n\n"
            "━━━━━━━━━━━━━━━━━━━━"
        ),
        color=STORE_COLOR
    )

    if category["products"]:

        for product in category["products"]:
            embed.add_field(
                name=f"✦ {product['name']}",
                value=f"**Preço:** {product['price']}",
                inline=False
            )

    else:
        embed.add_field(
            name="Em breve",
            value="Novos produtos estarão disponíveis nesta categoria.",
            inline=False
        )

    embed.set_footer(
        text="MTZX STORE • Escolha seu produto"
    )

    if STORE_BANNER_URL:
        embed.set_thumbnail(url=STORE_BANNER_URL)

    return embed


# =====================================================
# VISUALIZAÇÃO DOS PRODUTOS
# =====================================================

class ProductView(discord.ui.View):

    def __init__(self, category_key):

        super().__init__(timeout=None)

        products = CATEGORIES[category_key]["products"]

        for index, product in enumerate(products):

            self.add_item(
                ProductButton(
                    category_key,
                    index,
                    product
                )
            )


# =====================================================
# BOTÃO DE CATEGORIA
# =====================================================

class CategoryButton(discord.ui.Button):

    def __init__(self, category_key):

        category = CATEGORIES[category_key]

        super().__init__(
            label=category["name"],
            emoji=category["emoji"],
            style=discord.ButtonStyle.secondary,
            custom_id=f"mtzx:category:{category_key}"
        )

        self.category_key = category_key

    async def callback(self, interaction: discord.Interaction):

        await interaction.response.send_message(
            embed=create_category_embed(self.category_key),
            view=ProductView(self.category_key),
            ephemeral=True
        )


class CategoryView(discord.ui.View):

    def __init__(self):

        super().__init__(timeout=None)

        for category_key in CATEGORIES:
            self.add_item(CategoryButton(category_key))


# =====================================================
# BOTÃO DE COMPRA
# =====================================================

class ProductButton(discord.ui.Button):

    def __init__(self, category_key, product_index, product):

        super().__init__(
            label=f"Comprar • {product['name']}",
            emoji="🛒",
            style=discord.ButtonStyle.success,
            custom_id=f"mtzx:buy:{category_key}:{product_index}"
        )

        self.category_key = category_key
        self.product_index = product_index

    async def callback(self, interaction: discord.Interaction):

        guild = interaction.guild
        user = interaction.user

        if guild is None:
            await interaction.response.send_message(
                "Inicie a compra dentro do servidor.",
                ephemeral=True
            )
            return

        product = CATEGORIES[self.category_key]["products"][
            self.product_index
        ]

        await interaction.response.defer(ephemeral=True)

        channel_name = f"pedido-{user.id}"

        existing = discord.utils.get(
            guild.text_channels,
            name=channel_name
        )

        if existing:
            await interaction.followup.send(
                f"Você já possui um pedido aberto: {existing.mention}",
                ephemeral=True
            )
            return

        bot_member = guild.me

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=False
            ),

            user: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True
            ),

            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_channels=True
            ),

            guild.owner: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True
            )
        }

        if STORE_OWNER_ID:

            try:
                owner = guild.get_member(int(STORE_OWNER_ID))

                if owner:
                    overwrites[owner] = discord.PermissionOverwrite(
                        view_channel=True,
                        send_messages=True,
                        read_message_history=True
                    )

            except ValueError:
                print("STORE_OWNER_ID inválido")

        try:

            order_channel = await guild.create_text_channel(
                name=channel_name,
                overwrites=overwrites,
                topic=f"Pedido de {user} | {product['name']}"
            )

            embed = discord.Embed(
                title="🛒 Pedido iniciado",
                description=(
                    f"Olá, {user.mention}!\n\n"
                    "**DETALHES DO PEDIDO**\n\n"
                    f"**Produto:** {product['name']}\n"
                    f"**Valor:** {product['price']}\n\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    "Seu pedido foi criado com sucesso!\n\n"
                    "Aguarde as instruções de pagamento "
                    "da equipe da MTZX STORE."
                ),
                color=STORE_COLOR
            )

            embed.set_footer(
                text="MTZX STORE • Atendimento de compras"
            )

            await order_channel.send(
                content=user.mention,
                embed=embed,
                allowed_mentions=discord.AllowedMentions(
                    users=True
                )
            )

            await interaction.followup.send(
                f"Seu pedido foi criado: {order_channel.mention}",
                ephemeral=True
            )

        except discord.Forbidden:

            await interaction.followup.send(
                "Não tenho permissão para criar canais. "
                "Verifique as permissões do bot.",
                ephemeral=True
            )

        except discord.HTTPException as error:

            print(f"Erro ao criar pedido: {error}")

            await interaction.followup.send(
                "Não foi possível criar seu pedido. Tente novamente.",
                ephemeral=True
            )


# =====================================================
# REGISTRO DOS BOTÕES PERSISTENTES
# =====================================================

def register_store_views():

    bot.add_view(CategoryView())

    for category_key, category in CATEGORIES.items():

        if category["products"]:
            bot.add_view(ProductView(category_key))


# =====================================================
# COMANDO /PRODUTOS
# =====================================================

@bot.tree.command(
    name="produtos",
    description="Publica a vitrine oficial da MTZX STORE"
)
@app_commands.default_permissions(manage_guild=True)
async def produtos(interaction: discord.Interaction):

    if interaction.guild is None:
        await interaction.response.send_message(
            "Este comando só pode ser usado em um servidor.",
            ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True)

    guild = interaction.guild

    try:

        store_channel = discord.utils.get(
            guild.text_channels,
            name=STORE_CHANNEL_NAME
        )

        if store_channel is None:

            store_channel = await guild.create_text_channel(
                name=STORE_CHANNEL_NAME,
                topic="Vitrine oficial da MTZX STORE"
            )

        async with db_pool.acquire() as connection:

            saved_panel = await connection.fetchrow("""
                SELECT channel_id, message_id
                FROM store_panels
                WHERE guild_id = $1
            """, str(guild.id))

        panel_message = None

        if saved_panel and saved_panel["channel_id"] == str(
            store_channel.id
        ):

            try:
                panel_message = await store_channel.fetch_message(
                    int(saved_panel["message_id"])
                )

            except discord.NotFound:
                panel_message = None

        if panel_message:

            await panel_message.edit(
                embed=create_store_embed(),
                view=CategoryView()
            )

        else:

            panel_message = await store_channel.send(
                embed=create_store_embed(),
                view=CategoryView()
            )

        async with db_pool.acquire() as connection:

            await connection.execute("""
                INSERT INTO store_panels (
                    guild_id,
                    channel_id,
                    message_id
                )
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id)
                DO UPDATE SET
                    channel_id = EXCLUDED.channel_id,
                    message_id = EXCLUDED.message_id
            """,
                str(guild.id),
                str(store_channel.id),
                str(panel_message.id)
            )

        await interaction.followup.send(
            f"✦ Vitrine publicada em {store_channel.mention}!",
            ephemeral=True
        )

    except discord.Forbidden:

        await interaction.followup.send(
            "O bot não possui permissão para criar canais ou enviar mensagens.",
            ephemeral=True
        )

    except Exception as error:

        print(f"Erro na vitrine: {error}")

        await interaction.followup.send(
            "Ocorreu um erro ao publicar a vitrine. "
            "Consulte os logs do Railway.",
            ephemeral=True
        )


# =====================================================
# BOAS-VINDAS
# =====================================================

@bot.event
async def on_member_join(member: discord.Member):

    if not config["welcome_enabled"]:
        return

    channel_id = config["welcome_channel_id"]

    if not channel_id:
        return

    channel = member.guild.get_channel(int(channel_id))

    if channel is None:
        return

    message = config["welcome_message"]

    message = message.replace(
        "{user}", member.mention
    ).replace(
        "{server}", member.guild.name
    )

    try:

        await channel.send(
            message,
            allowed_mentions=discord.AllowedMentions(users=True)
        )

    except discord.Forbidden:
        print("Sem permissão para enviar boas-vindas")


# =====================================================
# COMANDO /PING
# =====================================================

@bot.tree.command(
    name="ping",
    description="Verifica a latência do bot"
)
async def ping(interaction: discord.Interaction):

    latency = round(bot.latency * 1000)

    await interaction.response.send_message(
        f"Pong! 🏓 {latency}ms"
    )


# =====================================================
# COMANDO /SAY
# =====================================================

@bot.tree.command(
    name="say",
    description="Faz o bot enviar uma mensagem"
)
@app_commands.default_permissions(manage_messages=True)
async def say(
    interaction: discord.Interaction,
    mensagem: str
):

    await interaction.response.send_message(
        "Mensagem enviada!",
        ephemeral=True
    )

    await interaction.channel.send(
        mensagem,
        allowed_mentions=discord.AllowedMentions.none()
    )


# =====================================================
# COMANDO /STATUS
# =====================================================

@bot.tree.command(
    name="status",
    description="Mostra o status oficial do MTZX"
)
async def status_command(interaction: discord.Interaction):

    memory = get_memory()
    percent = memory["percent"]
    latency = round(bot.latency * 1000)

    embed = discord.Embed(
        title="⚜️ MTZX",
        description=(
            "〽️ Sistema Oficial\n"
            "⚡ DEV - MTZXPY\n"
            "📱 discord • Android\n\n"
            "╰─➤\n\n"
            "**NÚCLEO:** 58/58 rodando ✅\n"
            "**STATUS:** 🟢 online\n\n"
            f"**Memória:** {memory_bar(percent)} "
            f"{percent:.2f}% de 100%\n"
            f"**RAM do processo:** {memory['used_mb']} MB\n"
            f"**Latência:** {latency} ms\n\n"
            "© MTZXPY"
        ),
        color=discord.Color.green()
    )

    await interaction.response.send_message(embed=embed)


# =====================================================
# COMANDO /HELP
# =====================================================

@bot.tree.command(
    name="help",
    description="Mostra os comandos disponíveis"
)
async def help_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="✦ MTZX STORE | AJUDA",
        description=(
            "`/ping` — Verifica a latência do bot.\n"
            "`/say` — Envia uma mensagem personalizada.\n"
            "`/status` — Mostra o status do sistema.\n"
            "`/help` — Mostra esta lista.\n"
            "`/produtos` — Abre o painel da loja."
        ),
        color=discord.Color.purple()
    )

    embed.set_footer(text="© MTZX STORE")
    await interaction.response.send_message(
        embed=embed,
        ephemeral=True
    )
