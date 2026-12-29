from __future__ import annotations

from functools import wraps
from typing import Any, Callable, Optional

from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from bot.ai_engine import AIEngine
from bot.config import config
from bot.database import Database
from bot.heroku_api import HerokuClient
from bot.logger import log_event
from bot.ui import h


def get_db(context: ContextTypes.DEFAULT_TYPE) -> Database:
    return context.application.bot_data["db"]


async def is_owner(user_id: int) -> bool:
    return user_id == config.owner_id


async def is_authorized(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if user_id == config.owner_id:
        return True
    db = get_db(context)
    sudos = await db.list_sudos()
    return user_id in sudos


def auth_required(owner_only: bool = False) -> Callable:
    """Decorator restricting commands and callbacks to Owner (and optionally Sudo users)."""

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args: Any, **kwargs: Any) -> Any:
            user = update.effective_user
            if not user:
                return None

            allowed = await is_owner(user.id) if owner_only else await is_authorized(user.id, context)
            if not allowed:
                msg = "⛔ <b>Access Denied.</b> This bot is private and restricted to approved users only."
                if update.callback_query:
                    await update.callback_query.answer("⛔ Access Denied.", show_alert=True)
                elif update.effective_message:
                    await update.effective_message.reply_text(msg, parse_mode=ParseMode.HTML)

                action_text = ""
                if update.effective_message and update.effective_message.text:
                    action_text = update.effective_message.text[:80]
                elif update.callback_query and update.callback_query.data:
                    action_text = f"callback:{update.callback_query.data[:60]}"
                uname = f"@{user.username}" if user.username else "No username"
                await log_event(
                    context,
                    "Unauthorized Access Blocked",
                    [
                        f"• <b>User:</b> <a href=\"tg://user?id={user.id}\">{h(user.full_name)}</a> ({h(uname)})",
                        f"• <b>User ID:</b> <code>{user.id}</code>",
                        f"• <b>Action:</b> <code>{h(action_text or 'interaction')}</code>",
                    ],
                    icon="🛡️",
                )
                return None
            return await func(update, context, *args, **kwargs)

        return wrapper

    return decorator


async def get_heroku_client(context: ContextTypes.DEFAULT_TYPE) -> tuple[Optional[HerokuClient], Optional[dict[str, Any]]]:
    db = get_db(context)
    account = await db.get_active_account()
    if not account:
        return None, None
    session = context.application.bot_data.get("http_session")
    return HerokuClient(account["api_key"], session=session), account


async def get_github_token(context: ContextTypes.DEFAULT_TYPE) -> str:
    db = get_db(context)
    saved = await db.get_setting("github_token", "")
    return saved or config.default_github_token


async def get_ai_engine(context: ContextTypes.DEFAULT_TYPE) -> AIEngine:
    db = get_db(context)
    gem = await db.get_setting("gemini_api_key", "")
    grq = await db.get_setting("groq_api_key", "")
    if gem == "__NONE__":
        gem = ""
    else:
        gem = gem or config.default_gemini_key
    if grq == "__NONE__":
        grq = ""
    else:
        grq = grq or config.default_groq_key

    session = context.application.bot_data.get("http_session")
    return AIEngine(
        gemini_key=gem,
        groq_key=grq,
        gemini_model=config.gemini_model,
        groq_model=config.groq_model,
        groq_fallback_model=config.groq_fallback_model,
        session=session,
    )


async def get_start_photo(context: ContextTypes.DEFAULT_TYPE) -> str:
    """Resolve custom start photo (Telegram file_id or URL) from DB first, falling back to START_PHOTO env."""
    db = get_db(context)
    saved = await db.get_setting("start_photo", "")
    if saved == "__NONE__":
        return ""
    return saved or config.default_start_photo


async def safe_edit_or_reply(
    update: Update,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    disable_web_page_preview: bool = True,
) -> None:
    """Safely edit a callback message (handles photo captions vs text) or reply to a message."""
    query = update.callback_query
    if query and query.message:
        try:
            if query.message.photo:
                await query.edit_message_caption(
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
            else:
                await query.edit_message_text(
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    disable_web_page_preview=disable_web_page_preview,
                )
            return
        except BadRequest as exc:
            if "Message is not modified" in str(exc):
                return
            await query.message.reply_text(
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
                disable_web_page_preview=disable_web_page_preview,
            )
            return

    if update.effective_message:
        await update.effective_message.reply_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )
