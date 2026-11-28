import os
import asyncio
import secrets
from contextlib import asynccontextmanager
from typing import Optional

import asyncpg
import discord
from discord import app_commands
from discord.ext import commands
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field


# ============================================================
# CONFIGURAÇÕES
# ============================================================

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
API_KEY = os.getenv("BOTCONTROL_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
STORE_OWNER_ID = os.getenv("STORE_OWNER_ID")
STORE_BANNER_URL = os.getenv("STORE_BANNER_URL")

if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN não configurada no Railway.")

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True

db_pool: Optional[asyncpg.Pool] = None
welcome_settings = {}


# ============================================================
# CATEGORIAS
# ============================================================

CATALOG = {
    "cursos": {
        "title": "P. Cursos",
        "description": "Cursos digitais para aprender e evoluir.",
    },
    "bots": {
        "title": "P. Bots",
        "description": "Bots e soluções para servidores Discord.",
    },
    "servicos": {
        "title": "P. Serviços",
        "description": "Serviços para organizar seu servidor.",
    },
    "assinaturas": {
        "title": "P. Assinaturas",
        "description": "Planos de assinatura.",
    },
    "hospedagem": {
        "title": "P. Hospedagem",
        "description": "Opções de hospedagem.",
    },
}

VALID_CATEGORIES = set(CATALOG)


# ============================================================
# PRODUTOS INICIAIS
# ============================================================

DEFAULT_PRODUCTS = [
    {
        "product_id": "curso_python",
        "category": "cursos",
        "name": "Curso Python",
        "price": "R$ 9,99",
        "description": "Curso de programação em Python.",
    },
    {
        "product_id": "curso_completo",
        "category": "cursos",
        "name": "Curso completo",
        "price": "R$ 24,99",
        "description": "Pacote de cursos de programação.",
    },
    {
        "product_id": "curso_bot",
        "category": "cursos",
        "name": "Curso criar bot",
        "price": "R$ 7,99",
        "description": "Aprenda os fundamentos para criar bots.",
    },
    {
        "product_id": "bot_loja",
        "category": "bots",
        "name": "Meu bot loja completo",
        "price": "R$ 3,60",
        "description": "Bot de loja com catálogo e pedidos.",
    },
    {
        "product_id": "bot_personalizado",
        "category": "bots",
        "name": "Criação de bot personalizado",
        "price": "Sob orçamento",
        "description": "Bot desenvolvido conforme sua necessidade.",
    },
    {
        "product_id": "servidor_discord",
        "category": "servicos",
        "name": "Criar servidor Discord",
        "price": "R$ 1,50",
        "description": "Configuração inicial de servidor Discord.",
    },
    {
        "product_id": "basic",
        "category": "assinaturas",
        "name": "Basic",
        "price": "R$ 4,99/mês",
        "description": "Plano Basic.",
    },
    {
        "product_id": "premium",
        "category": "assinaturas",
        "name": "Premium",
        "price": "R$ 9,99/mês",
        "description": "Plano Premium.",
    },
    {
        "product_id": "elite",
        "category": "assinaturas",
        "name": "Elite",
        "price": "R$ 19,99/mês",
        "description": "Plano Elite.",
    },
]


# ============================================================
# BANCO DE DADOS
# ============================================================

async def setup_database():
    global db_pool

    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurada no Railway.")

    db_pool = await asyncpg.create_pool(
        DATABASE_URL,
        min_size=1,
        max_size=5,
    )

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

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS store_products (
                product_id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                name TEXT NOT NULL,
                price TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        # Importa os produtos antigos sem substituir os existentes.
        for product in DEFAULT_PRODUCTS:
            await conn.execute("""
                INSERT INTO store_products
                    (product_id, category, name, price, description)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (product_id) DO NOTHING
            """,
                product["product_id"],
                product["category"],
                product["name"],
                product["price"],
                product["description"],
            )

    print("Banco de dados conectado.")
    print("Tabela de produtos pronta.")


async def get_products(category: Optional[str] = None):
    if not db_pool:
        return []

    async with db_pool.acquire() as conn:
        if category:
            rows = await conn.fetch("""
                SELECT product_id, category, name, price,
                       description, active
                FROM store_products
                WHERE category = $1 AND active = TRUE
                ORDER BY name
            """, category)
        else:
            rows = await conn.fetch("""
                SELECT product_id, category, name, price,
                       description, active
                FROM store_products
                WHERE active = TRUE
                ORDER BY category, name
            """)

    return [dict(row) for row in rows]


async def get_product(product_id: str):
    if not db_pool:
        return None

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT product_id, category, name, price,
                   description, active
            FROM store_products
            WHERE product_id = $1 AND active = TRUE
        """, product_id)

    return dict(row) if row else None


# ============================================================
# CONFIGURAÇÃO DE BOAS-VINDAS
# ============================================================

async def get_welcome_config(guild_id: int):
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT welcome_channel_id, welcome_message
                FROM bot_config
                WHERE guild_id = $1
            """, guild_id)

        if row:
            return {
                "channel_id": row["welcome_channel_id"],
                "message": row["welcome_message"],
            }

        return None

    return welcome_settings.get(guild_id)


async def save_welcome_config(
    guild_id: int,
    channel_id: int,
    message: str,
):
    welcome_settings[guild_id] = {
        "channel_id": channel_id,
        "message": message,
    }

    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO bot_config
                    (guild_id, welcome_channel_id, welcome_message)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id) DO UPDATE SET
                    welcome_channel_id = EXCLUDED.welcome_channel_id,
                    welcome_message = EXCLUDED.welcome_message
            """, guild_id, channel_id, message)


# ============================================================
# EMBEDS DA LOJA
# ============================================================

def store_embed():
    embed = discord.Embed(
        title="✦ MTZX STORE",
        description=(
            "Bem-vindo à nossa loja!\n\n"
            "Escolha uma categoria abaixo para conferir "
            "os produtos e iniciar seu pedido."
        ),
        color=discord.Color.from_rgb(112, 55, 190),
    )

    if STORE_BANNER_URL:
        embed.set_image(url=STORE_BANNER_URL)

    embed.set_footer(text="MTZX STORE • Qualidade e confiança")
    return embed


def category_embed(category_id: str, products: list):
    category = CATALOG[category_id]

    embed = discord.Embed(
        title=f"✦ {category['title']}",
        description=category["description"],
        color=discord.Color.from_rgb(112, 55, 190),
    )

    if products:
        for product in products[:25]:
            embed.add_field(
                name=product["name"][:256],
                value=(
                    f"**Preço:** {product['price']}\n"
                    f"{product['description'] or 'Sem descrição.'}"
                )[:1024],
                inline=False,
            )
    else:
        embed.add_field(
            name="Em breve",
            value="Ainda não há produtos nesta categoria.",
            inline=False,
        )

    if STORE_BANNER_URL:
        embed.set_thumbnail(url=STORE_BANNER_URL)

    embed.set_footer(text="MTZX STORE • Selecione um produto")
    return embed


# ============================================================
# CRIAÇÃO DE PEDIDOS
# ============================================================

async def create_order(
    interaction: discord.Interaction,
    product_id: str,
):
    product = await get_product(product_id)
    guild = interaction.guild

    if product is None or guild is None:
        await interaction.response.send_message(
            "Produto indisponível ou servidor inválido.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(
        ephemeral=True,
        thinking=True,
    )

    bot_member = guild.me

    if bot_member is None and bot.user:
        bot_member = guild.get_member(bot.user.id)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False
        ),
        interaction.user: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
        ),
    }

    if bot_member:
        overwrites[bot_member] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            manage_channels=True,
            read_message_history=True,
        )

    if guild.owner:
        overwrites[guild.owner] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
        )

    if STORE_OWNER_ID and STORE_OWNER_ID.isdigit():
        owner = guild.get_member(int(STORE_OWNER_ID))

        if owner:
            overwrites[owner] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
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
            topic=(
                f"Pedido de {interaction.user} | "
                f"Produto: {product['name']}"
            ),
            reason="Abertura de pedido MTZX STORE",
        )

        embed = discord.Embed(
            title="✦ Novo pedido • MTZX STORE",
            description=(
                f"**Cliente:** {interaction.user.mention}\n"
                f"**Produto:** {product['name']}\n"
                f"**Preço:** {product['price']}\n\n"
                "A equipe da loja dará continuidade "
                "ao atendimento por aqui."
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
            f"Seu pedido foi criado: {channel.mention}",
            ephemeral=True,
        )

    except discord.Forbidden:
        await interaction.followup.send(
            "Não tenho permissão para criar canais. "
            "Verifique as permissões do bot.",
            ephemeral=True,
        )

    except Exception as error:
        print(f"Erro ao criar pedido: {error}")

        await interaction.followup.send(
            "Ocorreu um erro ao criar seu pedido.",
            ephemeral=True,
        )


# ============================================================
# BOTÕES DA LOJA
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

            async def callback(
                interaction: discord.Interaction,
                cid=category_id,
            ):
                products = await get_products(cid)

                view = CategoryProductsView(products)

                await interaction.response.send_message(
                    embed=category_embed(cid, products),
                    view=view,
                    ephemeral=True,
                )

            button.callback = callback
            self.add_item(button)


class CategoryProductsView(discord.ui.View):
    def __init__(self, products: list):
        super().__init__(timeout=180)

        for product in products[:25]:
            product_id = product["product_id"]
            product_name = product["name"]

            button = discord.ui.Button(
                label=f"Comprar • {product_name}"[:80],
                style=discord.ButtonStyle.success,
                custom_id=f"mtzx:buy:{product_id}",
            )

            button.callback = self.make_callback(product_id)
            self.add_item(button)

    def make_callback(self, product_id: str):
        async def callback(interaction: discord.Interaction):
            await create_order(interaction, product_id)

        return callback


# ============================================================
# BOT DISCORD
# ============================================================

class MTZXBot(commands.Bot):
    async def setup_hook(self):
        self.add_view(StoreView())

        try:
            synced = await self.tree.sync()
            print(f"{len(synced)} comandos slash sincronizados.")
        except Exception as error:
            print(f"Erro ao sincronizar comandos: {error}")


bot = MTZXBot(
    command_prefix="!",
    intents=intents,
)


@bot.event
async def on_ready():
    print(f"Bot conectado como {bot.user}.")


@bot.event
async def on_member_join(member: discord.Member):
    config = await get_welcome_config(member.guild.id)

    if not config or not config.get("channel_id"):
        return

    channel = member.guild.get_channel(
        int(config["channel_id"])
    )

    if channel is None:
        return

    message = config.get("message") or "Bem-vindo(a), {mention}!"

    message = message.replace("{mention}", member.mention)
    message = message.replace("{user}", str(member))
    message = message.replace("{server}", member.guild.name)

    try:
        await channel.send(message)
    except discord.Forbidden:
        print("Sem permissão no canal de boas-vindas.")


# ============================================================
# COMANDOS SLASH
# ============================================================

@bot.tree.command(
    name="ping",
    description="Verifica a conexão do bot.",
)
async def ping(interaction: discord.Interaction):
    latency = round(bot.latency * 1000)

    await interaction.response.send_message(
        f"🏓 Pong! Latência: **{latency} ms**",
        ephemeral=True,
    )


@bot.tree.command(
    name="say",
    description="Faz o bot enviar uma mensagem.",
)
@app_commands.describe(
    mensagem="Mensagem que o bot deverá enviar."
)
async def say(
    interaction: discord.Interaction,
    mensagem: str,
):
    if not interaction.user.guild_permissions.manage_messages:
        await interaction.response.send_message(
            "Você precisa da permissão Gerenciar mensagens.",
            ephemeral=True,
        )
        return

    await interaction.response.send_message(
        "Mensagem enviada.",
        ephemeral=True,
    )

    if interaction.channel:
        await interaction.channel.send(mensagem)


@bot.tree.command(
    name="help",
    description="Mostra os comandos disponíveis.",
)
async def help_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="✦ MTZX STORE • Ajuda",
        description="Comandos disponíveis:",
        color=discord.Color.from_rgb(112, 55, 190),
    )

    embed.add_field(
        name="/ping",
        value="Verifica a latência do bot.",
        inline=False,
    )
    embed.add_field(
        name="/say",
        value="Envia uma mensagem pelo bot.",
        inline=False,
    )
    embed.add_field(
        name="/status",
        value="Mostra o estado do bot.",
        inline=False,
    )
    embed.add_field(
        name="/produtos",
        value="Publica o painel da loja.",
        inline=False,
    )

    embed.set_footer(text="MTZX STORE")

    await interaction.response.send_message(
        embed=embed,
        ephemeral=True,
    )


@bot.tree.command(
    name="status",
    description="Mostra o estado do bot.",
)
async def status_command(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"🟢 Online • Latência: **{round(bot.latency * 1000)} ms**",
        ephemeral=True,
    )


@bot.tree.command(
    name="produtos",
    description="Publica o painel de produtos da loja.",
)
@app_commands.guild_only()
async def produtos(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message(
            "Você precisa da permissão Gerenciar servidor.",
            ephemeral=True,
        )
        return

    guild = interaction.guild

    channel = discord.utils.get(
        guild.text_channels,
        name="🛍️・loja",
    )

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
        await channel.send(
            embed=store_embed(),
            view=StoreView(),
        )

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


class ProductInput(BaseModel):
    product_id: str = Field(min_length=1, max_length=80)
    category: str
    name: str = Field(min_length=1, max_length=100)
    price: str = Field(min_length=1, max_length=50)
    description: str = Field(default="", max_length=1000)
    active: bool = True


def check_api_key(key: Optional[str]):
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="BOTCONTROL_API_KEY não está configurada.",
        )

    if not key or not secrets.compare_digest(key, API_KEY):
        raise HTTPException(
            status_code=401,
            detail="API key inválida.",
        )


def require_database():
    if not db_pool:
        raise HTTPException(
            status_code=503,
            detail="Banco de dados indisponível.",
        )


def validate_category(category: str):
    if category not in VALID_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail="Categoria inválida.",
        )


# ============================================================
# LIFESPAN
# ============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    await setup_database()

    bot_task = asyncio.create_task(
        bot.start(DISCORD_TOKEN)
    )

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


app = FastAPI(
    title="MTZX STORE Bot API",
    version="2.0.0",
    lifespan=lifespan,
)


# ============================================================
# ROTAS GERAIS
# ============================================================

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
        "latency_ms": (
            round(bot.latency * 1000)
            if bot.is_ready()
            else None
        ),
    }


# ============================================================
# API DE BOAS-VINDAS
# ============================================================

@app.get("/config/welcome")
async def get_welcome(
    guild_id: int,
    x_api_key: Optional[str] = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    check_api_key(x_api_key)

    config = await get_welcome_config(guild_id)

    return {
        "guild_id": guild_id,
        "config": config,
    }


@app.put("/config/welcome")
async def put_welcome(
    config: WelcomeConfig,
    x_api_key: Optional[str] = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    check_api_key(x_api_key)

    if not bot.get_guild(config.guild_id):
        raise HTTPException(
            status_code=404,
            detail="Servidor não encontrado pelo bot.",
        )

    await save_welcome_config(
        config.guild_id,
        config.channel_id,
        config.message,
    )

    return {
        "success": True,
        "message": "Configuração de boas-vindas salva.",
    }


# ============================================================
# API DE PRODUTOS
# ============================================================

@app.get("/products")
async def list_products(
    x_api_key: Optional[str] = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    check_api_key(x_api_key)
    require_database()

    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT product_id, category, name, price,
                   description, active
            FROM store_products
            ORDER BY category, name
        """)

    return [dict(row) for row in rows]


@app.get("/products/{product_id}")
async def get_product_api(
    product_id: str,
    x_api_key: Optional[str] = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    check_api_key(x_api_key)
    require_database()

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT product_id, category, name, price,
                   description, active
            FROM store_products
            WHERE product_id = $1
        """, product_id)

    if not row:
        raise HTTPException(
            status_code=404,
            detail="Produto não encontrado.",
        )

    return dict(row)


@app.post("/products")
async def create_product(
    product: ProductInput,
    x_api_key: Optional[str] = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    check_api_key(x_api_key)
    require_database()
    validate_category(product.category)

    async with db_pool.acquire() as conn:
        try:
            await conn.execute("""
                INSERT INTO store_products
                    (product_id, category, name, price,
                     description, active)
                VALUES ($1, $2, $3, $4, $5, $6)
            """,
                product.product_id,
                product.category,
                product.name,
                product.price,
                product.description,
                product.active,
            )

        except asyncpg.UniqueViolationError:
            raise HTTPException(
                status_code=409,
                detail="Já existe um produto com esse ID.",
            )

    return {
        "success": True,
        "message": "Produto cadastrado.",
        "product_id": product.product_id,
    }


@app.put("/products/{product_id}")
async def update_product(
    product_id: str,
    product: ProductInput,
    x_api_key: Optional[str] = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    check_api_key(x_api_key)
    require_database()
    validate_category(product.category)

    async with db_pool.acquire() as conn:
        result = await conn.execute("""
            UPDATE store_products
            SET category = $2,
                name = $3,
                price = $4,
                description = $5,
                active = $6,
                updated_at = NOW()
            WHERE product_id = $1
        """,
            product_id,
            product.category,
            product.name,
            product.price,
            product.description,
            product.active,
        )

    if result == "UPDATE 0":
        raise HTTPException(
            status_code=404,
            detail="Produto não encontrado.",
        )

    return {
        "success": True,
        "message": "Produto atualizado.",
    }


@app.delete("/products/{product_id}")
async def delete_product(
    product_id: str,
    x_api_key: Optional[str] = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    check_api_key(x_api_key)
    require_database()

    async with db_pool.acquire() as conn:
        result = await conn.execute("""
            DELETE FROM store_products
            WHERE product_id = $1
        """, product_id)

    if result == "DELETE 0":
        raise HTTPException(
            status_code=404,
            detail="Produto não encontrado.",
        )

    return {
        "success": True,
        "message": "Produto excluído.",
    }
