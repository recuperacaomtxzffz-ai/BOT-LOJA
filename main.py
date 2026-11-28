
import os
import asyncio
import secrets
from contextlib import asynccontextmanager

import discord
from discord import app_commands
from discord.ext import commands
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel


# =========================
# CONFIGURAÇÕES
# =========================

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
API_KEY = os.getenv("BOTCONTROL_API_KEY")

if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN não configurado")

if not API_KEY:
    raise RuntimeError("BOTCONTROL_API_KEY não configurado")


config = {
    "welcome_enabled": False,
    "welcome_channel_id": None,
    "welcome_message": "Bem-vindo(a) {user} ao servidor {server}!"
}


# =========================
# BOT DISCORD
# =========================

intents = discord.Intents.default()
intents.members = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents
)


commands_synced = False


@bot.event
async def on_ready():
    global commands_synced

    if not commands_synced:
        try:
            synced = await bot.tree.sync()
            commands_synced = True
            print(f"{len(synced)} comandos sincronizados")
        except Exception as error:
            print(f"Erro ao sincronizar comandos: {error}")

    print(f"Bot conectado: {bot.user}")
    print(f"ID do bot: {bot.user.id}")
    print(f"Servidores: {len(bot.guilds)}")


# =========================
# BOAS-VINDAS
# =========================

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
            allowed_mentions=discord.AllowedMentions(
                users=True
            )
        )
    except discord.Forbidden:
        print("Sem permissão para enviar boas-vindas")


# =========================
# COMANDO PING
# =========================

@bot.tree.command(
    name="ping",
    description="Verifica a latência do bot"
)
async def ping(interaction: discord.Interaction):
    latency = round(bot.latency * 1000)

    await interaction.response.send_message(
        f"Pong! 🏓 {latency}ms"
    )


# =========================
# COMANDO SAY
# =========================

@bot.tree.command(
    name="say",
    description="Faz o bot enviar uma mensagem"
)
@app_commands.default_permissions(
    manage_messages=True
)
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


# =========================
# COMANDO HELP
# =========================

@bot.tree.command(
    name="help",
    description="Mostra os comandos disponíveis"
)
async def help_command(
    interaction: discord.Interaction
):
    embed = discord.Embed(
        title="BotControl",
        description=(
            "`/ping` — Ver latência\n"
            "`/say` — Enviar mensagem\n"
            "`/help` — Ajuda"
        ),
        color=discord.Color.blurple()
    )

    await interaction.response.send_message(
        embed=embed,
        ephemeral=True
    )


# =========================
# API BASE44
# =========================

class WelcomeConfig(BaseModel):
    enabled: bool
    channel_id: str | None = None
    message: str


def verify_api_key(key: str | None):
    if not key or not secrets.compare_digest(
        key, API_KEY
    ):
        raise HTTPException(
            status_code=401,
            detail="API key inválida"
        )


# =========================
# INICIALIZAÇÃO
# =========================

@asynccontextmanager
async def lifespan(app: FastAPI):
    bot_task = asyncio.create_task(
        bot.start(DISCORD_TOKEN)
    )

    await asyncio.sleep(0)

    yield

    await bot.close()

    if not bot_task.done():
        bot_task.cancel()

        try:
            await bot_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="BotControl API",
    lifespan=lifespan
)


# =========================
# ROTAS
# =========================

@app.get("/")
async def home():
    return {
        "name": "BotControl API",
        "status": "online"
    }


@app.get("/status")
async def status():
    return {
        "bot_connected": bot.is_ready(),
        "bot_name": str(bot.user) if bot.user else None,
        "guild_count": len(bot.guilds),
        "latency_ms": round(bot.latency * 1000)
        if bot.is_ready() else None
    }


@app.get("/config/welcome")
async def get_welcome_config(
    x_api_key: str | None = Header(default=None)
):
    verify_api_key(x_api_key)

    return config


@app.put("/config/welcome")
async def update_welcome_config(
    data: WelcomeConfig,
    x_api_key: str | None = Header(default=None)
):
    verify_api_key(x_api_key)

    config["welcome_enabled"] = data.enabled
    config["welcome_channel_id"] = data.channel_id
    config["welcome_message"] = data.message

    return {
        "success": True,
        "message": "Configuração atualizada"
    }
