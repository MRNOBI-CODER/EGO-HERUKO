from __future__ import annotations

import time
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CommandHandler, CallbackQueryHandler, ContextTypes

from bot import __version__
from bot.config import config
from bot.handlers import (
    auth_required,
    get_ai_engine,
    get_db,
    get_github_token,
    get_heroku_client,
    get_start_photo,
    safe_edit_or_reply,
)
from bot.logger import get_log_group_id
from bot.ui import animate_status, bserif, ego_footer, ego_header, h, sc


async def build_dashboard(context: ContextTypes.DEFAULT_TYPE) -> tuple[str, InlineKeyboardMarkup]:
    db = get_db(context)
    accounts = await db.list_accounts()
    active = next((a for a in accounts if a["is_active"]), None)
    repos = await db.list_repos()
    watchdogs = await db.list_watchdogs()
    gh_token = await get_github_token(context)
    log_id = await get_log_group_id(context.application)
    ai = await get_ai_engine(context)

    acc_line = (
        f"🟢 <b>{h(active['label'])}</b> (<code>{h(active['email'] or 'verified')}</code>)"
        if active
        else "🔴 <i>No Heroku account connected</i>"
    )
    gh_line = "🟢 Private + Public" if gh_token else "⚪ Public only"
    log_line = "🟢 Active" if log_id else "⚪ Off"

    if ai.gemini_key and ai.groq_key:
        ai_line = "🟢 Gemini + Groq"
    elif ai.gemini_key:
        ai_line = "🟢 Gemini"
    elif ai.groq_key:
        ai_line = "🟢 Groq"
    else:
        ai_line = "⚪ Setup in AI Studio"

    text = (
        f"{ego_header(config.bot_name, '⚡')}  <code>v{__version__}</code>\n\n"
        f"<blockquote>• <b>{sc('Account')}:</b> {acc_line}\n"
        f"• <b>{sc('Saved')}:</b> <code>{len(accounts)}</code> {sc('Acc')}  •  <code>{len(repos)}</code> {sc('Repos')}  •  <code>{len(watchdogs)}</code> {sc('Guard')}\n"
        f"• <b>{sc('AI Brain')}:</b> {ai_line}  •  <b>{sc('Logger')}:</b> {log_line}\n"
        f"• <b>{sc('GitHub')}:</b> {gh_line}</blockquote>\n\n"
        f"<i>💬 Type normally, paste a GitHub link, or send a Voice Note 🎙</i>"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    rows = [
        [
            InlineKeyboardButton(f"🚀 {sc('Host New Bot')}", callback_data="deploy:start", api_kwargs={"style": "success"}),
            InlineKeyboardButton(f"📦 {sc('My Apps')}", callback_data="apps:list:0", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"🤖 {sc('AI Studio')}", callback_data="ai:menu", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"📊 {sc('Fleet Status')}", callback_data="apps:fleet", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"👤 {sc('Accounts')}", callback_data="acc:menu"),
            InlineKeyboardButton(f"📁 {sc('Saved Repos')}", callback_data="repo:menu"),
        ],
        [
            InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"🎨 {sc('Settings')}", callback_data="set:menu"),
        ],
        [
            InlineKeyboardButton(f"⚡ {sc('Updates')}", url=config.updates_url, api_kwargs={"style": "success"}),
            InlineKeyboardButton(f"👑 {sc('Developer')}", url=config.developer_url, api_kwargs={"style": "primary"}),
        ],
    ]

    return text, InlineKeyboardMarkup(rows)


@auth_required()
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("awaiting", None)
    msg = update.effective_message
    if not msg:
        return

    # Smooth animated boot splash before displaying dashboard
    splash = await msg.reply_text(
        f"{ego_header(config.bot_name, '◈')}\n<code>[██▱▱▱▱▱▱▱▱] 20%</code>\n<i>Initializing control center...</i>",
        parse_mode=ParseMode.HTML,
    )
    await animate_status(
        splash,
        config.bot_name,
        [
            (60, "Syncing Heroku & AI engine..."),
            (100, "Dashboard ready!"),
        ],
        delay=0.32,
    )

    text, markup = await build_dashboard(context)
    photo = await get_start_photo(context)
    if photo:
        try:
            await splash.delete()
            await msg.reply_photo(
                photo=photo,
                caption=text,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            return
        except Exception:
            pass

    await splash.edit_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
        disable_web_page_preview=True,
    )


@auth_required()
async def cb_home(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data.pop("awaiting", None)
    text, markup = await build_dashboard(context)
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()

    text = (
        f"{ego_header('Command & Natural Mode Guide', '📖')}\n\n"
        f"<b>✨ {bserif('Zero-Command Mode')} (No / needed!)</b>\n"
        f"Just chat normally in Hinglish or English:\n"
        f"• <i>\"sabhi apps ka status bata\"</i>\n"
        f"• <i>\"mera music bot restart kar de\"</i>\n"
        f"• <i>\"olivia-bot crash kyu ho raha hai check kar\"</i>\n"
        f"• Paste any <b>GitHub URL</b> directly → instant Deploy / AI Scan card!\n\n"
        f"<b>⚡ {bserif('Slash Commands')}</b>\n"
        f"• /start — Animated Control Dashboard\n"
        f"• /host — 1-Click Bot Hosting Wizard\n"
        f"• /apps • /fleet — Manage apps &amp; live fleet status\n"
        f"• /ai • /ask — AI DevOps Studio &amp; Commander\n"
        f"• /accounts • /repos • /setgh — Accounts, presets &amp; GitHub\n"
        f"• /settings • /setpic • /setlog — Banner photo, Logger &amp; Sudo\n"
        f"• /addsudo • /rmsudo • /sudos — Owner access controls\n"
        f"• /ping • /cancel — Latency / abort prompt\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home"),
                InlineKeyboardButton(f"✖️ {sc('Close')}", callback_data="ui:close", api_kwargs={"style": "danger"}),
            ]
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    t0 = time.monotonic()
    sent = await update.effective_message.reply_text("⚡ Pinging...")
    ms = (time.monotonic() - t0) * 1000
    client, acc = await get_heroku_client(context)
    ai = await get_ai_engine(context)
    heroku_status = f"🟢 {h(acc['label'])}" if client and acc else "⚪ No active account"
    ai_status = "🟢 Ready" if ai.is_configured else "⚪ Off"
    await sent.edit_text(
        f"{ego_header('System Latency', '🏓')}\n"
        f"• <b>Ping:</b> <code>{ms:.0f} ms</code>\n"
        f"• <b>Heroku:</b> {heroku_status}\n"
        f"• <b>AI Engine:</b> {ai_status}\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


@auth_required()
async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    had_state = context.user_data.pop("awaiting", None)
    context.user_data.pop("deploy", None)
    text = "✅ Active action cancelled." if had_state else "ℹ️ Nothing to cancel."
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")]])
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_close(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    try:
        await update.callback_query.message.delete()
    except Exception:
        pass


def register(app) -> None:
    app.add_handler(CommandHandler(["start", "menu"], cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("ping", cmd_ping))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(cb_home, pattern=r"^ui:home$"))
    app.add_handler(CallbackQueryHandler(cmd_help, pattern=r"^ui:help$"))
    app.add_handler(CallbackQueryHandler(cb_close, pattern=r"^ui:close$"))
