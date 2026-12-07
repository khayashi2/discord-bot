"""Discord bot entry point."""

import asyncio
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import discord
from discord.ext import commands

from config import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)


class HealthCheckHandler(BaseHTTPRequestHandler):
    """Respond 200 OK to any GET so hosting platforms see the bot as healthy."""

    def do_GET(self) -> None:  # noqa: N802 (name required by BaseHTTPRequestHandler)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format: str, *args) -> None:
        """Silence per-request access logs from frequent health probes."""


def start_health_server() -> None:
    """Serve health checks on HEALTH_PORT in a background daemon thread."""
    server = HTTPServer(("0.0.0.0", settings.HEALTH_PORT), HealthCheckHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("Health check server listening on port %s", settings.HEALTH_PORT)


EXTENSIONS = [
    "bot.cogs.listener",
    "bot.cogs.roster",
]


@bot.event
async def on_ready() -> None:
    """Log when the bot is connected and ready."""
    logger.info("Bot is online as %s (ID: %s)", bot.user, bot.user.id)
    logger.info("Connected to %d guild(s)", len(bot.guilds))


async def load_extensions() -> None:
    """Load all bot extensions/cogs."""
    for ext in EXTENSIONS:
        await bot.load_extension(ext)
        logger.info("Loaded extension: %s", ext)


def main() -> None:
    """Start the Discord bot."""
    if not settings.DISCORD_TOKEN:
        raise RuntimeError(
            "DISCORD_TOKEN is not set. Copy .env.example to .env and fill it in."
        )

    start_health_server()

    async def runner() -> None:
        async with bot:
            await load_extensions()
            await bot.start(settings.DISCORD_TOKEN)

    asyncio.run(runner())


if __name__ == "__main__":
    main()
