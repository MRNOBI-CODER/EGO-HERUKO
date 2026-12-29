from __future__ import annotations

import io
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, ContextTypes

from bot.handlers import auth_required, get_heroku_client, safe_edit_or_reply
from bot.heroku_api import HerokuAPIError
from bot.ui import cb_store, format_env_text, h, mask_secret, paginate, parse_env_text, sc


@auth_required()
async def cb_vars_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    parts = update.callback_query.data.split(":")
    app_tok = parts[2]
    page = int(parts[3]) if len(parts) > 3 else 0
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired. Re-open app from /apps.", show_alert=True)
        return

    await update.callback_query.answer()
    client, _ = await get_heroku_client(context)
    if not client:
        await safe_edit_or_reply(update, "⚠️ No active Heroku account.")
        return

    try:
        env_vars = await client.get_config_vars(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(
            update,
            f"❌ <b>Failed to load config vars:</b> {h(exc.message)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"app:view:{app_tok}")]]),
        )
        return

    keys = sorted(env_vars.keys())
    page_keys, safe_page, total_pages = paginate(keys, page, per_page=10)

    text = (
        f"🔐 <b>{sc('Config Vars')}</b> — <code>{h(app_name)}</code>\n"
        f"<b>Total:</b> <code>{len(keys)}</code>  •  <b>Page:</b> <code>{safe_page + 1}/{total_pages}</code>\n\n"
        f"Tap a variable to view, edit, or delete it:"
    )

    rows = []
    for i in range(0, len(page_keys), 2):
        row = []
        for k in page_keys[i : i + 2]:
            vt = cb_store.put((app_name, k))
            row.append(InlineKeyboardButton(k[:28], callback_data=f"cv:view:{vt}:0"))
        rows.append(row)

    nav = []
    if safe_page > 0:
        nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"cv:list:{app_tok}:{safe_page - 1}"))
    if safe_page + 1 < total_pages:
        nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"cv:list:{app_tok}:{safe_page + 1}"))
    if nav:
        rows.append(nav)

    rows.append(
        [
            InlineKeyboardButton(f"➕ {sc('Add Var')}", callback_data=f"cv:add:{app_tok}", api_kwargs={"style": "success"}),
            InlineKeyboardButton(f"⚡ {sc('Bulk .env')}", callback_data=f"cv:bulk:{app_tok}"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(f"📋 {sc('Clone Vars')}", callback_data=f"cv:clone:{app_tok}", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"📤 {sc('Export .env')}", callback_data=f"cv:export:{app_tok}"),
        ]
    )
    rows.append([InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")])

    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_var_clone_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    target_app = cb_store.get(app_tok)
    if not target_app:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    try:
        apps = [a["name"] for a in await client.list_apps() if a["name"] != target_app]
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    if not apps:
        await safe_edit_or_reply(
            update,
            f"ℹ️ No other apps found on this account to clone config vars from.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"cv:list:{app_tok}:0")]]),
        )
        return

    rows = []
    for i in range(0, min(len(apps), 12), 2):
        row = []
        for src_name in apps[i : i + 2]:
            ct = cb_store.put((target_app, src_name))
            row.append(InlineKeyboardButton(f"📥 {src_name[:22]}", callback_data=f"cv:clonego:{ct}"))
        rows.append(row)
    rows.append([InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"cv:list:{app_tok}:0")])

    await safe_edit_or_reply(
        update,
        f"📋 <b>{sc('Clone Config Vars')}</b>\n\n"
        f"Choose a source app to copy all its config vars into <code>{h(target_app)}</code>:",
        reply_markup=InlineKeyboardMarkup(rows),
    )


@auth_required()
async def cb_var_clone_exec(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ct = update.callback_query.data.split(":")[2]
    pair = cb_store.get(ct)
    if not pair:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    target_app, src_app = pair
    app_tok = cb_store.put(target_app)

    client, _ = await get_heroku_client(context)
    try:
        src_vars = await client.get_config_vars(src_app)
        if not src_vars:
            await update.callback_query.answer(f"ℹ️ {src_app} has no config vars.", show_alert=True)
            return
        await client.patch_config_vars(target_app, src_vars)
        await update.callback_query.answer(f"✅ Cloned {len(src_vars)} vars from {src_app}!", show_alert=True)
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:160]}", show_alert=True)
        return

    update.callback_query.data = f"cv:list:{app_tok}:0"
    await cb_vars_list(update, context)


@auth_required()
async def cb_var_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    parts = update.callback_query.data.split(":")
    vt = parts[2]
    reveal = parts[3] == "1" if len(parts) > 3 else False
    pair = cb_store.get(vt)
    if not pair:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, var_key = pair
    app_tok = cb_store.put(app_name)
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    try:
        env_vars = await client.get_config_vars(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    val = env_vars.get(var_key, "")
    shown = h(val) if reveal else h(mask_secret(val))
    toggle_label = f"🙈 {sc('Hide')}" if reveal else f"👁 {sc('Reveal')}"
    toggle_flag = "0" if reveal else "1"

    text = (
        f"🔑 <b>{h(var_key)}</b>\n"
        f"<b>App:</b> <code>{h(app_name)}</code>\n\n"
        f"<b>Value:</b>\n<code>{shown}</code>"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(toggle_label, callback_data=f"cv:view:{vt}:{toggle_flag}"),
                InlineKeyboardButton(f"✏️ {sc('Edit')}", callback_data=f"cv:edit:{vt}"),
            ],
            [
                InlineKeyboardButton(f"🗑 {sc('Delete')}", callback_data=f"cv:del:{vt}", api_kwargs={"style": "danger"}),
                InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"cv:list:{app_tok}:0"),
            ],
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_var_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    vt = update.callback_query.data.split(":")[2]
    pair = cb_store.get(vt)
    if not pair:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, var_key = pair
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "edit_var", "app_name": app_name, "var_key": var_key}
    await safe_edit_or_reply(
        update,
        f"✏️ Send the new value for <code>{h(var_key)}</code> on <code>{h(app_name)}</code>.\n"
        f"<i>Send /cancel to abort.</i>",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Cancel')}", callback_data=f"cv:view:{vt}:0", api_kwargs={"style": "danger"})]]),
    )


@auth_required()
async def cb_var_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    vt = update.callback_query.data.split(":")[2]
    pair = cb_store.get(vt)
    if not pair:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, var_key = pair
    app_tok = cb_store.put(app_name)
    client, _ = await get_heroku_client(context)
    try:
        await client.patch_config_vars(app_name, {var_key: None})
        await update.callback_query.answer(f"🗑 Deleted {var_key}")
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:150]}", show_alert=True)
        return

    update.callback_query.data = f"cv:list:{app_tok}:0"
    await cb_vars_list(update, context)


@auth_required()
async def cb_var_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "add_var", "app_name": app_name}
    await safe_edit_or_reply(
        update,
        f"➕ <b>{sc('Add Config Var')}</b> — <code>{h(app_name)}</code>\n\n"
        f"Send in format: <code>KEY=VALUE</code>\n"
        f"Example: <code>LOG_LEVEL=INFO</code>\n\n"
        f"<i>Send /cancel to abort.</i>",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"cv:list:{app_tok}:0")]]),
    )


@auth_required()
async def cb_var_bulk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "bulk_vars", "app_name": app_name}
    await safe_edit_or_reply(
        update,
        f"⚡ <b>{sc('Bulk .env Import')}</b> — <code>{h(app_name)}</code>\n\n"
        f"Paste multiple <code>KEY=VALUE</code> lines in a single message:\n"
        f"<pre>API_ID=123456\nAPI_HASH=abcdef...\nBOT_TOKEN=1234:xyz...</pre>\n"
        f"<i>Existing keys will be updated; your message will be auto-deleted for security. Send /cancel to abort.</i>",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"cv:list:{app_tok}:0")]]),
    )


@auth_required()
async def cb_var_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("📤 Exporting .env file...")
    client, _ = await get_heroku_client(context)
    try:
        env_vars = await client.get_config_vars(app_name)
    except HerokuAPIError as exc:
        await update.effective_chat.send_message(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)
        return

    content = format_env_text(env_vars).encode("utf-8")
    bio = io.BytesIO(content)
    bio.name = f"{app_name}.env"
    await update.effective_chat.send_document(
        document=bio,
        caption=f"📤 Exported <code>{len(env_vars)}</code> config vars for <code>{h(app_name)}</code>.",
        parse_mode=ParseMode.HTML,
    )


async def process_var_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE, state: dict, raw_text: str) -> None:
    app_name = state["app_name"]
    app_tok = cb_store.put(app_name)
    client, _ = await get_heroku_client(context)
    if not client:
        await update.effective_message.reply_text("⚠️ No active Heroku account.")
        return

    try:
        await update.effective_message.delete()
    except Exception:
        pass

    kind = state["type"]
    updates: dict[str, str] = {}
    if kind == "edit_var":
        updates = {state["var_key"]: raw_text.strip()}
    elif kind in ("add_var", "bulk_vars"):
        updates = parse_env_text(raw_text)
        if not updates:
            await update.effective_chat.send_message(
                "⚠️ No valid <code>KEY=VALUE</code> pairs detected. Try again or /cancel.",
                parse_mode=ParseMode.HTML,
            )
            return

    try:
        await client.patch_config_vars(app_name, updates)
    except HerokuAPIError as exc:
        await update.effective_chat.send_message(f"❌ <b>Heroku Error:</b> {h(exc.message)}", parse_mode=ParseMode.HTML)
        return

    context.user_data.pop("awaiting", None)
    keys_preview = ", ".join(f"<code>{h(k)}</code>" for k in list(updates.keys())[:10])
    extra = f" (+{len(updates) - 10} more)" if len(updates) > 10 else ""
    await update.effective_chat.send_message(
        f"✅ Updated <b>{len(updates)}</b> config var(s) on <code>{h(app_name)}</code>:\n{keys_preview}{extra}",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🔐 {sc('Config Vars')}", callback_data=f"cv:list:{app_tok}:0", api_kwargs={"style": "primary"}),
                    InlineKeyboardButton(f"📦 {sc('App Panel')}", callback_data=f"app:view:{app_tok}"),
                ]
            ]
        ),
    )


def register(app) -> None:
    app.add_handler(CallbackQueryHandler(cb_vars_list, pattern=r"^cv:list:[^:]+:\d+$"))
    app.add_handler(CallbackQueryHandler(cb_var_clone_menu, pattern=r"^cv:clone:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_var_clone_exec, pattern=r"^cv:clonego:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_var_view, pattern=r"^cv:view:[^:]+:[01]$"))
    app.add_handler(CallbackQueryHandler(cb_var_edit, pattern=r"^cv:edit:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_var_delete, pattern=r"^cv:del:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_var_add, pattern=r"^cv:add:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_var_bulk, pattern=r"^cv:bulk:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_var_export, pattern=r"^cv:export:[^:]+$"))
