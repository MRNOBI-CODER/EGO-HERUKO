from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Iterable, Optional

from telegram.constants import ParseMode
from telegram.ext import Application, ContextTypes

from bot import __version__
from bot.config import config
from bot.ui import ego_footer, ego_header, h, sc

logger = logging.getLogger("ego_heroku_ai.tglog")


async def get_log_group_id(application: Application) -> int:
    """Resolve logger chat ID from DB settings first, falling back to LOG_GROUP_ID env."""
    db = application.bot_data.get("db")
    if db:
        raw = await db.get_setting("log_group_id", "")
        if raw.lstrip("-").isdigit():
            return int(raw)
    return config.default_log_group_id


async def get_log_photo(application: Application) -> str:
    """Resolve logger banner photo (Telegram file_id or URL) from DB settings, falling back to LOG_PHOTO env."""
    db = application.bot_data.get("db")
    if db:
        raw = (await db.get_setting("log_photo", "")).strip()
        if raw == "__NONE__":
            return ""
        if raw:
            return raw
    return config.default_log_photo


async def send_log(
    application: Application,
    title: str,
    details: Iterable[str],
    icon: str = "📡",
) -> bool:
    """Send a formatted event card (with optional Logger Pic) to the configured Telegram Logger Group/Channel."""
    chat_id = await get_log_group_id(application)
    if not chat_id:
        return False

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = "\n".join(details)
    text = (
        f"{ego_header(title, icon)}\n"
        f"{body}\n"
        f"<i>🕒 {ts}</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    log_photo = await get_log_photo(application)
    if log_photo and len(text) <= 1020:
        try:
            await application.bot.send_photo(
                chat_id=chat_id,
                photo=log_photo,
                caption=text,
                parse_mode=ParseMode.HTML,
            )
            return True
        except Exception as exc:
            logger.warning("Logger photo send failed (falling back to text): %s", exc)

    try:
        await application.bot.send_message(
            chat_id=chat_id,
            text=text[:4000],
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return True
    except Exception as exc:
        logger.warning("Failed to send log to %s: %s", chat_id, exc)
        return False


async def log_event(
    context: ContextTypes.DEFAULT_TYPE,
    title: str,
    details: Iterable[str],
    icon: str = "📡",
) -> bool:
    return await send_log(context.application, title, details, icon=icon)


async def send_startup_log(
    application: Application,
    bot_username: str,
    active_account: Optional[dict],
    total_accounts: int,
    total_sudos: int,
) -> bool:
    acc_str = (
        f"{h(active_account['label'])} (<code>{h(active_account.get('email') or 'verified')}</code>)"
        if active_account
        else "None connected"
    )
    return await send_log(
        application,
        "Bot Started Online",
        [
            f"• <b>{sc('Bot')}:</b> @{h(bot_username)} (<code>v{__version__}</code>)",
            f"• <b>{sc('Active Heroku')}:</b> {acc_str}",
            f"• <b>{sc('Saved Accounts')}:</b> <code>{total_accounts}</code>  •  <b>{sc('Sudos')}:</b> <code>{total_sudos}</code>",
        ],
        icon="🟢",
    )
