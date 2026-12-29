from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from bot.handlers import auth_required, get_db, get_github_token, get_heroku_client, safe_edit_or_reply
from bot.heroku_api import HerokuAPIError, HerokuClient, clean_heroku_api_key
from bot.ui import h, mask_secret, sc


# ── Heroku Accounts ───────────────────────────────────────────────────────────

@auth_required()
async def accounts_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    db = get_db(context)
    accounts = await db.list_accounts()

    if not accounts:
        text = (
            f"👤 <b>{sc('Heroku Accounts')}</b>\n\n"
            f"No Heroku accounts are saved yet.\n"
            f"Tap <b>+ Add Account</b> and paste your Heroku API Key from:\n"
            f"<code>dashboard.heroku.com/account</code>"
        )
    else:
        lines = [f"👤 <b>{sc('Heroku Accounts')}</b>\n", "Tap an account to switch active profile:\n"]
        for acc in accounts:
            badge = "🟢 ACTIVE" if acc["is_active"] else "⚪"
            lines.append(
                f"{badge} <b>{h(acc['label'])}</b> — <code>{h(acc['email'] or 'N/A')}</code> "
                f"(<code>{mask_secret(acc['api_key'], 3)}</code>)"
            )
        text = "\n".join(lines)

    rows = []
    for acc in accounts:
        prefix = "✅ " if acc["is_active"] else "🔄 "
        rows.append(
            [
                InlineKeyboardButton(f"{prefix}{acc['label']}", callback_data=f"acc:switch:{acc['id']}"),
                InlineKeyboardButton("🗑", callback_data=f"acc:del:{acc['id']}"),
            ]
        )

    action_row = [InlineKeyboardButton(f"➕ {sc('Add Account')}", callback_data="acc:add")]
    if accounts:
        action_row.append(InlineKeyboardButton(f"📊 {sc('Account Info')}", callback_data="acc:info"))
    rows.append(action_row)
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])

    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_acc_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "add_account"}
    text = (
        f"➕ <b>{sc('Add Heroku Account')}</b>\n\n"
        f"Send your <b>Heroku API Key</b> (or <code>Label | API_KEY</code>).\n"
        f"Example:\n"
        f"<code>Main Account | HRKU-AAxxxxxxxx...</code>\n\n"
        f"<i>Your message will be deleted immediately after saving for security. Send /cancel to abort.</i>"
    )
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="acc:menu")]])
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_acc_switch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    acc_id = int(update.callback_query.data.split(":")[2])
    db = get_db(context)
    await db.set_active_account(acc_id)
    await update.callback_query.answer("✅ Switched active Heroku account!")
    await accounts_menu(update, context)


@auth_required()
async def cb_acc_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    acc_id = int(update.callback_query.data.split(":")[2])
    db = get_db(context)
    await db.delete_account(acc_id)
    await update.callback_query.answer("🗑 Account removed.")
    await accounts_menu(update, context)


@auth_required()
async def cb_acc_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer("Fetching account info...")
    client, acc = await get_heroku_client(context)
    if not client or not acc:
        await safe_edit_or_reply(update, "⚠️ No active Heroku account found.")
        return

    try:
        info = await client.get_account()
        apps = await client.list_apps()
    except HerokuAPIError as exc:
        await safe_edit_or_reply(
            update,
            f"❌ <b>Heroku Error:</b> {h(exc.message)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="acc:menu")]]),
        )
        return

    verified = "✅ Verified" if info.get("verified") else "⚠️ Unverified"
    two_fa = "🔒 Enabled" if info.get("two_factor_authentication") else "🔓 Disabled"
    text = (
        f"📊 <b>{sc('Heroku Account Profile')}</b>\n\n"
        f"• <b>Label:</b> {h(acc['label'])}\n"
        f"• <b>Name:</b> {h(info.get('name') or 'N/A')}\n"
        f"• <b>Email:</b> <code>{h(info.get('email') or 'N/A')}</code>\n"
        f"• <b>Status:</b> {verified}\n"
        f"• <b>2FA:</b> {two_fa}\n"
        f"• <b>Total Apps:</b> <code>{len(apps)}</code>\n"
        f"• <b>Created:</b> <code>{h((info.get('created_at') or '')[:10])}</code>"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"📦 {sc('View Apps')}", callback_data="apps:list:0"),
                InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="acc:menu"),
            ]
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=markup)


async def process_add_account_input(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    msg = update.effective_message
    # Delete user message containing raw API key for safety
    try:
        await msg.delete()
    except Exception:
        pass

    if "|" in raw_text:
        label, api_key = [p.strip() for p in raw_text.split("|", 1)]
    else:
        label, api_key = "", raw_text.strip()

    api_key = clean_heroku_api_key(api_key)
    if not api_key:
        await update.effective_chat.send_message("⚠️ Empty API key. Try again or send /cancel.")
        return

    status_msg = await update.effective_chat.send_message("⏳ Verifying Heroku API key...")
    session = context.application.bot_data.get("http_session")
    client = HerokuClient(api_key, session=session)
    try:
        info = await client.get_account()
    except HerokuAPIError as exc:
        prefix = api_key[:8] if len(api_key) >= 8 else api_key
        suffix = api_key[-4:] if len(api_key) >= 4 else ""
        hint = ""
        if api_key.lower().startswith("hrku-") and not api_key.startswith("HRKU-"):
            hint = "\n💡 <i>Key lowercase me copy hui hai — CAPITAL HRKU-... bhejo.</i>"
        elif api_key.startswith("HRKU-") and len(api_key) != 65:
            hint = f"\n💡 <i>HRKU key 65 chars ki hoti hai (aapki {len(api_key)} chars ki hai — aadhi copy hui hai).</i>"
        await status_msg.edit_text(
            f"❌ <b>Verification failed:</b> {h(exc.message)}\n"
            f"<code>len={len(api_key)} | {h(prefix)}...{h(suffix)} | HTTP {exc.status}</code>"
            f"{hint}\n\nSend a valid Heroku API key or /cancel.",
            parse_mode=ParseMode.HTML,
        )
        return

    email = info.get("email") or ""
    final_label = label or (email.split("@")[0] if email else "Heroku Account")
    db = get_db(context)
    await db.add_account(final_label, email, api_key, make_active=True)
    context.user_data.pop("awaiting", None)

    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"📦 {sc('My Apps')}", callback_data="apps:list:0", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"🚀 {sc('Host Bot')}", callback_data="deploy:start"),
            ],
            [InlineKeyboardButton(f"👤 {sc('Accounts')}", callback_data="acc:menu")],
        ]
    )
    await status_msg.edit_text(
        f"✅ <b>Heroku Account Connected!</b>\n\n"
        f"• <b>Label:</b> {h(final_label)}\n"
        f"• <b>Email:</b> <code>{h(email or 'N/A')}</code>\n"
        f"• <b>Status:</b> Active",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


# ── Saved Repo Presets ────────────────────────────────────────────────────────

@auth_required()
async def repos_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    db = get_db(context)
    repos = await db.list_repos()

    if not repos:
        text = (
            f"📁 <b>{sc('Saved Repo Presets')}</b>\n\n"
            f"Save your frequently hosted bot repositories here so you can deploy them in 1 tap during /host."
        )
    else:
        lines = [f"📁 <b>{sc('Saved Repo Presets')}</b>\n"]
        for r in repos:
            br = f" <code>[{h(r['default_branch'])}]</code>" if r["default_branch"] else ""
            lines.append(f"• <b>{h(r['name'])}</b>{br}\n  <code>{h(r['repo_url'])}</code>")
        text = "\n".join(lines)

    rows = []
    for r in repos:
        rows.append(
            [
                InlineKeyboardButton(f"🚀 {r['name']}", callback_data=f"deploy:preset:{r['id']}"),
                InlineKeyboardButton("🗑", callback_data=f"repo:del:{r['id']}"),
            ]
        )
    rows.append([InlineKeyboardButton(f"➕ {sc('Add Repo Preset')}", callback_data="repo:add", api_kwargs={"style": "success"})])
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_repo_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "add_repo"}
    text = (
        f"➕ <b>{sc('Save Repo Preset')}</b>\n\n"
        f"Send in this format:\n"
        f"<code>Name | GitHub_URL | optional_branch</code>\n\n"
        f"Example:\n"
        f"<code>My Music Bot | https://github.com/user/music-bot | main</code>\n\n"
        f"Send /cancel to abort."
    )
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="repo:menu")]])
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_repo_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    repo_id = int(update.callback_query.data.split(":")[2])
    db = get_db(context)
    await db.delete_repo(repo_id)
    await update.callback_query.answer("🗑 Repo preset deleted.")
    await repos_menu(update, context)


async def process_add_repo_input(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    from bot.github_api import canonical_repo_url, parse_repo_url

    parts = [p.strip() for p in raw_text.split("|")]
    if len(parts) < 2:
        await update.effective_message.reply_text(
            "⚠️ Use format: <code>Name | https://github.com/user/repo | branch</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    name = parts[0]
    raw_url = parts[1]
    branch = parts[2] if len(parts) >= 3 else ""
    try:
        owner, repo = parse_repo_url(raw_url)
    except ValueError as exc:
        await update.effective_message.reply_text(f"⚠️ {h(str(exc))}", parse_mode=ParseMode.HTML)
        return

    db = get_db(context)
    await db.add_repo(name, canonical_repo_url(owner, repo), branch)
    context.user_data.pop("awaiting", None)
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"📁 {sc('Saved Repos')}", callback_data="repo:menu"),
                InlineKeyboardButton(f"🚀 {sc('Host Now')}", callback_data="deploy:start"),
            ]
        ]
    )
    await update.effective_message.reply_text(
        f"✅ Saved preset <b>{h(name)}</b> (<code>{h(owner)}/{h(repo)}</code>).",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


# ── GitHub Token (Private Repos) ──────────────────────────────────────────────

@auth_required()
async def github_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    token = await get_github_token(context)
    status = f"🟢 Configured (<code>{mask_secret(token, 4)}</code>)" if token else "⚪ Not set (Public repos only)"
    text = (
        f"🔐 <b>{sc('GitHub Token Manager')}</b>\n\n"
        f"<b>Status:</b> {status}\n\n"
        f"Adding a GitHub Personal Access Token (with <code>repo</code> scope) lets you deploy "
        f"<b>Private GitHub Repositories</b> directly to Heroku and avoids GitHub API rate limits."
    )
    rows = [[InlineKeyboardButton(f"✏️ {sc('Set / Update Token')}", callback_data="gh:set")]]
    if token:
        rows.append([InlineKeyboardButton(f"🗑 {sc('Remove Token')}", callback_data="gh:clear", api_kwargs={"style": "danger"})])
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_gh_set(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "set_gh_token"}
    text = (
        f"🔐 <b>{sc('Set GitHub Token')}</b>\n\n"
        f"Send your GitHub Personal Access Token (<code>ghp_...</code> or <code>github_pat_...</code>).\n"
        f"<i>Your message will be deleted immediately after saving. Send /cancel to abort.</i>"
    )
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="gh:menu")]])
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_gh_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = get_db(context)
    await db.delete_setting("github_token")
    await update.callback_query.answer("🗑 Saved GitHub token removed.")
    await github_menu(update, context)


async def process_set_gh_token(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    try:
        await update.effective_message.delete()
    except Exception:
        pass
    token = raw_text.strip()
    if len(token) < 10:
        await update.effective_chat.send_message("⚠️ That does not look like a valid GitHub token. Try again or /cancel.")
        return
    db = get_db(context)
    await db.set_setting("github_token", token)
    context.user_data.pop("awaiting", None)
    await update.effective_chat.send_message(
        f"✅ <b>GitHub Token Saved!</b> (<code>{mask_secret(token, 4)}</code>)\n"
        f"You can now deploy private GitHub repositories.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")]]),
    )


# ── Sudo Management (Owner Only) ──────────────────────────────────────────────

@auth_required(owner_only=True)
async def cmd_addsudo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target_id = None
    if context.args and context.args[0].isdigit():
        target_id = int(context.args[0])
    elif update.effective_message.reply_to_message and update.effective_message.reply_to_message.from_user:
        target_id = update.effective_message.reply_to_message.from_user.id

    if not target_id:
        await update.effective_message.reply_text("Usage: <code>/addsudo 123456789</code> (or reply to a user).", parse_mode=ParseMode.HTML)
        return

    db = get_db(context)
    await db.add_sudo(target_id, update.effective_user.id)
    await update.effective_message.reply_text(f"✅ Added <code>{target_id}</code> as a Sudo user.", parse_mode=ParseMode.HTML)


@auth_required(owner_only=True)
async def cmd_rmsudo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: <code>/rmsudo 123456789</code>", parse_mode=ParseMode.HTML)
        return
    target_id = int(context.args[0])
    db = get_db(context)
    removed = await db.remove_sudo(target_id)
    msg = f"🗑 Removed <code>{target_id}</code> from Sudo users." if removed else f"ℹ️ <code>{target_id}</code> was not in Sudo list."
    await update.effective_message.reply_text(msg, parse_mode=ParseMode.HTML)


@auth_required(owner_only=True)
async def cmd_sudos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = get_db(context)
    sudos = await db.list_sudos()
    if not sudos:
        await update.effective_message.reply_text("ℹ️ No Sudo users added yet.")
        return
    lines = ["👥 <b>Authorized Sudo Users</b>\n"] + [f"• <code>{uid}</code>" for uid in sudos]
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


def register(app) -> None:
    app.add_handler(CommandHandler("accounts", accounts_menu))
    app.add_handler(CommandHandler("repos", repos_menu))
    app.add_handler(CommandHandler("setgh", github_menu))
    app.add_handler(CommandHandler("addsudo", cmd_addsudo))
    app.add_handler(CommandHandler("rmsudo", cmd_rmsudo))
    app.add_handler(CommandHandler("sudos", cmd_sudos))

    app.add_handler(CallbackQueryHandler(accounts_menu, pattern=r"^acc:menu$"))
    app.add_handler(CallbackQueryHandler(cb_acc_add, pattern=r"^acc:add$"))
    app.add_handler(CallbackQueryHandler(cb_acc_switch, pattern=r"^acc:switch:\d+$"))
    app.add_handler(CallbackQueryHandler(cb_acc_delete, pattern=r"^acc:del:\d+$"))
    app.add_handler(CallbackQueryHandler(cb_acc_info, pattern=r"^acc:info$"))

    app.add_handler(CallbackQueryHandler(repos_menu, pattern=r"^repo:menu$"))
    app.add_handler(CallbackQueryHandler(cb_repo_add, pattern=r"^repo:add$"))
    app.add_handler(CallbackQueryHandler(cb_repo_delete, pattern=r"^repo:del:\d+$"))

    app.add_handler(CallbackQueryHandler(github_menu, pattern=r"^gh:menu$"))
    app.add_handler(CallbackQueryHandler(cb_gh_set, pattern=r"^gh:set$"))
    app.add_handler(CallbackQueryHandler(cb_gh_clear, pattern=r"^gh:clear$"))
