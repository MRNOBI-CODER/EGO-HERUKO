from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from bot.config import config
from bot.handlers import auth_required, get_db, get_start_photo, is_owner, safe_edit_or_reply
from bot.logger import get_log_group_id, get_log_photo, log_event
from bot.ui import ego_footer, ego_header, h, sc


# ── Owner Control Panel (/owner) ──────────────────────────────────────────────

@auth_required(owner_only=True)
async def owner_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    context.user_data.pop("awaiting", None)

    start_pic = await get_start_photo(context)
    log_id = await get_log_group_id(context.application)
    log_pic = await get_log_photo(context.application)
    db = get_db(context)
    sudos = await db.list_sudos()

    log_id_line = f"🟢 <code>{log_id}</code>" if log_id else "⚪ Not set"
    log_pic_line = "🟢 Custom Set" if log_pic else "⚪ Text Only"
    start_pic_line = "🟢 Custom Set" if start_pic else "⚪ Default"

    text = (
        f"{ego_header('Owner Control Panel', '👑')}\n"
        f"• <b>{sc('Logger ID')}:</b> {log_id_line}\n"
        f"• <b>{sc('Logger Pic')}:</b> {log_pic_line}\n"
        f"• <b>{sc('Start Pic')}:</b> {start_pic_line}\n"
        f"• <b>{sc('Sudo Users')}:</b> <code>{len(sudos)}</code>\n"
        f""
        f"<i>Manage Logger ID, Logger Pic, Start Pic & Sudo access cleanly below:</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    rows = [
        [
            InlineKeyboardButton(f"📡 {sc('Set Logger ID')}", callback_data="set:log_menu", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"🖼 {sc('Set Logger Pic')}", callback_data="set:logpic_menu", api_kwargs={"style": "success"}),
        ],
        [
            InlineKeyboardButton(f"🧪 {sc('Test Logger')}", callback_data="set:log_test", api_kwargs={"style": "success"}),
            InlineKeyboardButton(f"🖼 {sc('Start Photo')}", callback_data="set:pic_menu", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"👥 {sc('Sudo Users')}", callback_data="set:sudo_menu", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"🎨 {sc('Settings')}", callback_data="set:menu"),
        ],
        [InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")],
    ]
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ── Main Settings Menu ────────────────────────────────────────────────────────

@auth_required()
async def settings_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()

    photo = await get_start_photo(context)
    log_id = await get_log_group_id(context.application)
    log_pic = await get_log_photo(context.application)
    db = get_db(context)
    sudos = await db.list_sudos()
    owner = await is_owner(update.effective_user.id)

    pic_status = "🟢 Custom Set" if photo else "⚪ Default (Text Only)"
    log_status = f"🟢 Active (<code>{log_id}</code>)" if log_id else "⚪ Disabled"
    log_pic_status = "🟢 Custom Set" if log_pic else "⚪ Text Only"

    text = (
        f"{ego_header('Bot Settings & Security', '🎨')}\n"
        f"• <b>{sc('Start Banner Photo')}:</b> {pic_status}\n"
        f"• <b>{sc('Logger Group')}:</b> {log_status}\n"
        f"• <b>{sc('Logger Pic')}:</b> {log_pic_status}\n"
        f"• <b>{sc('Approved Sudo Users')}:</b> <code>{len(sudos)}</code>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    rows = [
        [
            InlineKeyboardButton(f"🖼 {sc('Start Photo')}", callback_data="set:pic_menu"),
            InlineKeyboardButton(f"📡 {sc('Logger Group')}", callback_data="set:log_menu"),
        ],
        [
            InlineKeyboardButton(f"🔐 {sc('GitHub Token')}", callback_data="gh:menu"),
            InlineKeyboardButton(f"📖 {sc('Guide')}", callback_data="ui:help"),
        ],
    ]
    if owner:
        rows.append(
            [
                InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"👥 {sc('Sudo Users')}", callback_data="set:sudo_menu"),
            ]
        )
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])

    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ── Start Photo Manager (/setpic) ─────────────────────────────────────────────

@auth_required()
async def cb_pic_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    photo = await get_start_photo(context)
    status = "🟢 Custom banner photo is active." if photo else "⚪ No start photo set (text dashboard)."
    text = (
        f"{ego_header('Start Banner Photo', '🖼')}\n"
        f"{status}\n"
        f"Upload any Telegram photo directly or paste a direct image URL (<code>https://...</code>).\n"
        f"<i>Shortcut: Reply to any photo with <code>/setpic</code>!</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = [[InlineKeyboardButton(f"📤 {sc('Set / Change Photo')}", callback_data="set:pic_ask", api_kwargs={"style": "success"})]]
    if photo:
        rows.append(
            [
                InlineKeyboardButton(f"👁 {sc('Preview')}", callback_data="set:pic_preview", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"🗑 {sc('Remove Photo')}", callback_data="set:pic_clear", api_kwargs={"style": "danger"}),
            ]
        )
    rows.append([InlineKeyboardButton(f"⬅️ {sc('Settings')}", callback_data="set:menu")])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_pic_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "set_start_photo"}
    await safe_edit_or_reply(
        update,
        f"{ego_header('Upload Start Photo', '📤')}\n"
        f"Send a <b>Photo</b> directly here, OR send a direct <b>Image URL</b> (<code>https://...</code>).\n"
        f"<i>Send /cancel to abort.</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="set:pic_menu")]]),
    )


@auth_required()
async def cb_pic_preview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer("Sending preview...")
    photo = await get_start_photo(context)
    if not photo:
        await update.effective_chat.send_message("ℹ️ No start photo configured.")
        return
    try:
        await update.effective_chat.send_photo(photo=photo, caption="🖼 <b>Current Start Banner Photo</b>", parse_mode=ParseMode.HTML)
    except Exception as exc:
        await update.effective_chat.send_message(f"⚠️ Could not render current photo: <code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)


@auth_required()
async def cb_pic_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = get_db(context)
    await db.set_setting("start_photo", "__NONE__")
    await update.callback_query.answer("🗑 Start photo removed.")
    await cb_pic_menu(update, context)


@auth_required()
async def cmd_setpic(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Quick command: reply to a photo with /setpic, or run /setpic <image_url>."""
    msg = update.effective_message
    if not msg:
        return
    db = get_db(context)

    if msg.reply_to_message and msg.reply_to_message.photo:
        file_id = msg.reply_to_message.photo[-1].file_id
        await db.set_setting("start_photo", file_id)
        await msg.reply_text("✅ <b>Start banner photo updated!</b> Send /start to see it.", parse_mode=ParseMode.HTML)
        return

    if context.args and context.args[0].startswith(("http://", "https://")):
        await db.set_setting("start_photo", context.args[0].strip())
        await msg.reply_text("✅ <b>Start banner photo URL saved!</b> Send /start to see it.", parse_mode=ParseMode.HTML)
        return

    await cb_pic_menu(update, context)


# ── Logger Photo Manager (Owner Panel + /setlogpic) ──────────────────────────

@auth_required(owner_only=True)
async def cb_logpic_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    photo = await get_log_photo(context.application)
    status = "🟢 Custom Logger Pic is active." if photo else "⚪ No Logger Pic set (text logs only)."
    text = (
        f"{ego_header('Logger Banner Photo', '🖼')}\n"
        f"{status}\n"
        f"Every startup & action log in your Logger Group will display this banner photo.\n"
        f"<i>Shortcut: Reply to any photo with <code>/setlogpic</code>!</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = [[InlineKeyboardButton(f"📤 {sc('Set / Change Logger Pic')}", callback_data="set:logpic_ask", api_kwargs={"style": "success"})]]
    if photo:
        rows.append(
            [
                InlineKeyboardButton(f"👁 {sc('Preview')}", callback_data="set:logpic_preview", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"🗑 {sc('Remove Pic')}", callback_data="set:logpic_clear", api_kwargs={"style": "danger"}),
            ]
        )
    rows.append([
        InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu"),
        InlineKeyboardButton(f"📡 {sc('Logger ID')}", callback_data="set:log_menu"),
    ])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required(owner_only=True)
async def cb_logpic_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "set_log_photo"}
    await safe_edit_or_reply(
        update,
        f"{ego_header('Upload Logger Photo', '📤')}\n"
        f"Send a <b>Photo</b> directly here, OR send a direct <b>Image URL</b> (<code>https://...</code>).\n"
        f"<i>Send /cancel to abort.</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="set:logpic_menu")]]),
    )


@auth_required(owner_only=True)
async def cb_logpic_preview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer("Sending preview...")
    photo = await get_log_photo(context.application)
    if not photo:
        await update.effective_chat.send_message("ℹ️ No logger photo configured.")
        return
    try:
        await update.effective_chat.send_photo(photo=photo, caption="🖼 <b>Current Logger Banner Photo</b>", parse_mode=ParseMode.HTML)
    except Exception as exc:
        await update.effective_chat.send_message(f"⚠️ Could not render logger photo: <code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)


@auth_required(owner_only=True)
async def cb_logpic_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = get_db(context)
    await db.set_setting("log_photo", "__NONE__")
    await update.callback_query.answer("🗑 Logger photo removed.")
    await cb_logpic_menu(update, context)


@auth_required(owner_only=True)
async def cmd_setlogpic(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner shortcut: reply to a photo with /setlogpic, or /setlogpic <image_url>."""
    msg = update.effective_message
    if not msg:
        return
    db = get_db(context)

    if msg.reply_to_message and msg.reply_to_message.photo:
        file_id = msg.reply_to_message.photo[-1].file_id
        await db.set_setting("log_photo", file_id)
        await msg.reply_text("✅ <b>Logger banner photo updated!</b> Tap Test Logger in /owner to verify.", parse_mode=ParseMode.HTML)
        return

    if context.args and context.args[0].startswith(("http://", "https://")):
        await db.set_setting("log_photo", context.args[0].strip())
        await msg.reply_text("✅ <b>Logger banner photo URL saved!</b> Tap Test Logger in /owner to verify.", parse_mode=ParseMode.HTML)
        return

    await cb_logpic_menu(update, context)


@auth_required()
async def handle_photo_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Captures a Telegram photo when the user is in 'set_start_photo' or 'set_log_photo' state."""
    state = context.user_data.get("awaiting")
    if not isinstance(state, dict):
        return
    stype = state.get("type")
    if stype not in ("set_start_photo", "set_log_photo"):
        return
    msg = update.effective_message
    if not msg or not msg.photo:
        return

    file_id = msg.photo[-1].file_id
    db = get_db(context)
    context.user_data.pop("awaiting", None)

    if stype == "set_log_photo":
        await db.set_setting("log_photo", file_id)
        await msg.reply_text(
            "✅ <b>Logger Banner Photo Saved!</b>\nTap <b>Test Logger</b> below to preview it in your Logger Group.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(f"🧪 {sc('Test Logger')}", callback_data="set:log_test", api_kwargs={"style": "success"}),
                        InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu", api_kwargs={"style": "primary"}),
                    ]
                ]
            ),
        )
        return

    await db.set_setting("start_photo", file_id)
    await msg.reply_text(
        "✅ <b>Start Banner Photo Saved!</b>\nSend /start to preview your updated dashboard.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home"),
                    InlineKeyboardButton(f"🎨 {sc('Settings')}", callback_data="set:menu"),
                ]
            ]
        ),
    )


async def process_start_photo_url(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    url = raw_text.strip()
    if not url.startswith(("http://", "https://")):
        await update.effective_message.reply_text(
            "⚠️ Send a Telegram <b>Photo</b> or a valid <code>https://</code> image URL (or /cancel).",
            parse_mode=ParseMode.HTML,
        )
        return
    db = get_db(context)
    await db.set_setting("start_photo", url)
    context.user_data.pop("awaiting", None)
    await update.effective_message.reply_text(
        "✅ <b>Start Banner Photo URL Saved!</b> Send /start to see it.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")]]),
    )


async def process_log_photo_url(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    url = raw_text.strip()
    if not url.startswith(("http://", "https://")):
        await update.effective_message.reply_text(
            "⚠️ Send a Telegram <b>Photo</b> or a valid <code>https://</code> image URL (or /cancel).",
            parse_mode=ParseMode.HTML,
        )
        return
    db = get_db(context)
    await db.set_setting("log_photo", url)
    context.user_data.pop("awaiting", None)
    await update.effective_message.reply_text(
        "✅ <b>Logger Banner Photo URL Saved!</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🧪 {sc('Test Logger')}", callback_data="set:log_test", api_kwargs={"style": "success"}),
                    InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu", api_kwargs={"style": "primary"}),
                ]
            ]
        ),
    )


# ── Logger Group Manager (/setlog) ────────────────────────────────────────────

@auth_required()
async def cb_log_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    log_id = await get_log_group_id(context.application)
    log_pic = await get_log_photo(context.application)
    owner = await is_owner(update.effective_user.id)
    status = f"🟢 Active: <code>{log_id}</code>" if log_id else "⚪ Not configured"
    pic_st = "🟢 Custom Set" if log_pic else "⚪ Text Only"

    text = (
        f"{ego_header('Telegram Logger Group', '📡')}\n"
        f"• <b>{sc('Logger ID')}:</b> {status}\n"
        f"• <b>{sc('Logger Pic')}:</b> {pic_st}\n"
        f""
        f"Logs startup alerts, deploys, watchdog auto-heals, GitHub auto-deploys & unauthorized attempts.\n"
        f"<i>Add this bot as Admin in your log group/channel, then set its ID (e.g. <code>-1001234567890</code>).</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    top_row = [InlineKeyboardButton(f"✏️ {sc('Set Logger ID')}", callback_data="set:log_ask", api_kwargs={"style": "primary"})]
    if owner:
        top_row.append(InlineKeyboardButton(f"🖼 {sc('Logger Pic')}", callback_data="set:logpic_menu", api_kwargs={"style": "success"}))
    rows = [top_row]
    if log_id:
        rows.append(
            [
                InlineKeyboardButton(f"🧪 {sc('Test Logger')}", callback_data="set:log_test", api_kwargs={"style": "success"}),
                InlineKeyboardButton(f"🗑 {sc('Disable')}", callback_data="set:log_clear", api_kwargs={"style": "danger"}),
            ]
        )
    back_row = [InlineKeyboardButton(f"⬅️ {sc('Settings')}", callback_data="set:menu")]
    if owner:
        back_row.insert(0, InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu"))
    rows.append(back_row)
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_log_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "set_log_group"}
    await safe_edit_or_reply(
        update,
        f"{ego_header('Set Logger Group ID', '📡')}\n"
        f"Send the numeric Group or Channel ID (example: <code>-1001234567890</code>).\n"
        f"<i>Send /cancel to abort.</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="set:log_menu")]]),
    )


@auth_required()
async def cb_log_test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ok = await log_event(
        context,
        "Logger Test Successful",
        [f"• Triggered by <b>{h(update.effective_user.full_name)}</b> (<code>{update.effective_user.id}</code>)"],
        icon="🧪",
    )
    if ok:
        await update.callback_query.answer("✅ Test log sent to your Logger Group!", show_alert=True)
    else:
        await update.callback_query.answer(
            "❌ Failed to post! Make sure Logger ID is set and the bot is Admin in that group/channel.",
            show_alert=True,
        )


@auth_required()
async def cb_log_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = get_db(context)
    await db.set_setting("log_group_id", "0")
    await update.callback_query.answer("🗑 Logger disabled.")
    await cb_log_menu(update, context)


@auth_required()
async def cmd_setlog(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args and context.args[0].lstrip("-").isdigit():
        await process_set_log_group(update, context, context.args[0])
        return
    await cb_log_menu(update, context)


async def process_set_log_group(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    cleaned = raw_text.strip()
    if not cleaned.lstrip("-").isdigit():
        await update.effective_message.reply_text(
            "⚠️ Invalid chat ID. Example: <code>-1001234567890</code> (or /cancel).",
            parse_mode=ParseMode.HTML,
        )
        return
    db = get_db(context)
    await db.set_setting("log_group_id", cleaned)
    context.user_data.pop("awaiting", None)

    ok = await log_event(
        context,
        "Logger Connected",
        [f"• Configured by <b>{h(update.effective_user.full_name)}</b> (<code>{update.effective_user.id}</code>)"],
        icon="✅",
    )
    note = "✅ Test message delivered to the log group!" if ok else "⚠️ Saved, but couldn't post yet—make sure the bot is Admin in that chat."
    await update.effective_message.reply_text(
        f"📡 <b>Logger Group Saved:</b> <code>{h(cleaned)}</code>\n{note}",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🖼 {sc('Set Logger Pic')}", callback_data="set:logpic_menu", api_kwargs={"style": "success"}),
                    InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu", api_kwargs={"style": "primary"}),
                ]
            ]
        ),
    )


# ── Owner-Only Access / Sudo UI ───────────────────────────────────────────────

@auth_required(owner_only=True)
async def cb_sudo_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    db = get_db(context)
    sudos = await db.list_sudos()

    if not sudos:
        body = "No extra users added yet. Only <b>Owner</b> can access this bot."
    else:
        body = "\n".join(f"• <a href=\"tg://user?id={uid}\">User</a> — <code>{uid}</code>" for uid in sudos)

    text = (
        f"{ego_header('Approved Users (Sudo)', '👥')}\n"
        f"{body}\n"
        f"Only users added here (plus Owner) can access this bot.\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = []
    for uid in sudos:
        rows.append([InlineKeyboardButton(f"🗑 Remove {uid}", callback_data=f"set:sudo_rm:{uid}", api_kwargs={"style": "danger"})])
    rows.append([InlineKeyboardButton(f"➕ {sc('Add Approved User')}", callback_data="set:sudo_add", api_kwargs={"style": "success"})])
    rows.append([
        InlineKeyboardButton(f"👑 {sc('Owner Panel')}", callback_data="owner:menu"),
        InlineKeyboardButton(f"⬅️ {sc('Settings')}", callback_data="set:menu"),
    ])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required(owner_only=True)
async def cb_sudo_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "add_sudo_ui"}
    await safe_edit_or_reply(
        update,
        f"{ego_header('Add Approved User', '➕')}\n"
        f"Send the numeric Telegram <b>User ID</b> of the person you want to grant access to.\n"
        f"<i>Send /cancel to abort.</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="set:sudo_menu")]]),
    )


@auth_required(owner_only=True)
async def cb_sudo_rm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = int(update.callback_query.data.split(":")[2])
    db = get_db(context)
    await db.remove_sudo(uid)
    await update.callback_query.answer(f"🗑 Removed user {uid}.")
    await log_event(
        context,
        "Sudo User Removed",
        [
            f"• <b>Removed ID:</b> <code>{uid}</code>",
            f"• <b>By:</b> <code>{update.effective_user.id}</code>",
        ],
        icon="👥",
    )
    await cb_sudo_menu(update, context)


async def process_add_sudo_ui(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    cleaned = raw_text.strip()
    if not cleaned.isdigit():
        await update.effective_message.reply_text("⚠️ Please send a valid numeric Telegram User ID (or /cancel).")
        return
    uid = int(cleaned)
    db = get_db(context)
    await db.add_sudo(uid, update.effective_user.id)
    context.user_data.pop("awaiting", None)
    await log_event(
        context,
        "Sudo User Added",
        [
            f"• <b>Added ID:</b> <code>{uid}</code>",
            f"• <b>By:</b> <code>{update.effective_user.id}</code>",
        ],
        icon="👥",
    )
    await update.effective_message.reply_text(
        f"✅ Granted bot access to <code>{uid}</code>.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"👥 {sc('Access List')}", callback_data="set:sudo_menu")]]),
    )


def register(app) -> None:
    app.add_handler(CommandHandler("owner", owner_panel))
    app.add_handler(CommandHandler("settings", settings_menu))
    app.add_handler(CommandHandler("setpic", cmd_setpic))
    app.add_handler(CommandHandler("setlog", cmd_setlog))
    app.add_handler(CommandHandler("setlogpic", cmd_setlogpic))

    app.add_handler(CallbackQueryHandler(owner_panel, pattern=r"^owner:menu$"))
    app.add_handler(CallbackQueryHandler(settings_menu, pattern=r"^set:menu$"))
    app.add_handler(CallbackQueryHandler(cb_pic_menu, pattern=r"^set:pic_menu$"))
    app.add_handler(CallbackQueryHandler(cb_pic_ask, pattern=r"^set:pic_ask$"))
    app.add_handler(CallbackQueryHandler(cb_pic_preview, pattern=r"^set:pic_preview$"))
    app.add_handler(CallbackQueryHandler(cb_pic_clear, pattern=r"^set:pic_clear$"))

    app.add_handler(CallbackQueryHandler(cb_logpic_menu, pattern=r"^set:logpic_menu$"))
    app.add_handler(CallbackQueryHandler(cb_logpic_ask, pattern=r"^set:logpic_ask$"))
    app.add_handler(CallbackQueryHandler(cb_logpic_preview, pattern=r"^set:logpic_preview$"))
    app.add_handler(CallbackQueryHandler(cb_logpic_clear, pattern=r"^set:logpic_clear$"))

    app.add_handler(CallbackQueryHandler(cb_log_menu, pattern=r"^set:log_menu$"))
    app.add_handler(CallbackQueryHandler(cb_log_ask, pattern=r"^set:log_ask$"))
    app.add_handler(CallbackQueryHandler(cb_log_test, pattern=r"^set:log_test$"))
    app.add_handler(CallbackQueryHandler(cb_log_clear, pattern=r"^set:log_clear$"))

    app.add_handler(CallbackQueryHandler(cb_sudo_menu, pattern=r"^set:sudo_menu$"))
    app.add_handler(CallbackQueryHandler(cb_sudo_add, pattern=r"^set:sudo_add$"))
    app.add_handler(CallbackQueryHandler(cb_sudo_rm, pattern=r"^set:sudo_rm:\d+$"))

    app.add_handler(MessageHandler(filters.PHOTO, handle_photo_upload))
