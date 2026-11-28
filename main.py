
import os
import asyncio
import secrets
from urllib.parse import urlencode
from contextlib import asynccontextmanager

import aiohttp
import discord

from discord import app_commands
from discord.ext import commands

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from pydantic import BaseModel
from itsdangerous import URLSafeTimedSerializer, BadSignature


# =====================================
# ENVIRONMENT
# =====================================

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
DISCORD_REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI")
BOTCONTROL_API_KEY = os.getenv("BOTCONTROL_API_KEY")
SESSION_SECRET = os.getenv("SESSION_SECRET")
BASE44_APP_URL = os.getenv("BASE44_APP_URL", "").rstrip("/")

required_vars = {
    "DISCORD_TOKEN": DISCORD_TOKEN,
    "DISCORD_CLIENT_ID": DISCORD_CLIENT_ID,
    "DISCORD_CLIENT_SECRET": DISCORD_CLIENT_SECRET,
    "DISCORD_REDIRECT_URI": DISCORD_REDIRECT_URI,
    "BOTCONTROL_API_KEY": BOTCONTROL_API_KEY,
    "SESSION_SECRET": SESSION_SECRET,
}

for name, value in required_vars.items():
    if not value:
        raise RuntimeError(f"{name} não configurado")


# =====================================
# SESSION
# =====================================

serializer = URLSafeTimedSerializer(
    SESSION_SECRET,
    salt="botcontrol-session"
)

state_serializer = URLSafeTimedSerializer(
    SESSION_SECRET,
    salt="botcontrol-oauth-state"
)

SESSION_COOKIE = "botcontrol_session"
STATE_COOKIE = "botcontrol_oauth_state"


def create_session(user):
    return serializer.dumps(user)


def read_session(value):
    try:
        return serializer.loads(value, max_age=86400)
    except BadSignature:
        return None


def get_current_user(request: Request):
    cookie = request.cookies.get(SESSION_COOKIE)

    if not cookie:
        return None

    return read_session(cookie)


def require_user(request: Request):
    user = get_current_user(request)

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Faça login com Discord"
        )

    return user


# =====================================
# DISCORD BOT
# =====================================

config = {
    "welcome_enabled": False,
    "welcome_channel_id": None,
    "welcome_message": "Bem-vindo(a) {user} ao servidor {server}!"
}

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
            print(f"Erro ao sincronizar: {error}")

    print(f"Bot conectado: {bot.user}")
    print(f"ID: {bot.user.id}")
    print(f"Servidores: {len(bot.guilds)}")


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
        print("Sem permissão para boas-vindas")


# =====================================
# SLASH COMMANDS
# =====================================

@bot.tree.command(
    name="ping",
    description="Verifica a latência do bot"
)
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"Pong! {round(bot.latency * 1000)}ms"
    )


@bot.tree.command(
    name="say",
    description="Envia uma mensagem"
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

    if interaction.channel:
        await interaction.channel.send(
            mensagem,
            allowed_mentions=discord.AllowedMentions.none()
        )


@bot.tree.command(
    name="help",
    description="Lista os comandos"
)
async def help_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="BotControl",
        description=(
            "/ping — Latência\n"
            "/say — Enviar mensagem\n"
            "/help — Ajuda"
        ),
        color=discord.Color.blurple()
    )

    await interaction.response.send_message(
        embed=embed,
        ephemeral=True
    )


# =====================================
# FASTAPI
# =====================================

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


# =====================================
# CORS
# =====================================

origins = []

if BASE44_APP_URL:
    origins.append(BASE44_APP_URL)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "X-API-Key"],
)


# =====================================
# API KEY
# =====================================

def verify_api_key(key: str | None):
    if not key or not secrets.compare_digest(
        key, BOTCONTROL_API_KEY
    ):
        raise HTTPException(
            status_code=401,
            detail="API key inválida"
        )


# =====================================
# DISCORD OAUTH2 LOGIN
# =====================================

@app.get("/auth/discord/login")
async def discord_login():
    state = secrets.token_urlsafe(32)

    params = {
        "client_id": DISCORD_CLIENT_ID,
        "redirect_uri": DISCORD_REDIRECT_URI,
        "response_type": "code",
        "scope": "identify guilds",
        "state": state,
    }

    url = (
        "https://discord.com/oauth2/authorize?"
        + urlencode(params)
    )

    response = RedirectResponse(url)

    signed_state = state_serializer.dumps(state)

    response.set_cookie(
        STATE_COOKIE,
        signed_state,
        max_age=600,
        httponly=True,
        secure=True,
        samesite="none"
    )

    return response


@app.get("/auth/discord/callback")
async def discord_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None
):
    if error:
        return JSONResponse(
            {"error": "Login Discord cancelado"},
            status_code=400
        )

    if not code or not state:
        raise HTTPException(
            status_code=400,
            detail="Código OAuth ausente"
        )

    signed_state = request.cookies.get(STATE_COOKIE)

    if not signed_state:
        raise HTTPException(
            status_code=400,
            detail="Estado OAuth ausente"
        )

    try:
        saved_state = state_serializer.loads(
            signed_state,
            max_age=600
        )
    except BadSignature:
        raise HTTPException(
            status_code=400,
            detail="Estado OAuth inválido"
        )

    if not secrets.compare_digest(saved_state, state):
        raise HTTPException(
            status_code=400,
            detail="Estado OAuth não corresponde"
        )

    # Trocar código por token
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://discord.com/api/v10/oauth2/token",
            data={
                "client_id": DISCORD_CLIENT_ID,
                "client_secret": DISCORD_CLIENT_SECRET,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": DISCORD_REDIRECT_URI,
            },
            headers={
                "Content-Type": "application/x-www-form-urlencoded"
            }
        ) as response:
            token_data = await response.json()

            if response.status != 200:
                raise HTTPException(
                    status_code=400,
                    detail="Falha ao autenticar no Discord"
                )

        access_token = token_data["access_token"]

        # Buscar usuário Discord
        async with session.get(
            "https://discord.com/api/v10/users/@me",
            headers={
                "Authorization": f"Bearer {access_token}"
            }
        ) as response:
            user_data = await response.json()

            if response.status != 200:
                raise HTTPException(
                    status_code=400,
                    detail="Não foi possível obter usuário Discord"
                )

    user = {
        "id": user_data["id"],
        "username": user_data["username"],
        "global_name": user_data.get("global_name"),
        "avatar": user_data.get("avatar"),
    }

    signed_session = create_session(user)

    response = RedirectResponse(
        BASE44_APP_URL or "/auth/success"
    )

    response.set_cookie(
        SESSION_COOKIE,
        signed_session,
        max_age=86400,
        httponly=True,
        secure=True,
        samesite="none"
    )

    response.delete_cookie(
        STATE_COOKIE,
        secure=True,
        httponly=True,
        samesite="none"
    )

    return response


@app.get("/auth/success")
async def auth_success():
    return {
        "success": True,
        "message": "Login Discord realizado"
    }


@app.get("/auth/me")
async def auth_me(request: Request):
    user = require_user(request)

    return {
        "authenticated": True,
        "user": user
    }


@app.post("/auth/logout")
async def auth_logout():
    response = JSONResponse({
        "success": True,
        "message": "Logout realizado"
    })

    response.delete_cookie(
        SESSION_COOKIE,
        secure=True,
        httponly=True,
        samesite="none"
    )

    return response


# =====================================
# API STATUS
# =====================================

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


# =====================================
# WELCOME CONFIG
# =====================================

class WelcomeConfig(BaseModel):
    enabled: bool
    channel_id: str | None = None
    message: str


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
