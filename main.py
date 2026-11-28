import os
import asyncio
import re
import secrets
import traceback
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import urlparse

import asyncpg
import discord
from discord import app_commands
from discord.ext import commands
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field


# ============================================================
# CONFIGURACOES
# ============================================================

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
API_KEY = os.getenv("BOTCONTROL_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
STORE_OWNER_ID = os.getenv("STORE_OWNER_ID")
STORE_BANNER_URL = os.getenv("STORE_BANNER_URL")
PIX_KEY = os.getenv("PIX_KEY")

if not DISCORD_TOKEN:
    raise RuntimeError("A variavel DISCORD_TOKEN nao foi configurada no Railway.")

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True

db_pool: Optional[asyncpg.Pool] = None
welcome_settings = {}


# ============================================================
# CATALOGO INICIAL
# ============================================================

CATALOG = {
    "cursos": {
        "title": "P. Cursos",
        "description": "Cursos digitais para aprender e evoluir.",
        "products": {
            "curso_python": {
                "name": "Curso Python",
                "price": "R$ 9,99",
                "description": "Curso de programacao em Python."
            },
            "curso_completo": {
                "name": "Curso completo (todas as linguagens)",
                "price": "R$ 24,99",
                "description": "Pacote de cursos de programacao."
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
        "description": "Bots e solucoes para servidores Discord.",
        "products": {
            "bot_loja": {
                "name": "Meu bot loja completo",
                "price": "R$ 3,60",
                "description": "Bot de loja com catalogo e pedidos."
            },
            "bot_personalizado": {
                "name": "Criacao de bot personalizado",
                "price": "Sob orcamento",
                "description": "Bot desenvolvido conforme sua necessidade."
            },
        },
    },
    "servicos": {
        "title": "P. Servicos",
        "description": "Servicos para organizar seu servidor.",
        "products": {
            "servidor_discord": {
                "name": "Criar servidor Discord",
                "price": "R$ 1,50",
                "description": "Configuracao inicial de servidor Discord."
            },
        },
    },
    "assinaturas": {
        "title": "P. Assinaturas",
        "description": "Planos de assinatura.",
        "products": {
            "basic": {
                "name": "Basic",
                "price": "R$ 4,99/mes",
                "description": "Plano Basic."
            },
            "premium": {
                "name": "Premium",
                "price": "R$ 9,99/mes",
                "description": "Plano Premium."
            },
            "elite": {
                "name": "Elite",
                "price": "R$ 19,99/mes",
                "description": "Plano Elite."
            },
        },
    },
    "hospedagem": {
        "title": "P. Hospedagem",
        "description": "Opcoes de hospedagem. Consulte a disponibilidade.",
        "products": {},
    },
}

CATEGORY_TITLES = {
    "cursos": "P. Cursos",
    "bots": "P. Bots",
    "servicos": "P. Servicos",
    "assinaturas": "P. Assinaturas",
    "hospedagem": "P. Hospedagem",
}
CATEGORY_DESCRIPTIONS = {
    "cursos": "Cursos digitais para aprender e evoluir.",
    "bots": "Bots e solucoes para servidores Discord.",
    "servicos": "Servicos para organizar seu servidor.",
    "assinaturas": "Planos de assinatura.",
    "hospedagem": "Opcoes de hospedagem. Consulte a disponibilidade.",
}
VALID_CATEGORIES = set(CATEGORY_TITLES)


# ============================================================
# BANCO DE DADOS
# ============================================================

async def setup_database():
    global db_pool

    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL nao configurada no Railway.")

    db_pool = await asyncpg.create_pool(
        DATABASE_URL, min_size=1, max_size=5, command_timeout=30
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
        await conn.execute("""
            ALTER TABLE store_products
            ADD COLUMN IF NOT EXISTS download_url TEXT
        """)
        # stock_unlimited=True significa infinito.
        # Se for False, stock representa as unidades restantes.
        await conn.execute("""
            ALTER TABLE store_products
            ADD COLUMN IF NOT EXISTS stock INTEGER NOT NULL DEFAULT 0
        """)
        await conn.execute("""
            ALTER TABLE store_products
            ADD COLUMN IF NOT EXISTS stock_unlimited BOOLEAN NOT NULL DEFAULT TRUE
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS store_orders (
                order_id TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                channel_id BIGINT NOT NULL,
                customer_id BIGINT NOT NULL,
                product_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                confirmed_at TIMESTAMPTZ,
                delivered_at TIMESTAMPTZ
            )
        """)

        for category_id, category in CATALOG.items():
            for product_id, product in category["products"].items():
                await conn.execute("""
                    INSERT INTO store_products
                        (product_id, category, name, price, description, active)
                    VALUES ($1, $2, $3, $4, $5, TRUE)
                    ON CONFLICT (product_id) DO NOTHING
                """, product_id, category_id, product["name"],
                    product["price"], product["description"])

    print("Banco de dados conectado e tabelas prontas.")


def stock_text(product):
    if product.get("stock_unlimited", True):
        return "Infinito"
    quantity = int(product.get("stock", 0))
    return "ESGOTADO" if quantity <= 0 else f"{quantity} unidade(s)"


async def fetch_products(category_id: Optional[str] = None, active_only: bool = True):
    if not db_pool:
        result = []
        for cat_id, category in CATALOG.items():
            if category_id and cat_id != category_id:
                continue
            for product_id, product in category["products"].items():
                result.append({
                    "product_id": product_id, "category": cat_id, **product,
                    "active": True, "download_url": None,
                    "stock": 0, "stock_unlimited": True,
                })
        return result

    conditions, values = [], []
    if category_id:
        values.append(category_id)
        conditions.append(f"category = ${len(values)}")
    if active_only:
        conditions.append("active = TRUE")
    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT product_id, category, name, price, description,
                   active, download_url, stock, stock_unlimited
            FROM store_products {where}
            ORDER BY name
        """, *values)
    return [dict(row) for row in rows]


async def fetch_product(product_id: str):
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT product_id, category, name, price, description,
                       active, download_url, stock, stock_unlimited
                FROM store_products
                WHERE product_id = $1 AND active = TRUE
            """, product_id)
        return dict(row) if row else None

    for product in await fetch_products():
        if product["product_id"] == product_id:
            return product
    return None


async def fetch_product_for_delivery(product_id: str):
    if not db_pool:
        return None
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT product_id, category, name, price, description,
                   active, download_url, stock, stock_unlimited
            FROM store_products WHERE product_id = $1
        """, product_id)
    return dict(row) if row else None


async def get_welcome_config(guild_id: int):
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT welcome_channel_id, welcome_message
                FROM bot_config WHERE guild_id = $1
            """, guild_id)
        if row:
            return {"channel_id": row["welcome_channel_id"], "message": row["welcome_message"]}
        return None
    return welcome_settings.get(guild_id)


async def save_welcome_config(guild_id: int, channel_id: int, message: str):
    welcome_settings[guild_id] = {"channel_id": channel_id, "message": message}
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
# EMBEDS
# ============================================================

def store_embed():
    embed = discord.Embed(
        title="✦ MTZX STORE",
        description=(
            "Bem-vindo a nossa loja!\n"
            "Escolha uma categoria abaixo para conferir os produtos "
            "e iniciar seu pedido."
        ),
        color=discord.Color.from_rgb(112, 55, 190),
    )
    if STORE_BANNER_URL:
        embed.set_image(url=STORE_BANNER_URL)
    embed.set_footer(text="MTZX STORE • Qualidade e confianca")
    return embed


def category_embed(category_id: str, products: list):
    embed = discord.Embed(
        title=f"✦ {CATEGORY_TITLES[category_id]}",
        description=CATEGORY_DESCRIPTIONS[category_id],
        color=discord.Color.from_rgb(112, 55, 190),
    )
    if products:
        for product in products[:25]:
            description = product.get("description") or "Consulte os detalhes no atendimento."
            value = (
                f"**Preco:** {product['price']}\n"
                f"**Estoque:** {stock_text(product)}\n{description}"
            )
            embed.add_field(name=product["name"][:256], value=value[:1024], inline=False)
    else:
        embed.add_field(
            name="Em breve",
            value="Ainda nao ha produtos cadastrados nesta categoria.",
            inline=False,
        )
    if STORE_BANNER_URL:
        embed.set_thumbnail(url=STORE_BANNER_URL)
    embed.set_footer(text="MTZX STORE • Selecione um produto para continuar")
    return embed


# ============================================================
# PAINEL DE CONFIGURACAO DO ESTOQUE
# ============================================================

def is_store_owner(user_id: int) -> bool:
    return bool(STORE_OWNER_ID and STORE_OWNER_ID.isdigit()
                and user_id == int(STORE_OWNER_ID))


class StockConfigModal(discord.ui.Modal):
    def __init__(self, product: dict):
        super().__init__(title="Configurar estoque")
        self.product_id = product["product_id"]

        current_stock = str(product.get("stock", 0))
        current_link = product.get("download_url") or ""

        self.quantity = discord.ui.TextInput(
            label="Quantidade (0 = infinito)",
            placeholder="Exemplo: 10 ou 0 para infinito",
            default=current_stock,
            min_length=1,
            max_length=9,
            required=True,
        )
        self.delivery_link = discord.ui.TextInput(
            label="Link de entrega",
            placeholder="https://seu-link.com/arquivo",
            default=current_link[:4000] if current_link else None,
            style=discord.TextStyle.paragraph,
            max_length=4000,
            required=True,
        )
        self.add_item(self.quantity)
        self.add_item(self.delivery_link)

    async def on_submit(self, interaction: discord.Interaction):
        if not is_store_owner(interaction.user.id):
            await interaction.response.send_message("Somente o responsavel da loja pode configurar o estoque.", ephemeral=True)
            return

        try:
            quantity = int(str(self.quantity.value).strip())
            if quantity < 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("Informe uma quantidade valida. Use 0 para estoque infinito.", ephemeral=True)
            return

        link = str(self.delivery_link.value).strip()
        parsed = urlparse(link)
        if parsed.scheme != "https" or not parsed.netloc:
            await interaction.response.send_message("O link precisa ser HTTPS e valido.", ephemeral=True)
            return

        if not db_pool:
            await interaction.response.send_message("Banco de dados indisponivel.", ephemeral=True)
            return

        unlimited = quantity == 0
        async with db_pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE store_products
                SET stock = $2,
                    stock_unlimited = $3,
                    download_url = $4,
                    updated_at = NOW()
                WHERE product_id = $1
            """, self.product_id, quantity, unlimited, link)

        if result == "UPDATE 0":
            await interaction.response.send_message("Produto nao encontrado.", ephemeral=True)
            return

        status = "Infinito" if unlimited else f"{quantity} unidade(s)"
        await interaction.response.send_message(
            f"✅ Estoque de **{self.product_id}** atualizado!\n"
            f"📦 Quantidade: **{status}**\n"
            "🔗 Link de entrega salvo.",
            ephemeral=True,
        )


class StockProductSelect(discord.ui.Select):
    def __init__(self, products: list):
        options = [
            discord.SelectOption(
                label=p["name"][:100],
                description=f"{p['product_id']} • Estoque: {stock_text(p)}"[:100],
                value=p["product_id"],
            )
            for p in products[:25]
        ]
        super().__init__(
            placeholder="Escolha o produto para configurar",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if not is_store_owner(interaction.user.id):
            await interaction.response.send_message("Apenas o responsavel pode configurar o estoque.", ephemeral=True)
            return
        product = await fetch_product_for_delivery(self.values[0])
        if not product:
            await interaction.response.send_message("Produto nao encontrado.", ephemeral=True)
            return
        await interaction.response.send_modal(StockConfigModal(product))


class StockProductSelectView(discord.ui.View):
    def __init__(self, products: list):
        super().__init__(timeout=120)
        self.add_item(StockProductSelect(products))


# ============================================================
# PEDIDOS E CONFIRMACAO DE PAGAMENTO
# ============================================================

class ConfirmPaymentView(discord.ui.View):
    def __init__(self, order_id: str):
        super().__init__(timeout=None)
        self.order_id = order_id
        button = discord.ui.Button(
            label="Confirmar pagamento e entregar",
            style=discord.ButtonStyle.success,
            emoji="✅",
            custom_id=f"mtzx:confirm:{order_id}",
        )
        button.callback = self.confirm_callback
        self.add_item(button)

    async def confirm_callback(self, interaction: discord.Interaction):
        if not is_store_owner(interaction.user.id):
            await interaction.response.send_message(
                "Voce nao tem autorizacao para confirmar este pagamento.",
                ephemeral=True,
            )
            return
        if not db_pool:
            await interaction.response.send_message("Banco de dados indisponivel.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        # Reserva a unidade atomicamente. Estoque infinito nao e decrementado.
        # A transacao impede duas confirmacoes de consumirem a mesma ultima unidade.
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                order = await conn.fetchrow("""
                    UPDATE store_orders
                    SET status = 'processing'
                    WHERE order_id = $1 AND status = 'pending'
                    RETURNING order_id, channel_id, customer_id, product_id
                """, self.order_id)

                if not order:
                    await interaction.followup.send(
                        "Este pedido ja foi confirmado, esta em processamento ou nao existe.",
                        ephemeral=True,
                    )
                    return

                product = await conn.fetchrow("""
                    UPDATE store_products
                    SET stock = CASE
                        WHEN stock_unlimited = TRUE THEN stock
                        ELSE stock - 1
                    END,
                    updated_at = NOW()
                    WHERE product_id = $1
                      AND active = TRUE
                      AND (stock_unlimited = TRUE OR stock > 0)
                      AND download_url IS NOT NULL
                      AND download_url <> ''
                    RETURNING name, download_url, stock, stock_unlimited
                """, order["product_id"])

                if not product:
                    await conn.execute("""
                        UPDATE store_orders SET status = 'pending'
                        WHERE order_id = $1 AND status = 'processing'
                    """, self.order_id)
                    await interaction.followup.send(
                        "❌ Produto sem estoque ou sem link de entrega. "
                        "Configure o estoque e o link na engrenagem antes de confirmar.",
                        ephemeral=True,
                    )
                    return

        channel = bot.get_channel(int(order["channel_id"]))
        if channel is None:
            try:
                channel = await bot.fetch_channel(int(order["channel_id"]))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None

        if channel is None:
            # Nao volta para pending: a unidade ja foi reservada e nao pode ser vendida novamente.
            async with db_pool.acquire() as conn:
                await conn.execute("""
                    UPDATE store_orders SET status = 'delivery_error'
                    WHERE order_id = $1 AND status = 'processing'
                """, self.order_id)
            await interaction.followup.send(
                "Nao consegui localizar o canal. A unidade foi reservada; verifique o pedido manualmente.",
                ephemeral=True,
            )
            return

        try:
            await channel.send(
                content=(
                    f"<@{int(order['customer_id'])}> "
                    "✅ **Pagamento confirmado pela equipe da MTZX STORE!**\n"
                    f"📦 **Produto:** {product['name']}\n"
                    f"🔗 **Link de entrega:** {product['download_url']}"
                ),
                allowed_mentions=discord.AllowedMentions(users=True),
            )
            async with db_pool.acquire() as conn:
                await conn.execute("""
                    UPDATE store_orders
                    SET status = 'delivered', confirmed_at = NOW(), delivered_at = NOW()
                    WHERE order_id = $1 AND status = 'processing'
                """, self.order_id)
            await interaction.followup.send(
                f"Pedido `{self.order_id}` confirmado e link enviado.",
                ephemeral=True,
            )
        except Exception:
            traceback.print_exc()
            async with db_pool.acquire() as conn:
                await conn.execute("""
                    UPDATE store_orders SET status = 'delivery_error'
                    WHERE order_id = $1 AND status = 'processing'
                """, self.order_id)
            await interaction.followup.send(
                "O envio falhou. A unidade ficou reservada para evitar venda duplicada. "
                "Verifique o canal e o pedido manualmente.",
                ephemeral=True,
            )


async def create_order(interaction: discord.Interaction, product_id: str):
    product = await fetch_product(product_id)
    guild = interaction.guild

    if product is None or guild is None:
        await interaction.response.send_message("Produto indisponivel ou pedido fora de um servidor.", ephemeral=True)
        return

    if not product.get("stock_unlimited", True) and int(product.get("stock", 0)) <= 0:
        await interaction.response.send_message("❌ Este produto esta esgotado no momento.", ephemeral=True)
        return

    if not db_pool:
        await interaction.response.send_message("Banco de dados indisponivel no momento.", ephemeral=True)
        return
    if not PIX_KEY:
        await interaction.response.send_message("A chave Pix ainda nao foi configurada no Railway.", ephemeral=True)
        return
    if not STORE_OWNER_ID or not STORE_OWNER_ID.isdigit():
        await interaction.response.send_message("O responsavel da loja nao esta configurado corretamente.", ephemeral=True)
        return

    try:
        owner = guild.get_member(int(STORE_OWNER_ID))
        if owner is None:
            owner = await guild.fetch_member(int(STORE_OWNER_ID))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        owner = None

    if owner is None:
        await interaction.response.send_message("O responsavel configurado nao foi encontrado neste servidor.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    bot_member = guild.get_member(bot.user.id) if bot.user else None
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        interaction.user: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        ),
        owner: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        ),
    }
    if bot_member:
        overwrites[bot_member] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, manage_channels=True,
            read_message_history=True,
        )

    safe_name = re.sub(r"[^a-z0-9-]", "-", interaction.user.display_name.lower()).strip("-")
    safe_name = (safe_name or "cliente")[:18]
    order_id = secrets.token_hex(6)
    channel = None

    try:
        channel = await guild.create_text_channel(
            name=f"pedido-{safe_name}-{order_id[:4]}",
            overwrites=overwrites,
            topic=f"Pedido {order_id} | Cliente: {interaction.user} | Produto: {product['name']}",
            reason="Abertura de pedido na MTZX STORE",
        )
        async with db_pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO store_orders
                    (order_id, guild_id, channel_id, customer_id, product_id, status)
                VALUES ($1, $2, $3, $4, $5, 'pending')
            """, order_id, guild.id, channel.id, interaction.user.id, product_id)

        embed = discord.Embed(
            title="✦ Pedido • MTZX STORE",
            description=(
                f"**Pedido:** `{order_id}`\n"
                f"**Cliente:** {interaction.user.mention}\n"
                f"**Produto:** {product['name']}\n"
                f"**Valor:** {product['price']}\n\n"
                "**Como concluir a compra:**\n"
                "1. Faca o pagamento usando a chave Pix abaixo.\n"
                "2. Envie o comprovante neste canal.\n"
                "3. Aguarde a conferencia manual do responsavel.\n"
                "4. Apos a confirmacao, o bot enviara o link do produto."
            ),
            color=discord.Color.from_rgb(112, 55, 190),
        )
        embed.add_field(name="🔑 Chave Pix", value=f"`{PIX_KEY}`", inline=False)
        embed.add_field(name="📦 Estoque", value=stock_text(product), inline=True)
        embed.set_footer(text="MTZX STORE • Nunca envie senhas ou dados bancarios.")
        if STORE_BANNER_URL:
            embed.set_thumbnail(url=STORE_BANNER_URL)

        await channel.send(
            content=interaction.user.mention,
            embed=embed,
            view=ConfirmPaymentView(order_id),
            allowed_mentions=discord.AllowedMentions(users=True),
        )
        await interaction.followup.send(f"Seu pedido foi criado: {channel.mention}", ephemeral=True)

    except discord.Forbidden:
        if channel:
            try:
                await channel.delete(reason="Falha ao configurar pedido")
            except discord.HTTPException:
                pass
        await interaction.followup.send("Nao tenho permissao para criar ou configurar o canal do pedido.", ephemeral=True)
    except Exception:
        traceback.print_exc()
        if channel:
            try:
                await channel.delete(reason="Falha ao registrar pedido")
            except discord.HTTPException:
                pass
        await interaction.followup.send("Ocorreu um erro ao criar seu pedido. Tente novamente.", ephemeral=True)


# ============================================================
# PAINEIS DA LOJA
# ============================================================

class StoreView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        buttons = [
            ("P. Cursos", "cursos", discord.ButtonStyle.primary),
            ("P. Bots", "bots", discord.ButtonStyle.primary),
            ("P. Servicos", "servicos", discord.ButtonStyle.primary),
            ("P. Assinaturas", "assinaturas", discord.ButtonStyle.success),
            ("P. Hospedagem", "hospedagem", discord.ButtonStyle.secondary),
        ]

        for label, category_id, style in buttons:
            button = discord.ui.Button(
                label=label, style=style,
                custom_id=f"mtzx:category:{category_id}",
            )

            async def callback(interaction: discord.Interaction, cid=category_id):
                products = await fetch_products(category_id=cid)
                if not products:
                    await interaction.response.send_message(
                        "Esta categoria ainda nao possui produtos cadastrados.",
                        ephemeral=True,
                    )
                    return
                await interaction.response.send_message(
                    embed=category_embed(cid, products),
                    view=CategoryProductsView(products),
                    ephemeral=True,
                )

            button.callback = callback
            self.add_item(button)

        gear = discord.ui.Button(
            label="Configurar estoque",
            emoji="⚙️",
            style=discord.ButtonStyle.secondary,
            custom_id="mtzx:stock:open",
        )
        gear.callback = self.stock_callback
        self.add_item(gear)

    async def stock_callback(self, interaction: discord.Interaction):
        if not is_store_owner(interaction.user.id):
            await interaction.response.send_message(
                "🔒 Apenas o responsavel da MTZX STORE pode configurar o estoque.",
                ephemeral=True,
            )
            return

        products = await fetch_products(active_only=False)
        if not products:
            await interaction.response.send_message("Nenhum produto cadastrado.", ephemeral=True)
            return

        await interaction.response.send_message(
            "⚙️ **GERENCIAMENTO DE ESTOQUE**\nEscolha o produto que deseja configurar:",
            view=StockProductSelectView(products),
            ephemeral=True,
        )


class CategoryProductsView(discord.ui.View):
    def __init__(self, products: list):
        super().__init__(timeout=180)
        for product in products[:25]:
            product_id = product["product_id"]
            sold_out = (not product.get("stock_unlimited", True)
                        and int(product.get("stock", 0)) <= 0)
            button = discord.ui.Button(
                label=(f"Esgotado • {product['name'][:65]}" if sold_out
                       else f"Comprar • {product['name'][:70]}"),
                style=discord.ButtonStyle.secondary if sold_out else discord.ButtonStyle.success,
                custom_id=f"mtzx:buy:{product_id}",
                disabled=sold_out,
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

        if db_pool:
            async with db_pool.acquire() as conn:
                orders = await conn.fetch("""
                    SELECT order_id FROM store_orders
                    WHERE status = 'pending'
                """)
            for order in orders:
                self.add_view(ConfirmPaymentView(order["order_id"]))

        synced = await self.tree.sync()
        print(f"{len(synced)} comandos de barra sincronizados.")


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
        print("Sem permissao para enviar mensagem no canal de boas-vindas.")


# ============================================================
# COMANDOS SLASH
# ============================================================

@bot.tree.command(name="ping", description="Verifica a conexao do bot.")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"🏓 Pong! Latencia: **{round(bot.latency * 1000)} ms**",
        ephemeral=True,
    )


@bot.tree.command(name="say", description="Faz o bot enviar uma mensagem.")
@app_commands.describe(mensagem="Mensagem que o bot devera enviar.")
async def say(interaction: discord.Interaction, mensagem: str):
    if not interaction.user.guild_permissions.manage_messages:
        await interaction.response.send_message("Voce precisa da permissao Gerenciar mensagens.", ephemeral=True)
        return
    await interaction.response.send_message("Mensagem enviada.", ephemeral=True)
    if interaction.channel:
        await interaction.channel.send(mensagem)


@bot.tree.command(name="help", description="Mostra os comandos disponiveis.")
async def help_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="✦ MTZX STORE • Ajuda",
        description="Comandos disponiveis:",
        color=discord.Color.from_rgb(112, 55, 190),
    )
    embed.add_field(name="/ping", value="Verifica a latencia.", inline=False)
    embed.add_field(name="/say", value="Envia uma mensagem pelo bot.", inline=False)
    embed.add_field(name="/status", value="Mostra o estado do bot.", inline=False)
    embed.add_field(name="/produtos", value="Publica o painel da loja.", inline=False)
    embed.set_footer(text="MTZX STORE")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="status", description="Mostra o estado do bot.")
async def status_command(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"🟢 Online • Latencia: **{round(bot.latency * 1000)} ms**",
        ephemeral=True,
    )


@bot.tree.command(name="produtos", description="Publica o painel de produtos.")
@app_commands.guild_only()
async def produtos(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message("Voce precisa da permissao Gerenciar servidor.", ephemeral=True)
        return

    guild = interaction.guild
    channel = discord.utils.get(guild.text_channels, name="🛍️・loja")
    if channel is None:
        try:
            channel = await guild.create_text_channel(
                "🛍️・loja", reason="Criacao do canal da loja MTZX STORE"
            )
        except discord.Forbidden:
            await interaction.response.send_message("Nao tenho permissao para criar o canal da loja.", ephemeral=True)
            return

    try:
        await channel.send(embed=store_embed(), view=StoreView())
        await interaction.response.send_message(
            f"Painel da loja publicado em {channel.mention}. A engrenagem de estoque fica na parte inferior.",
            ephemeral=True,
        )
    except discord.Forbidden:
        await interaction.response.send_message("Nao tenho permissao para enviar mensagens nesse canal.", ephemeral=True)


# ============================================================
# API FASTAPI
# ============================================================

class WelcomeConfig(BaseModel):
    guild_id: int
    channel_id: int
    message: str = "Bem-vindo(a), {mention}!"


class ProductInput(BaseModel):
    product_id: str = Field(min_length=2, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    category: str
    name: str = Field(min_length=1, max_length=100)
    price: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=1000)
    download_url: Optional[str] = Field(default=None, max_length=2000)
    active: bool = True


def validate_download_url(value: Optional[str]):
    if value is None or value == "":
        return None
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc:
        raise HTTPException(status_code=400, detail="download_url precisa ser um link HTTPS valido.")
    return value


def check_api_key(key: Optional[str]):
    if not API_KEY:
        raise HTTPException(status_code=503, detail="BOTCONTROL_API_KEY nao esta configurada.")
    if key != API_KEY:
        raise HTTPException(status_code=401, detail="API key invalida.")


def require_database():
    if not db_pool:
        raise HTTPException(status_code=503, detail="Banco de dados indisponivel.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("========================================")
    print("INICIANDO MTZX STORE")
    print("========================================")
    try:
        await setup_database()
        print("Banco de dados iniciado com sucesso.")
    except Exception:
        print("ERRO AO INICIAR O BANCO DE DADOS:")
        traceback.print_exc()
        raise

    print("Iniciando conexao com Discord...")
    bot_task = asyncio.create_task(bot.start(DISCORD_TOKEN), name="discord_bot")
    app.state.bot_task = bot_task

    def bot_finished(task):
        if task.cancelled():
            print("A tarefa do bot foi cancelada.")
            return
        error = task.exception()
        if error:
            print("ERRO FATAL NA CONEXAO DO BOT:")
            traceback.print_exception(type(error), error, error.__traceback__)
        else:
            print("A conexao do bot foi encerrada.")

    bot_task.add_done_callback(bot_finished)
    try:
        yield
    finally:
        print("Encerrando MTZX STORE...")
        if not bot.is_closed():
            await bot.close()
        if not bot_task.done():
            bot_task.cancel()
        try:
            await bot_task
        except asyncio.CancelledError:
            pass
        except Exception:
            traceback.print_exc()
        if db_pool:
            await db_pool.close()
        print("MTZX STORE encerrada.")


app = FastAPI(title="MTZX STORE Bot API", version="2.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key", "Authorization"],
)


@app.get("/")
async def home():
    return {"name": "MTZX STORE Bot API", "status": "online", "bot_ready": bot.is_ready()}


@app.get("/status")
async def api_status():
    return {
        "status": "online",
        "bot_ready": bot.is_ready(),
        "latency_ms": round(bot.latency * 1000) if bot.is_ready() else None,
        "database_ready": db_pool is not None,
        "bot_task_done": app.state.bot_task.done() if hasattr(app.state, "bot_task") else None,
    }


@app.get("/config/welcome")
async def get_welcome(guild_id: int, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    check_api_key(x_api_key)
    return {"guild_id": guild_id, "config": await get_welcome_config(guild_id)}


@app.put("/config/welcome")
async def put_welcome(config: WelcomeConfig, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    check_api_key(x_api_key)
    if not bot.get_guild(config.guild_id):
        raise HTTPException(status_code=404, detail="Servidor nao encontrado pelo bot.")
    await save_welcome_config(config.guild_id, config.channel_id, config.message)
    return {"success": True, "message": "Configuracao de boas-vindas salva."}


@app.get("/products")
async def list_products(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    active_only: bool = False,
):
    check_api_key(x_api_key)
    require_database()
    return await fetch_products(active_only=active_only)


@app.post("/products")
async def create_product(product: ProductInput, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    check_api_key(x_api_key)
    require_database()
    if product.category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail="Categoria invalida.")
    download_url = validate_download_url(product.download_url)

    async with db_pool.acquire() as conn:
        try:
            await conn.execute("""
                INSERT INTO store_products
                    (product_id, category, name, price, description, active, download_url,
                     stock, stock_unlimited)
                VALUES ($1, $2, $3, $4, $5, $6, $7, 0, TRUE)
            """, product.product_id, product.category, product.name, product.price,
                product.description, product.active, download_url)
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=409, detail="Ja existe um produto com esse ID.")
    return {"success": True, "message": "Produto cadastrado.", "product_id": product.product_id}


@app.put("/products/{product_id}")
async def update_product(
    product_id: str,
    product: ProductInput,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    check_api_key(x_api_key)
    require_database()
    if product.category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail="Categoria invalida.")
    download_url = validate_download_url(product.download_url)

    async with db_pool.acquire() as conn:
        result = await conn.execute("""
            UPDATE store_products
            SET category = $2, name = $3, price = $4, description = $5,
                active = $6, download_url = COALESCE($7, download_url), updated_at = NOW()
            WHERE product_id = $1
        """, product_id, product.category, product.name, product.price,
            product.description, product.active, download_url)
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Produto nao encontrado.")
    return {"success": True, "message": "Produto atualizado."}


@app.delete("/products/{product_id}")
async def delete_product(product_id: str, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    check_api_key(x_api_key)
    require_database()
    async with db_pool.acquire() as conn:
        result = await conn.execute("DELETE FROM store_products WHERE product_id = $1", product_id)
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Produto nao encontrado.")
    return {"success": True, "message": "Produto excluido."}
