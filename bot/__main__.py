from __future__ import annotations

import asyncio
import logging
import aiohttp
from aiohttp import web
from telegram.ext import Application, ApplicationBuilder

from bot import __version__
from bot.config import config
from bot.database import Database
from bot.handlers import accounts, ai_assistant, apps, config_vars, deploy, pro_ops, settings, start, v5_ops
from bot.heroku_api import HerokuAPIError, HerokuClient
from bot.logger import send_startup_log
from bot.watchdog import watchdog_loop

logging.basicConfig(
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("ego_heroku_ai")


async def _start_health_server(port: int) -> web.AppRunner:
    """Optional lightweight HTTP health endpoint for free Render/Koyeb/Railway web services."""
    app = web.Application()

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": config.bot_name, "version": __version__})

    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health server listening on port %s", port)
    return runner


async def post_init(application: Application) -> None:
    db = Database(config.db_path)
    await db.init()
    session = aiohttp.ClientSession()

    application.bot_data["db"] = db
    application.bot_data["http_session"] = session

    # Auto-seed default HEROKU_API_KEY from env if no accounts are saved yet
    existing = await db.list_accounts()
    if not existing and config.default_heroku_key:
        client = HerokuClient(config.default_heroku_key, session=session)
        try:
            info = await client.get_account()
            email = info.get("email") or ""
            label = email.split("@")[0] if email else "Primary"
            await db.add_account(label, email, config.default_heroku_key, make_active=True)
            logger.info("Seeded default Heroku account (%s)", email or label)
        except HerokuAPIError as exc:
            logger.warning("Default HEROKU_API_KEY verification failed: %s", exc.message)

    if config.port > 0:
        application.bot_data["health_runner"] = await _start_health_server(config.port)

    # Start 24x7 Auto-Heal Watchdog & Scheduled Auto-Restart background task
    application.bot_data["watchdog_task"] = asyncio.create_task(watchdog_loop(application))

    me = await application.bot.get_me()
    active_acc = await db.get_active_account()
    all_accs = await db.list_accounts()
    all_sudos = await db.list_sudos()

    logger.info("%s v%s started as @%s", config.bot_name, __version__, me.username)
    await send_startup_log(
        application,
        bot_username=me.username or "bot",
        active_account=active_acc,
        total_accounts=len(all_accs),
        total_sudos=len(all_sudos),
    )


async def post_shutdown(application: Application) -> None:
    wd_task: asyncio.Task | None = application.bot_data.get("watchdog_task")
    if wd_task and not wd_task.done():
        wd_task.cancel()
        try:
            await wd_task
        except asyncio.CancelledError:
            pass

    runner: web.AppRunner | None = application.bot_data.get("health_runner")
    if runner:
        await runner.cleanup()

    session: aiohttp.ClientSession | None = application.bot_data.get("http_session")
    if session:
        await session.close()

    db: Database | None = application.bot_data.get("db")
    if db:
        await db.close()
    logger.info("Shutdown complete.")


def main() -> None:
    application = (
        ApplicationBuilder()
        .token(config.bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    start.register(application)
    accounts.register(application)
    apps.register(application)
    config_vars.register(application)
    settings.register(application)
    ai_assistant.register(application)
    pro_ops.register(application)
    v5_ops.register(application)
    deploy.register(application)

    # Ensure an active event loop exists (fixes Python 3.14 RuntimeError in run_polling)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
