import os
import asyncio
from contextlib import asynccontextmanager
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
import asyncpg


# ============================================================
# CONFIGURAÇÕES
# ============================================================

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
API_KEY = os.getenv("BOTCONTROL_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
STORE_OWNER_ID = os.getenv("STORE_OWNER_ID")
STORE_BANNER_URL = os.getenv("STORE_BANNER_URL")

if not DISCORD_TOKEN:
    raise RuntimeError("A variável DISCORD_TOKEN não foi configurada no Railway.")

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True


# ============================================================
# CATÁLOGO DA LOJA
# ============================================================

CATALOG = {
    "cursos": {
        "title": "P. Cursos",
        "description": "Cursos digitais para aprender e evoluir.",
        "products": {
            "curso_python": {
                "name": "Curso Python",
                "price": "R$ 9,99",
                "description": "Curso de programação em Python."
            },
            "curso_completo": {
                "name": "Curso completo (todas as linguagens)",
                "price": "R$ 24,99",
                "description": "Pacote de cursos de programação."
            },
            "curso_bot": {
                "name": "Curso criar bot",
                "price": "R$ 7,99",
                "description": "Aprenda os fundamentos para criar bots."
            },
        },
    },
    "bots": {
        "title": "P. Bots",
        "description": "Bots e soluções para servidores Discord.",
        "products": {
            "bot_loja": {
                "name": "Meu bot loja completo",
                "price": "R$ 3,60",
                "description": "Bot de loja com catálogo e pedidos."
            },
            "bot_personalizado": {
                "name": "Criação de bot personalizado",
                "price": "Sob orçamento",
                "description": "Bot desenvolvido conforme sua necessidade."
            },
        },
    },
    "servicos": {
        "title": "P. Serviços",
        "description": "Serviços para organizar seu servidor.",
        "products": {
            "servidor_discord": {
                "name": "Criar servidor Discord",
                "price": "R$ 1,50",
                "description": "Configuração inicial de servidor Discord."
            },
        },
    },
    "assinaturas": {
        "title": "P. Assinaturas",
        "description": "Planos de assinatura.",
        "products": {
            "basic": {
                "name": "Basic",
                "price": "R$ 4,99/mês",
                "description": "Plano Basic."
            },
            "premium": {
                "name": "Premium",
                "price": "R$ 9,99/mês",
                "description": "Plano Premium."
            },
            "elite": {
                "name": "Elite",
                "price": "R$ 19,99/mês",
                "description": "Plano Elite."
            },
        },
    },
    "hospedagem": {
        "title": "P. Hospedagem",
        "description": "Opções de hospedagem. Consulte a disponibilidade.",
        "products": {},
    },
}


def all_products():
    result = {}
    for category in CATALOG.values():
        result.update(category["products"])
    return result


PRODUCTS = all_products()


def store_embed():
    embed = discord.Embed(
        title="✦ MTZX STORE",
        description=(
            "Bem-vindo à nossa loja!\n"
            "Escolha uma categoria abaixo para conferir os produtos "
            "e iniciar seu pedido."
        ),
        color=discord.Color.from_rgb(112, 55, 190),
    )
    if STORE_BANNER_URL:
        embed.set_image(url=STORE_BANNER_URL)
    embed.set_footer(text="MTZX STORE • Qualidade e confiança")
    return embed


def category_embed(category_id: str):
    category = CATALOG[category_id]
    embed = discord.Embed(
        title=f"✦ {category['title']}",
        description=category["description"],
        color=discord.Color.from_rgb(112, 55, 190),
    )
    if category["products"]:
        for product in category["products"].values():
            embed.add_field(
                name=product["name"],
                value=f"**Preço:** {product['price']}\n{product['description']}",
                inline=False,
            )
    else:
        embed.add_field(
            name="Em breve",
            value="Ainda não há produtos cadastrados nesta categoria.",
            inline=False,
        )
    if STORE_BANNER_URL:
        embed.set_thumbnail(url=STORE_BANNER_URL)
    embed.set_footer(text="MTZX STORE • Selecione um produto para continuar")
    return embed


# ============================================================
# BANCO DE DADOS E CONFIGURAÇÕES
# ============================================================

db_pool: Optional[asyncpg.Pool] = None
welcome_settings = {}


async def setup_database():
    global db_pool
    if not DATABASE_URL:
        print("DATABASE_URL não configurada; usando configurações temporárias.")
        return

    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_config (
                guild_id BIGINT PRIMARY KEY,
                welcome_channel_id BIGINT,
                welcome_message TEXT
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS store_panels (
                guild_id BIGINT PRIMARY KEY,
                channel_id BIGINT NOT NULL,
                message_id BIGINT
            )
        """)
    print("Banco de dados conectado.")


async def get_welcome_config(guild_id: int):
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT welcome_channel_id, welcome_message "
                "FROM bot_config WHERE guild_id = $1",
                guild_id,
            )
        if row:
            return {
                "channel_id": row["welcome_channel_id"],
                "message": row["welcome_message"],
            }
        return None
    return welcome_settings.get(guild_id)


async def save_welcome_config(guild_id: int, channel_id: int, message: str):
    welcome_settings[guild_id] = {
        "channel_id": channel_id,
        "message": message,
    }
    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO bot_config (guild_id, welcome_channel_id, welcome_message)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id) DO UPDATE SET
                    welcome_channel_id = EXCLUDED.welcome_channel_id,
                    welcome_message = EXCLUDED.welcome_message
            """, guild_id, channel_id, message)


# ============================================================
# BOT DISCORD
# ============================================================

class MTZXBot(commands.Bot):
    async def setup_hook(self):
        self.add_view(StoreView())
        for product_id in PRODUCTS:
            self.add_view(ProductView(product_id))
        try:
            synced = await self.tree.sync()
            print(f"{len(synced)} comandos de barra sincronizados.")
        except Exception as error:
            print(f"Erro ao sincronizar comandos: {error}")


bot = MTZXBot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    print(f"Bot conectado como {bot.user}.")


@bot.event
async def on_member_join(member: discord.Member):
    config = await get_welcome_config(member.guild.id)
    if not config or not config.get("channel_id"):
        return

    channel = member.guild.get_channel(int(config["channel_id"]))
    if channel is None:
        return

    message = config.get("message") or "Bem-vindo(a), {mention}!"
    message = message.replace("{mention}", member.mention)
    message = message.replace("{user}", str(member))
    message = message.replace("{server}", member.guild.name)

    try:
        await channel.send(message)
    except discord.Forbidden:
        print("Sem permissão para enviar mensagem no canal de boas-vindas.")


# ============================================================
# VIEWS E BOTÕES DA LOJA
# ============================================================

class StoreView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

        buttons = [
            ("P. Cursos", "cursos", discord.ButtonStyle.primary),
            ("P. Bots", "bots", discord.ButtonStyle.primary),
            ("P. Serviços", "servicos", discord.ButtonStyle.primary),
            ("P. Assinaturas", "assinaturas", discord.ButtonStyle.success),
            ("P. Hospedagem", "hospedagem", discord.ButtonStyle.secondary),
        ]

        for label, category_id, style in buttons:
            button = discord.ui.Button(
                label=label,
                style=style,
                custom_id=f"mtzx:category:{category_id}",
            )

            async def callback(interaction: discord.Interaction, cid=category_id):
                category = CATALOG[cid]
                if not category["products"]:
                    await interaction.response.send_message(
                        "Esta categoria ainda não possui produtos cadastrados.",
                        ephemeral=True,
                    )
                    return

                view = CategoryProductsView(cid)
                await interaction.response.send_message(
                    embed=category_embed(cid),
                    view=view,
                    ephemeral=True,
                )

            button.callback = callback
            self.add_item(button)


class CategoryProductsView(discord.ui.View):
    def __init__(self, category_id: str):
        super().__init__(timeout=180)
        for product_id in CATALOG[category_id]["products"]:
            product = PRODUCTS[product_id]
            button = discord.ui.Button(
                label=f"Comprar • {product['name'][: fifty_chars]}",
                style=discord.ButtonStyle.success,
                custom_id=f"mtzx:buy:{product_id}",
            )
            button.callback = self.make_callback(product_id)
            self.add_item(button)

    def make_callback(self, product_id: str):
        async def callback(interaction: discord.Interaction):
            await create_order(interaction, product_id)
        return callback


# Keep labels within Discord's 80-character limit.
fifty_chars = 50


class ProductView(discord.ui.View):
    def __init__(self, product_id: str):
        super().__init__(timeout=None)
        self.product_id = product_id
        button = discord.ui.Button(
            label="Finalizar pedido",
            style=discord.ButtonStyle.success,
            custom_id=f"mtzx:order:{product_id}",
        )
        button.callback = self.buy
        self.add_item(button)

    async def buy(self, interaction: discord.Interaction):
        await create_order(interaction, self.product_id)


async def create_order(interaction: discord.Interaction, product_id: str):
    product = PRODUCTS.get(product_id)
    guild = interaction.guild
    if product is None or guild is None:
        await interaction.response.send_message(
            "Não foi possível iniciar este pedido neste servidor.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    bot_member = guild.me
    if bot_member is None:
        bot_member = guild.get_member(bot.user.id)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        interaction.user: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        ),
    }

    if bot_member:
        overwrites[bot_member] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, manage_channels=True,
            read_message_history=True
        )

    if guild.owner:
        overwrites[guild.owner] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        )

    if STORE_OWNER_ID and STORE_OWNER_ID.isdigit():
        owner = guild.get_member(int(STORE_OWNER_ID))
        if owner:
            overwrites[owner] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )

    safe_name = "".join(
        char.lower() if char.isalnum() else "-"
        for char in interaction.user.display_name
    ).strip("-")
    safe_name = (safe_name or "cliente")[:20]
    channel_name = f"pedido-{safe_name}"

    try:
        channel = await guild.create_text_channel(
            name=channel_name,
            overwrites=overwrites,
            topic=f"Pedido de {interaction.user} | Produto: {product['name']}",
            reason="Abertura de pedido na MTZX STORE",
        )
        embed = discord.Embed(
            title="✦ Novo pedido • MTZX STORE",
            description=(
                f"**Cliente:** {interaction.user.mention}\n"
                f"**Produto:** {product['name']}\n"
                f"**Preço:** {product['price']}\n\n"
                "A equipe da loja dará continuidade ao atendimento por aqui."
            ),
            color=discord.Color.from_rgb(112, 55, 190),
        )
        if STORE_BANNER_URL:
            embed.set_thumbnail(url=STORE_BANNER_URL)
        await channel.send(
            content=interaction.user.mention,
            embed=embed,
        )
        await interaction.followup.send(
            f"Seu canal de pedido foi criado: {channel.mention}",
            ephemeral=True,
        )
    except discord.Forbidden:
        await interaction.followup.send(
            "Não tenho permissão para criar canais. Verifique as permissões do bot.",
            ephemeral=True,
        )
    except Exception as error:
        print(f"Erro ao criar pedido: {error}")
        await interaction.followup.send(
            "Ocorreu um erro ao criar seu pedido. Tente novamente mais tarde.",
            ephemeral=True,
        )


# ============================================================
# COMANDOS SLASH
# ============================================================

@bot.tree.command(name="ping", description="Verifica a conexão do bot.")
async def ping(interaction: discord.Interaction):
    latency = round(bot.latency * 1000)
    await interaction.response.send_message(
        f"🏓 Pong! Latência: **{latency} ms**",
        ephemeral=True,
    )


@bot.tree.command(name="say", description="Faz o bot enviar uma mensagem.")
@app_commands.describe(mensagem="Mensagem que o bot deverá enviar.")
async def say(interaction: discord.Interaction, mensagem: str):
    if not interaction.user.guild_permissions.manage_messages:
        await interaction.response.send_message(
            "Você precisa da permissão Gerenciar mensagens para usar este comando.",
            ephemeral=True,
        )
        return
    await interaction.response.send_message("Mensagem enviada.", ephemeral=True)
    await interaction.channel.send(mensagem)


@bot.tree.command(name="help", description="Mostra os comandos disponíveis.")
async def help_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="✦ MTZX STORE • Ajuda",
        description="Comandos disponíveis:",
        color=discord.Color.from_rgb(112, 55, 190),
    )
    embed.add_field(name="/ping", value="Verifica a latência do bot.", inline=False)
    embed.add_field(name="/say", value="Envia uma mensagem pelo bot.", inline=False)
    embed.add_field(name="/status", value="Mostra o estado do bot.", inline=False)
    embed.add_field(name="/produtos", value="Publica o painel da loja.", inline=False)
    embed.set_footer(text="MTZX STORE")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="status", description="Mostra o estado do bot.")
async def status_command(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"🟢 Online • Latência: **{round(bot.latency * 1000)} ms**",
        ephemeral=True,
    )


@bot.tree.command(name="produtos", description="Publica o painel de produtos da loja.")
@app_commands.guild_only()
async def produtos(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message(
            "Você precisa da permissão Gerenciar servidor para publicar a loja.",
            ephemeral=True,
        )
        return

    guild = interaction.guild
    channel = discord.utils.get(guild.text_channels, name="🛍️・loja")

    if channel is None:
        try:
            channel = await guild.create_text_channel(
                "🛍️・loja",
                reason="Criação do canal da loja MTZX STORE",
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "Não tenho permissão para criar o canal da loja.",
                ephemeral=True,
            )
            return

    try:
        await channel.send(embed=store_embed(), view=StoreView())
        await interaction.response.send_message(
            f"Painel da loja publicado em {channel.mention}.",
            ephemeral=True,
        )
    except discord.Forbidden:
        await interaction.response.send_message(
            "Não tenho permissão para enviar mensagens nesse canal.",
            ephemeral=True,
        )


# ============================================================
# API FASTAPI
# ============================================================

class WelcomeConfig(BaseModel):
    guild_id: int
    channel_id: int
    message: str = "Bem-vindo(a), {mention}!"


def check_api_key(key: Optional[str]):
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="BOTCONTROL_API_KEY não está configurada.",
        )
    if key != API_KEY:
        raise HTTPException(status_code=401, detail="API key inválida.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await setup_database()
    bot_task = asyncio.create_task(bot.start(DISCORD_TOKEN))
    app.state.bot_task = bot_task
    try:
        yield
    finally:
        if not bot.is_closed():
            await bot.close()
        if not bot_task.done():
            bot_task.cancel()
            try:
                await bot_task
            except asyncio.CancelledError:
                pass
        if db_pool:
            await db_pool.close()


app = FastAPI(title="MTZX STORE Bot API", lifespan=lifespan)


@app.get("/")
async def home():
    return {
        "name": "MTZX STORE Bot API",
        "status": "online",
        "bot_ready": bot.is_ready(),
    }


@app.get("/status")
async def api_status():
    return {
        "status": "online",
        "bot_ready": bot.is_ready(),
        "latency_ms": round(bot.latency * 1000) if bot.is_ready() else None,
    }


@app.get("/config/welcome")
async def get_welcome(
    guild_id: int,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    check_api_key(x_api_key)
    config = await get_welcome_config(guild_id)
    return {"guild_id": guild_id, "config": config}


@app.put("/config/welcome")
async def put_welcome(
    config: WelcomeConfig,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    check_api_key(x_api_key)
    if not bot.get_guild(config.guild_id):
        raise HTTPException(status_code=404, detail="Servidor não encontrado pelo bot.")

    await save_welcome_config(
        config.guild_id,
        config.channel_id,
        config.message,
    )
    return {"success": True, "message": "Configuração de boas-vindas salva."}
