from __future__ import annotations

import asyncio
import json
import re
import aiohttp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from bot.config import config
from bot.github_api import GitHubAPIError, GitHubClient, parse_repo_url
from bot.handlers import (
    auth_required,
    get_db,
    get_github_token,
    get_heroku_client,
    safe_edit_or_reply,
)
from bot.heroku_api import HerokuAPIError, HerokuClient
from bot.logger import log_event
from bot.ui import animate_status, cb_store, ego_footer, ego_header, generate_app_name, h, progress_bar, sc

BOT_TOKEN_KEYS = ("BOT_TOKEN", "TOKEN", "TG_BOT_TOKEN", "TELEGRAM_BOT_TOKEN")
HEX32_RE = re.compile(r"^[a-fA-F0-9]{32}$")
DOMAIN_RE = re.compile(r"^(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}$")


# ── 1. Pre-Flight Bot Health & Live BOT_TOKEN Validator ───────────────────────

async def _verify_tg_token(session: aiohttp.ClientSession, token: str) -> tuple[bool, str]:
    url = f"https://api.telegram.org/bot{token.strip()}/getMe"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            data = await resp.json(content_type=None)
            if resp.status == 200 and isinstance(data, dict) and data.get("ok"):
                u = data.get("result") or {}
                uname = u.get("username") or u.get("first_name") or "bot"
                return True, f"@{uname} (ID: {u.get('id')})"
            desc = data.get("description", f"HTTP {resp.status}") if isinstance(data, dict) else f"HTTP {resp.status}"
            return False, str(desc)
    except Exception as exc:
        return False, str(exc)[:80]


@auth_required()
async def cb_health_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("🩺 Running live health check...")

    client, _ = await get_heroku_client(context)
    if not client:
        return

    try:
        env_vars, formation, dynos = await asyncio.gather(
            client.get_config_vars(app_name),
            client.list_formation(app_name),
            client.list_dynos(app_name),
        )
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ <b>{sc('Health Check Error')}:</b> {h(exc.message)}")
        return

    checks: list[str] = []
    issues = 0

    # Dyno state check
    if not formation:
        checks.append("🔴 <b>Dynos:</b> No formation (deploy a build first)")
        issues += 1
    else:
        crashed = [d for d in dynos if str(d.get("state", "")).lower() == "crashed"]
        up = [d for d in dynos if str(d.get("state", "")).lower() == "up"]
        if crashed:
            checks.append(f"🔴 <b>Dynos:</b> {len(crashed)} crashed! Tap AI Diagnose or Restart.")
            issues += 1
        elif up:
            checks.append(f"🟢 <b>Dynos:</b> {len(up)} live & healthy")
        else:
            checks.append("🟡 <b>Dynos:</b> Scaled to 0 (stopped)")

    # Live Telegram BOT_TOKEN verification
    session = context.application.bot_data.get("http_session")
    own_session = session is None
    if own_session:
        session = aiohttp.ClientSession()
    try:
        token_key = next((k for k in BOT_TOKEN_KEYS if env_vars.get(k)), None)
        if token_key:
            ok, info = await _verify_tg_token(session, env_vars[token_key])
            if ok:
                checks.append(f"🟢 <b>{h(token_key)}:</b> Live — <code>{h(info)}</code>")
            else:
                checks.append(f"🔴 <b>{h(token_key)}:</b> Invalid/Revoked ({h(info)})")
                issues += 1
        else:
            checks.append("⚪ <b>BOT_TOKEN:</b> Not set in config vars")
    finally:
        if own_session:
            await session.close()

    # API_ID / API_HASH checks (for Pyrogram/Telethon bots)
    if "API_ID" in env_vars:
        if str(env_vars["API_ID"]).strip().isdigit():
            checks.append("🟢 <b>API_ID:</b> Valid numeric ID")
        else:
            checks.append("🔴 <b>API_ID:</b> Must be numeric!")
            issues += 1

    if "API_HASH" in env_vars:
        if HEX32_RE.match(str(env_vars["API_HASH"]).strip()):
            checks.append("🟢 <b>API_HASH:</b> Valid 32-char hex")
        else:
            checks.append("🟡 <b>API_HASH:</b> Unusual length/format")
            issues += 1

    # DB URI check
    for db_key in ("MONGO_DB_URI", "MONGODB_URI", "MONGO_URL", "DATABASE_URL"):
        if db_key in env_vars:
            val = str(env_vars[db_key]).strip()
            if val.startswith(("mongodb://", "mongodb+srv://", "postgres://", "postgresql://")):
                checks.append(f"🟢 <b>{h(db_key)}:</b> Valid connection URI")
            else:
                checks.append(f"🔴 <b>{h(db_key)}:</b> Invalid URI scheme!")
                issues += 1

    verdict = "🟢 All Systems Healthy" if issues == 0 else f"⚠️ {issues} Issue(s) Detected"
    text = (
        f"{ego_header('Bot Health Check', '🩺')}\n"
        f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code>\n"
        f"• <b>{sc('Verdict')}:</b> <b>{verdict}</b>\n"
        f""
        + "\n".join(f"• {c}" for c in checks)
        + f"\n{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = [
        [
            InlineKeyboardButton(f"🔄 {sc('Re-Check')}", callback_data=f"v5:health:{app_tok}"),
            InlineKeyboardButton(f"🧠 {sc('AI Diagnose')}", callback_data=f"ai:diagnose:{app_tok}", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"🔐 {sc('Config Vars')}", callback_data=f"cv:list:{app_tok}:0", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}"),
        ],
    ]
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ── 2. GitHub Auto-Deploy Toggle (CI/CD) ──────────────────────────────────────

@auth_required()
async def cb_autodeploy_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return

    db = get_db(context)
    acc = await db.get_active_account()
    if not acc:
        await update.callback_query.answer("⚠️ No active account.", show_alert=True)
        return

    existing = await db.get_autodeploy(app_name)
    if existing and existing.get("enabled"):
        await db.delete_autodeploy(app_name)
        await update.callback_query.answer("🔄 GitHub Auto-Deploy OFF")
    else:
        src = await db.get_app_source(app_name)
        if not src:
            await update.callback_query.answer(
                "⚠️ Link a GitHub repo first (deploy or re-deploy once).",
                show_alert=True,
            )
            return
        gh_token = await get_github_token(context)
        gh = GitHubClient(token=gh_token, session=context.application.bot_data.get("http_session"))
        try:
            owner, repo = parse_repo_url(src["repo_url"])
            latest = await gh.get_latest_commit(owner, repo, src["branch"])
            sha = latest["sha"]
        except (GitHubAPIError, ValueError) as exc:
            await update.callback_query.answer(f"❌ GitHub error: {str(exc)[:140]}", show_alert=True)
            return

        await db.set_autodeploy(app_name, int(acc["id"]), src["repo_url"], src["branch"], sha, enabled=1)
        await update.callback_query.answer(f"🔄 Auto-Deploy ON (watching {src['branch']} @ {sha[:7]})")

    # Refresh Watchdog & Automation screen
    from bot.handlers.pro_ops import cb_watchdog_app
    update.callback_query.data = f"wd:app:{app_tok}"
    await cb_watchdog_app(update, context)


# ── 3. Multi-Account Global App Finder ────────────────────────────────────────

@auth_required()
async def cmd_find(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip() if context.args else ""
    await run_global_find(update, context, query)


@auth_required()
async def cb_find_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = "global_find"
    text = (
        f"{ego_header('Global App Finder', '🔍')}\n"
        f"Send part of an app name (or tap <b>Show All</b>) to search across <b>ALL saved Heroku accounts</b>.\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = [
        [InlineKeyboardButton(f"🌐 {sc('Show All Apps')}", callback_data="v5:findall")],
        [InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")],
    ]
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_find_all(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer("🔍 Scanning all accounts...")
    await run_global_find(update, context, "")


async def run_global_find(update: Update, context: ContextTypes.DEFAULT_TYPE, query: str) -> None:
    db = get_db(context)
    accounts = await db.list_accounts()
    if not accounts:
        await safe_edit_or_reply(update, "⚠️ No Heroku accounts saved yet.")
        return

    session = context.application.bot_data.get("http_session")
    results = await asyncio.gather(
        *(HerokuClient(a["api_key"], session=session).list_apps() for a in accounts),
        return_exceptions=True,
    )

    q_low = query.lower().strip()
    matches: list[tuple[dict, str]] = []
    for acc, res in zip(accounts, results):
        if isinstance(res, Exception):
            continue
        for app in res:
            name = app.get("name", "")
            if not q_low or q_low in name.lower():
                matches.append((acc, name))

    if not matches:
        await safe_edit_or_reply(
            update,
            f"{ego_header('Global App Finder', '🔍')}\n"
            f"⚪ No app matching <code>{h(query)}</code> found across {len(accounts)} account(s).\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")]]),
        )
        return

    lines = [
        ego_header("Global App Finder", "🔍"),
        f"• <b>{sc('Query')}:</b> <code>{h(query or 'ALL')}</code>  •  <b>{sc('Found')}:</b> <code>{len(matches)}</code>",
        "Tap any app below to auto-switch account & open its panel:",
        ego_footer(config.updates_url, config.developer_url),
    ]
    rows = []
    for acc, name in matches[:16]:
        tok = cb_store.put({"acc_id": acc["id"], "app_name": name})
        rows.append([InlineKeyboardButton(f"🚀 {name}  •  [{acc['label']}]", callback_data=f"v5:swopen:{tok}")])
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_switch_and_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tok = update.callback_query.data.split(":")[2]
    data = cb_store.get(tok)
    if not data:
        await update.callback_query.answer("⚠️ Expired.", show_alert=True)
        return
    db = get_db(context)
    await db.set_active_account(int(data["acc_id"]))
    app_tok = cb_store.put(data["app_name"])
    from bot.handlers.apps import cb_app_view
    update.callback_query.data = f"app:view:{app_tok}"
    await cb_app_view(update, context)


# ── 4. All-Accounts Overview Dashboard ────────────────────────────────────────

@auth_required()
async def cb_all_accounts_overview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer("🌐 Checking all Heroku accounts...")
    db = get_db(context)
    accounts = await db.list_accounts()
    if not accounts:
        await safe_edit_or_reply(update, "⚠️ No Heroku accounts saved.")
        return

    session = context.application.bot_data.get("http_session")

    async def probe(acc: dict) -> tuple[dict, bool, str, int]:
        cl = HerokuClient(acc["api_key"], session=session)
        try:
            info, apps = await asyncio.gather(cl.get_account(), cl.list_apps())
            verified = "Verified" if info.get("verified") else "Unverified"
            return acc, True, f"{info.get('email') or acc['label']} ({verified})", len(apps)
        except HerokuAPIError as exc:
            return acc, False, exc.message[:60], 0

    probed = await asyncio.gather(*(probe(a) for a in accounts))

    lines = [ego_header("All Accounts Health", "🌐")]
    rows = []
    total_apps = 0
    for acc, ok, info_str, app_cnt in probed:
        total_apps += app_cnt
        star = "⭐ " if acc["is_active"] else ""
        dot = "🟢" if ok else "🔴"
        lines.append(f"• {dot} {star}<b>{h(acc['label'])}</b> — <code>{app_cnt}</code> apps\n  <i>{h(info_str)}</i>")
        if not acc["is_active"]:
            rows.append([InlineKeyboardButton(f"👤 {sc('Switch to')} {acc['label']}", callback_data=f"acc:switch:{acc['id']}")])

    lines.insert(1, f"• <b>{sc('Total')}:</b> <code>{len(accounts)}</code> Accounts • <code>{total_apps}</code> Apps")
    lines.append(ego_footer(config.updates_url, config.developer_url))

    rows.append([
        InlineKeyboardButton(f"🔍 {sc('Find Any App')}", callback_data="v5:find"),
        InlineKeyboardButton(f"🔄 {sc('Refresh')}", callback_data="v5:allacc"),
    ])
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


# ── 5. Custom Domains Manager ─────────────────────────────────────────────────

@auth_required()
async def cb_domains_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    if not client:
        return
    try:
        domains = await client.list_domains(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    lines = [
        ego_header("Custom Domains", "🌍"),
        f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code>",
    ]
    rows = []
    if domains:
        for d in domains[:10]:
            host = d.get("hostname", "")
            cname = d.get("cname") or "default"
            lines.append(f"• 🌐 <code>{h(host)}</code>\n  CNAME: <code>{h(cname)}</code>")
            if d.get("kind") == "custom":
                dtok = cb_store.put({"app_name": app_name, "app_tok": app_tok, "dom_id": d["id"], "host": host})
                rows.append([InlineKeyboardButton(f"🗑 Remove {host[:26]}", callback_data=f"v5:domdel:{dtok}", api_kwargs={"style": "danger"})])
    else:
        lines.append("⚪ <i>No custom domains configured.</i>")
    lines.append(ego_footer(config.updates_url, config.developer_url))

    rows.append([InlineKeyboardButton(f"➕ {sc('Add Domain')}", callback_data=f"v5:domadd:{app_tok}", api_kwargs={"style": "success"})])
    rows.append([InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")])
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_domain_add_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Expired.", show_alert=True)
        return
    await update.callback_query.answer()
    context.user_data["awaiting"] = f"add_domain:{app_name}:{app_tok}"
    await safe_edit_or_reply(
        update,
        f"{ego_header('Add Custom Domain', '🌍')}\n"
        f"Send the domain hostname for <code>{h(app_name)}</code> (e.g. <code>bot.yourdomain.com</code>):\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"v5:domains:{app_tok}")]]),
    )


@auth_required()
async def cb_domain_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    dtok = update.callback_query.data.split(":")[2]
    info = cb_store.get(dtok)
    if not info:
        await update.callback_query.answer("⚠️ Expired.", show_alert=True)
        return
    client, _ = await get_heroku_client(context)
    if not client:
        return
    try:
        await client.delete_domain(info["app_name"], info["dom_id"])
        await update.callback_query.answer(f"🗑 Removed {info['host']}", show_alert=True)
        update.callback_query.data = f"v5:domains:{info['app_tok']}"
        await cb_domains_menu(update, context)
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)


async def handle_add_domain_text(update: Update, context: ContextTypes.DEFAULT_TYPE, app_name: str, app_tok: str, text: str) -> None:
    host = text.strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if not DOMAIN_RE.match(host):
        await update.effective_message.reply_text("❌ Invalid hostname. Example: <code>bot.example.com</code>", parse_mode=ParseMode.HTML)
        return
    client, _ = await get_heroku_client(context)
    if not client:
        return
    try:
        res = await client.add_domain(app_name, host)
        cname = res.get("cname") or "(check Heroku dashboard)"
        await update.effective_message.reply_text(
            f"{ego_header('Domain Added', '✅')}\n"
            f"• <b>{sc('Domain')}:</b> <code>{h(host)}</code>\n"
            f"• <b>{sc('DNS Target')}:</b> <code>{h(cname)}</code>\n"
            f"Point your DNS CNAME record to the target above.\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🌍 {sc('Domains')}", callback_data=f"v5:domains:{app_tok}")]]),
            disable_web_page_preview=True,
        )
    except HerokuAPIError as exc:
        await update.effective_message.reply_text(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)


# ── 6. 1-Tap JSON Backup Restore ──────────────────────────────────────────────

@auth_required()
async def handle_json_backup_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not msg or not msg.document:
        return
    if msg.document.file_size and msg.document.file_size > 1_500_000:
        return

    try:
        tg_file = await msg.document.get_file()
        raw = bytes(await tg_file.download_as_bytearray()).decode("utf-8", errors="replace")
        data = json.loads(raw)
    except Exception:
        return

    if not isinstance(data, dict) or "config_vars" not in data or "app_name" not in data:
        return

    rtok = cb_store.put(data)
    env_cnt = len(data.get("config_vars") or {})
    bp_cnt = len(data.get("buildpacks") or [])
    src_repo = data.get("repo_source") or {}
    repo_line = f"<code>{h(src_repo.get('repo_url', ''))}</code> ({h(src_repo.get('branch', ''))})" if src_repo.get("repo_url") else "⚪ None"

    text = (
        f"{ego_header('Backup File Detected', '♻️')}\n"
        f"• <b>{sc('Source App')}:</b> <code>{h(data.get('app_name'))}</code>\n"
        f"• <b>{sc('Config Vars')}:</b> <code>{env_cnt}</code>  •  <b>{sc('Buildpacks')}:</b> <code>{bp_cnt}</code>\n"
        f"• <b>{sc('Region')}:</b> <code>{h(data.get('region', 'us'))}</code>  •  <b>{sc('Stack')}:</b> <code>{h(data.get('stack', 'heroku-24'))}</code>\n"
        f"• <b>{sc('GitHub Repo')}:</b> {repo_line}\n"
        f""
        f"Tap below to restore this entire bot onto your <b>active Heroku account</b> in 1 click!\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = [
        [InlineKeyboardButton(f"♻️ {sc('Restore Now')}", callback_data=f"v5:restore:{rtok}")],
        [InlineKeyboardButton(f"✖️ {sc('Cancel')}", callback_data="ui:close")],
    ]
    await msg.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
        disable_web_page_preview=True,
    )


@auth_required()
async def cb_restore_exec(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rtok = update.callback_query.data.split(":")[2]
    data = cb_store.get(rtok)
    if not data:
        await update.callback_query.answer("⚠️ Restore session expired. Re-send the JSON file.", show_alert=True)
        return
    await update.callback_query.answer("♻️ Restoring app...")

    client, acc = await get_heroku_client(context)
    if not client or not acc:
        await safe_edit_or_reply(update, "⚠️ No active Heroku account.")
        return

    db = get_db(context)
    new_name = generate_app_name(str(data.get("app_name", "bot"))[:14])
    region = str(data.get("region") or "us")
    stack = str(data.get("stack") or "heroku-24")
    bp_urls = [str(u) for u in (data.get("buildpacks") or []) if u]
    env_vars = {str(k): str(v) for k, v in (data.get("config_vars") or {}).items() if v is not None}
    src_repo = data.get("repo_source") or {}

    status = await update.effective_chat.send_message(
        f"{ego_header('Restoring Backup', '♻️')}\n<code>{progress_bar(20)}</code>\n<i>Creating {h(new_name)} on {h(acc['label'])}...</i>",
        parse_mode=ParseMode.HTML,
    )

    try:
        await client.create_app(name=new_name, region=region, stack=stack)
        if bp_urls:
            await animate_status(status, "Restoring Backup", [(45, f"Applying {len(bp_urls)} buildpack(s)...")], delay=0.2)
            await client.set_buildpacks(new_name, bp_urls)
        if env_vars:
            await animate_status(status, "Restoring Backup", [(70, f"Restoring {len(env_vars)} config vars...")], delay=0.2)
            await client.patch_config_vars(new_name, env_vars)

        build_note = "⚪ No GitHub repo in backup — tap Re-Deploy to push code."
        if src_repo.get("repo_url") and src_repo.get("branch"):
            await animate_status(status, "Restoring Backup", [(90, "Triggering GitHub build...")], delay=0.2)
            owner, repo = parse_repo_url(src_repo["repo_url"])
            gh_token = await get_github_token(context)
            gh = GitHubClient(token=gh_token, session=context.application.bot_data.get("http_session"))
            tarball = await gh.get_tarball_url(owner, repo, src_repo["branch"])
            await client.create_build(new_name, tarball, version=f"restore-{src_repo['branch']}")
            await db.save_app_source(new_name, src_repo["repo_url"], src_repo["branch"])
            build_note = f"🟢 GitHub build triggered ({h(owner)}/{h(repo)}@{h(src_repo['branch'])})"

        await log_event(
            context,
            "Backup Restored",
            [f"• <b>New App:</b> <code>{h(new_name)}</code> ({h(acc['label'])})", f"• <b>Vars:</b> <code>{len(env_vars)}</code>"],
            icon="♻️",
        )
        app_tok = cb_store.put(new_name)
        await status.edit_text(
            f"{ego_header('Restore Complete', '✅')}\n"
            f"<code>{progress_bar(100)}</code>\n"
            f"• <b>{sc('New App')}:</b> <code>{h(new_name)}</code>\n"
            f"• <b>{sc('Restored')}:</b> <code>{len(env_vars)}</code> vars • <code>{len(bp_urls)}</code> buildpacks\n"
            f"• <b>{sc('Build')}:</b> {build_note}\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"📦 {sc('Open App Panel')}", callback_data=f"app:view:{app_tok}", api_kwargs={"style": "primary"})]]),
            disable_web_page_preview=True,
        )
    except (HerokuAPIError, GitHubAPIError) as exc:
        await status.edit_text(f"❌ <b>{sc('Restore Failed')}:</b> {h(exc.message)}", parse_mode=ParseMode.HTML)


def register(application) -> None:
    application.add_handler(CommandHandler("find", cmd_find))
    application.add_handler(CallbackQueryHandler(cb_health_check, pattern=r"^v5:health:"))
    application.add_handler(CallbackQueryHandler(cb_autodeploy_toggle, pattern=r"^ad:toggle:"))
    application.add_handler(CallbackQueryHandler(cb_find_prompt, pattern=r"^v5:find$"))
    application.add_handler(CallbackQueryHandler(cb_find_all, pattern=r"^v5:findall$"))
    application.add_handler(CallbackQueryHandler(cb_switch_and_open, pattern=r"^v5:swopen:"))
    application.add_handler(CallbackQueryHandler(cb_all_accounts_overview, pattern=r"^v5:allacc$"))
    application.add_handler(CallbackQueryHandler(cb_domains_menu, pattern=r"^v5:domains:"))
    application.add_handler(CallbackQueryHandler(cb_domain_add_prompt, pattern=r"^v5:domadd:"))
    application.add_handler(CallbackQueryHandler(cb_domain_delete, pattern=r"^v5:domdel:"))
    application.add_handler(CallbackQueryHandler(cb_restore_exec, pattern=r"^v5:restore:"))
    application.add_handler(
        MessageHandler(filters.Document.FileExtension("json") & filters.ChatType.PRIVATE, handle_json_backup_upload)
    )
