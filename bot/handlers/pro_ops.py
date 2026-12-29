from __future__ import annotations

import asyncio
import io
import json
import re
import time
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from bot.ai_engine import AIError
from bot.config import config
from bot.github_api import GitHubAPIError, GitHubClient, parse_repo_url
from bot.handlers import (
    auth_required,
    get_ai_engine,
    get_db,
    get_github_token,
    get_heroku_client,
    safe_edit_or_reply,
)
from bot.heroku_api import HerokuAPIError, HerokuClient
from bot.logger import log_event
from bot.ui import animate_status, cb_store, ego_footer, ego_header, generate_app_name, h, progress_bar, sc

ERROR_LOG_RE = re.compile(
    r"(error|exception|traceback|h10|h12|h14|r14|r15|crashed|failed|fatal|critical|exit status [1-9])",
    re.IGNORECASE,
)

POPULAR_ADDONS: list[tuple[str, str]] = [
    ("🐘 Postgres Essential", "heroku-postgresql:essential-0"),
    ("⚡ Redis Mini", "heroku-redis:mini"),
    ("📜 Papertrail Logs", "papertrail:choklad"),
    ("⏰ Heroku Scheduler", "scheduler:standard"),
]


# ── 1. Watchdog & Scheduled Auto-Restart UI ───────────────────────────────────

@auth_required()
async def cb_watchdog_fleet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    db = get_db(context)
    rules = await db.list_watchdogs()
    accounts = {a["id"]: a["label"] for a in await db.list_accounts()}

    lines = [
        ego_header("24x7 Auto-Heal Watchdog", "🛡"),
        f"<i>{sc('Background Crash Guard & Auto-Restart Timers')}</i>",
        f"• <b>{sc('Poll Interval')}:</b> <code>{config.watchdog_interval_sec}s</code>",
    ]
    if not rules:
        lines.append("")
        lines.append("⚪ <i>No apps guarded yet. Open any app from My Apps and tap Watchdog!</i>")
    else:
        lines.append("")
        for r in rules[:20]:
            acc_lbl = accounts.get(int(r["account_id"]), "Account")
            heal = "🟢 Heal" if r["auto_heal"] else "⚪ Heal"
            timer = f"⏰ {r['interval_hours']}h" if r["interval_hours"] else "⚪ Timer"
            lines.append(f"• <code>{h(r['app_name'])}</code> ({h(acc_lbl)}) — {heal} • {timer}")

    lines.append(ego_footer(config.updates_url, config.developer_url))
    rows = [
        [
            InlineKeyboardButton(f"📦 {sc('My Apps')}", callback_data="apps:list:0", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"📊 {sc('Fleet Status')}", callback_data="apps:fleet", api_kwargs={"style": "primary"}),
        ],
        [InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")],
    ]
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_watchdog_app(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    parts = update.callback_query.data.split(":")
    app_tok = parts[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return

    db = get_db(context)
    acc = await db.get_active_account()
    if not acc:
        await update.callback_query.answer("⚠️ No active account.", show_alert=True)
        return

    rule = await db.get_watchdog(app_name) or {"auto_heal": 0, "interval_hours": 0}
    auto_heal = int(rule.get("auto_heal") or 0)
    interval_h = int(rule.get("interval_hours") or 0)

    # Optional toggle action: wd:app:<tok>:heal or wd:app:<tok>:t:<hours>
    if len(parts) >= 4:
        action = parts[3]
        if action == "heal":
            auto_heal = 0 if auto_heal else 1
            await db.set_watchdog(app_name, int(acc["id"]), auto_heal, interval_h, last_restart_ts=time.time())
            await update.callback_query.answer(f"🛡 Auto-Heal {'ON' if auto_heal else 'OFF'}")
        elif action == "t" and len(parts) >= 5 and parts[4].isdigit():
            interval_h = int(parts[4])
            await db.set_watchdog(app_name, int(acc["id"]), auto_heal, interval_h, last_restart_ts=time.time())
            await update.callback_query.answer(f"⏰ Auto-Restart: {interval_h}h" if interval_h else "⏰ Timer OFF")
    else:
        await update.callback_query.answer()

    ad_rule = await db.get_autodeploy(app_name)
    ad_on = bool(ad_rule and ad_rule.get("enabled"))
    heal_status = "🟢 ON (Auto-Restart + AI Crash Alert)" if auto_heal else "🔴 OFF"
    timer_status = f"🟢 Every {interval_h} Hours" if interval_h else "⚪ OFF"
    ad_status = f"🟢 ON ({ad_rule['branch']})" if ad_on else "⚪ OFF"

    text = (
        f"{ego_header('Watchdog & Automation', '🛡')}\n"
        f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code>\n"
        f"• <b>{sc('Crash Guard')}:</b> {heal_status}\n"
        f"• <b>{sc('Auto-Restart')}:</b> {timer_status}\n"
        f"• <b>{sc('GitHub Auto-Deploy')}:</b> {ad_status}\n"
        f""
        f"<i>If a dyno crashes, Watchdog restarts it & sends an AI diagnosis to your Logger Group.</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    rows = [
        [
            InlineKeyboardButton(
                f"🛡 {sc('Auto-Heal')}: {'ON ✅' if auto_heal else 'OFF ❌'}",
                callback_data=f"wd:app:{app_tok}:heal",
            ),
            InlineKeyboardButton(
                f"🔄 {sc('Auto-Deploy')}: {'ON ✅' if ad_on else 'OFF ❌'}",
                callback_data=f"ad:toggle:{app_tok}",
            ),
        ],
        [
            InlineKeyboardButton(f"{'✅ ' if interval_h == 0 else ''}Off", callback_data=f"wd:app:{app_tok}:t:0"),
            InlineKeyboardButton(f"{'✅ ' if interval_h == 6 else ''}6h", callback_data=f"wd:app:{app_tok}:t:6"),
            InlineKeyboardButton(f"{'✅ ' if interval_h == 12 else ''}12h", callback_data=f"wd:app:{app_tok}:t:12"),
            InlineKeyboardButton(f"{'✅ ' if interval_h == 24 else ''}24h", callback_data=f"wd:app:{app_tok}:t:24"),
        ],
        [
            InlineKeyboardButton(f"🛡 {sc('All Guarded')}", callback_data="wd:fleet"),
            InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}"),
        ],
    ]
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ── 2. Live Log Filter & .txt Download ────────────────────────────────────────

@auth_required()
async def cb_logs_pro(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    parts = update.callback_query.data.split(":")
    app_tok = parts[2]
    mode = parts[3] if len(parts) >= 4 else "all"
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("📄 Fetching live logs...")

    client, _ = await get_heroku_client(context)
    if not client:
        return

    try:
        raw = await client.get_logs(app_name, lines=200)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(
            update,
            f"❌ <b>{sc('Logs Error')}:</b> {h(exc.message)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")]]),
        )
        return

    lines = raw.splitlines()
    if mode == "err":
        filtered = [ln for ln in lines if ERROR_LOG_RE.search(ln)]
        body = "\n".join(filtered[-40:]) if filtered else "No error/traceback lines found in the last 200 log lines! 🟢"
        title = "Error Logs Filter"
        icon = "🚨"
    else:
        body = "\n".join(lines[-45:]) if lines else "(No logs yet)"
        title = "Live App Logs"
        icon = "📄"

    if len(body) > 3200:
        body = body[-3200:]

    text = (
        f"{ego_header(title, icon)}\n"
        f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code>  •  <b>{sc('Mode')}:</b> <code>{mode.upper()}</code>\n"
        f"<pre>{h(body)}</pre>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    toggle_btn = (
        InlineKeyboardButton(f"📄 {sc('All Logs')}", callback_data=f"logs:view:{app_tok}:all")
        if mode == "err"
        else InlineKeyboardButton(f"🚨 {sc('Errors Only')}", callback_data=f"logs:view:{app_tok}:err", api_kwargs={"style": "danger"})
    )
    rows = [
        [
            InlineKeyboardButton(f"🔄 {sc('Live Refresh')}", callback_data=f"logs:view:{app_tok}:{mode}", api_kwargs={"style": "primary"}),
            toggle_btn,
        ],
        [
            InlineKeyboardButton(f"📥 {sc('Download .txt')}", callback_data=f"logs:dl:{app_tok}"),
            InlineKeyboardButton(f"🧠 {sc('AI Diagnose')}", callback_data=f"ai:diagnose:{app_tok}", api_kwargs={"style": "primary"}),
        ],
        [InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")],
    ]
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_logs_download(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("📥 Exporting 500 lines...")

    client, _ = await get_heroku_client(context)
    if not client:
        return
    try:
        raw = await client.get_logs(app_name, lines=500)
        bio = io.BytesIO((raw or "(empty logs)\n").encode("utf-8"))
        bio.name = f"{app_name}-logs.txt"
        await update.effective_chat.send_document(
            document=bio,
            caption=f"📥 <b>{sc('Full Logs')}:</b> <code>{h(app_name)}</code> (last 500 lines)",
            parse_mode=ParseMode.HTML,
        )
    except HerokuAPIError as exc:
        await update.effective_chat.send_message(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)


# ── 3. JSON App Backup Export ─────────────────────────────────────────────────

@auth_required()
async def cb_app_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("💾 Creating JSON backup...")

    client, acc = await get_heroku_client(context)
    if not client or not acc:
        return
    db = get_db(context)
    try:
        app_info, env_vars, bps = await asyncio.gather(
            client.get_app(app_name),
            client.get_config_vars(app_name),
            client.get_buildpacks(app_name),
        )
        src_repo = await db.get_app_source(app_name)
        payload = {
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source_account": acc["label"],
            "app_name": app_name,
            "region": (app_info.get("region") or {}).get("name", "us"),
            "stack": (app_info.get("build_stack") or app_info.get("stack") or {}).get("name", "heroku-24"),
            "buildpacks": [b.get("buildpack", {}).get("url") for b in bps if b.get("buildpack", {}).get("url")],
            "repo_source": src_repo,
            "config_vars": env_vars,
        }
        bio = io.BytesIO(json.dumps(payload, indent=2).encode("utf-8"))
        bio.name = f"{app_name}-backup.json"
        await update.effective_chat.send_document(
            document=bio,
            caption=(
                f"{ego_header('App Backup Ready', '💾')}\n"
                f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code>\n"
                f"• <b>{sc('Config Vars')}:</b> <code>{len(env_vars)}</code> • <b>{sc('Buildpacks')}:</b> <code>{len(payload['buildpacks'])}</code>\n"
                f"⚠️ <i>Keep this file private (contains your secret env vars).</i>\n"
                f"{ego_footer(config.updates_url, config.developer_url)}"
            ),
            parse_mode=ParseMode.HTML,
        )
    except HerokuAPIError as exc:
        await update.effective_chat.send_message(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)


# ── 4. 1-Click Account-to-Account Bot Migration ───────────────────────────────

@auth_required()
async def cb_migrate_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    db = get_db(context)
    accounts = await db.list_accounts()
    active = await db.get_active_account()
    others = [a for a in accounts if not active or a["id"] != active["id"]]

    if not others:
        text = (
            f"{ego_header('Account Migration', '🚚')}\n"
            f"You need at least <b>2 Heroku accounts</b> saved to migrate <code>{h(app_name)}</code>.\n"
            f"Tap below to add your second Heroku API key first!\n"
            f"{ego_footer(config.updates_url, config.developer_url)}"
        )
        rows = [
            [InlineKeyboardButton(f"➕ {sc('Add Second Account')}", callback_data="acc:add")],
            [InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")],
        ]
        await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))
        return

    text = (
        f"{ego_header('1-Click Bot Migration', '🚚')}\n"
        f"• <b>{sc('Source App')}:</b> <code>{h(app_name)}</code>\n"
        f"• <b>{sc('What Copies')}:</b> Config Vars + Buildpacks + Region/Stack + GitHub Build\n"
        f""
        f"Select the <b>destination Heroku account</b>:\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = []
    for a in others:
        mtok = cb_store.put({"app_name": app_name, "target_acc_id": a["id"]})
        rows.append([InlineKeyboardButton(f"🚚 {a['label']} ({a['email'] or 'Heroku'})", callback_data=f"mig:go:{mtok}")])
    rows.append([InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_migrate_exec(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    mtok = update.callback_query.data.split(":")[2]
    data = cb_store.get(mtok)
    if not data:
        await update.callback_query.answer("⚠️ Migration session expired.", show_alert=True)
        return
    await update.callback_query.answer("🚚 Migrating app...")

    app_name = data["app_name"]
    target_acc_id = int(data["target_acc_id"])
    db = get_db(context)
    src_client, src_acc = await get_heroku_client(context)
    dst_acc = await db.get_account(target_acc_id)
    if not src_client or not src_acc or not dst_acc:
        await safe_edit_or_reply(update, "❌ Account not found.")
        return

    dst_client = HerokuClient(dst_acc["api_key"], session=context.application.bot_data.get("http_session"))
    status = await update.effective_chat.send_message(
        f"{ego_header('Migrating Bot', '🚚')}\n<code>{progress_bar(15)}</code>\n<i>Reading source config & buildpacks...</i>",
        parse_mode=ParseMode.HTML,
    )

    try:
        app_info, env_vars, bps = await asyncio.gather(
            src_client.get_app(app_name),
            src_client.get_config_vars(app_name),
            src_client.get_buildpacks(app_name),
        )
        region = (app_info.get("region") or {}).get("name", "us")
        stack = (app_info.get("build_stack") or app_info.get("stack") or {}).get("name", "heroku-24")
        bp_urls = [b.get("buildpack", {}).get("url") for b in bps if b.get("buildpack", {}).get("url")]
        src_repo = await db.get_app_source(app_name)

        new_name = generate_app_name(app_name[:14])
        await animate_status(status, "Migrating Bot", [(40, f"Creating {new_name} on {dst_acc['label']}...")], delay=0.25)
        await dst_client.create_app(name=new_name, region=region, stack=stack)

        if bp_urls:
            await animate_status(status, "Migrating Bot", [(60, f"Applying {len(bp_urls)} buildpack(s)...")], delay=0.2)
            await dst_client.set_buildpacks(new_name, bp_urls)

        if env_vars:
            await animate_status(status, "Migrating Bot", [(75, f"Cloning {len(env_vars)} config vars...")], delay=0.2)
            await dst_client.patch_config_vars(new_name, env_vars)

        build_note = "⚪ No linked GitHub repo recorded — use Re-Deploy on the new app to push code."
        if src_repo:
            await animate_status(status, "Migrating Bot", [(90, f"Triggering GitHub build ({src_repo['branch']})...")], delay=0.2)
            owner, repo = parse_repo_url(src_repo["repo_url"])
            gh_token = await get_github_token(context)
            gh = GitHubClient(token=gh_token, session=context.application.bot_data.get("http_session"))
            tarball = await gh.get_tarball_url(owner, repo, src_repo["branch"])
            await dst_client.create_build(new_name, tarball, version=f"migrate-{src_repo['branch']}")
            await db.save_app_source(new_name, src_repo["repo_url"], src_repo["branch"])
            build_note = f"🟢 GitHub build triggered from <code>{h(owner)}/{h(repo)}@{h(src_repo['branch'])}</code>!"

        await log_event(
            context,
            "App Migrated",
            [
                f"• <b>Source:</b> <code>{h(app_name)}</code> ({h(src_acc['label'])})",
                f"• <b>Target:</b> <code>{h(new_name)}</code> ({h(dst_acc['label'])})",
                f"• <b>Vars Copied:</b> <code>{len(env_vars)}</code>",
            ],
            icon="🚚",
        )

        done_text = (
            f"{ego_header('Migration Complete', '✅')}\n"
            f"<code>{progress_bar(100)}</code>\n"
            f"• <b>{sc('New App')}:</b> <code>{h(new_name)}</code>\n"
            f"• <b>{sc('Account')}:</b> <b>{h(dst_acc['label'])}</b>\n"
            f"• <b>{sc('Copied')}:</b> <code>{len(env_vars)}</code> vars • <code>{len(bp_urls)}</code> buildpacks\n"
            f"• <b>{sc('Build')}:</b> {build_note}\n"
            f"{ego_footer(config.updates_url, config.developer_url)}"
        )
        await status.edit_text(
            done_text,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(f"👤 {sc('Switch to')} {dst_acc['label']}", callback_data=f"acc:switch:{dst_acc['id']}")],
                    [InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")],
                ]
            ),
            disable_web_page_preview=True,
        )
    except (HerokuAPIError, GitHubAPIError) as exc:
        await status.edit_text(f"❌ <b>{sc('Migration Failed')}:</b> {h(exc.message)}", parse_mode=ParseMode.HTML)


# ── 5. Heroku Add-ons Manager ─────────────────────────────────────────────────

@auth_required()
async def cb_addons_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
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
        addons = await client.list_addons(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    lines = [
        ego_header("Heroku Add-ons", "🧩"),
        f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code>",
    ]
    rows = []
    if addons:
        for ad in addons[:8]:
            plan_name = (ad.get("plan") or {}).get("name", "addon")
            ad_name = ad.get("name", ad.get("id", ""))
            lines.append(f"• 🟢 <code>{h(plan_name)}</code> ({h(ad_name)})")
            dtok = cb_store.put({"app_name": app_name, "app_tok": app_tok, "addon_id": ad["id"], "plan": plan_name})
            rows.append([InlineKeyboardButton(f"🗑 Remove {plan_name[:28]}", callback_data=f"addon:del:{dtok}", api_kwargs={"style": "danger"})])
    else:
        lines.append("⚪ <i>No add-ons attached yet. Quick-attach below:</i>")

    lines.append(ego_footer(config.updates_url, config.developer_url))

    for i in range(0, len(POPULAR_ADDONS), 2):
        row = []
        for label, plan in POPULAR_ADDONS[i : i + 2]:
            atok = cb_store.put({"app_name": app_name, "app_tok": app_tok, "plan": plan})
            row.append(InlineKeyboardButton(f"➕ {label}", callback_data=f"addon:add:{atok}"))
        rows.append(row)

    rows.append([InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")])
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_addon_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    atok = update.callback_query.data.split(":")[2]
    info = cb_store.get(atok)
    if not info:
        await update.callback_query.answer("⚠️ Expired.", show_alert=True)
        return
    client, _ = await get_heroku_client(context)
    if not client:
        return
    try:
        await client.create_addon(info["app_name"], info["plan"])
        await update.callback_query.answer(f"✅ Added {info['plan']}", show_alert=True)
        update.callback_query.data = f"addon:menu:{info['app_tok']}"
        await cb_addons_menu(update, context)
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)


@auth_required()
async def cb_addon_del(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    dtok = update.callback_query.data.split(":")[2]
    info = cb_store.get(dtok)
    if not info:
        await update.callback_query.answer("⚠️ Expired.", show_alert=True)
        return
    client, _ = await get_heroku_client(context)
    if not client:
        return
    try:
        await client.delete_addon(info["app_name"], info["addon_id"])
        await update.callback_query.answer(f"🗑 Removed {info['plan']}", show_alert=True)
        update.callback_query.data = f"addon:menu:{info['app_tok']}"
        await cb_addons_menu(update, context)
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)


# ── 6. One-Tap Fleet Update All Repos ─────────────────────────────────────────

@auth_required()
async def cb_fleet_update_all(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer("🚀 Scanning linked repos...")

    client, acc = await get_heroku_client(context)
    if not client or not acc:
        await safe_edit_or_reply(update, "⚠️ No active Heroku account.")
        return

    db = get_db(context)
    apps = await client.list_apps()
    app_names = {a["name"] for a in apps}
    sources = [s for s in await db.list_app_sources() if s["app_name"] in app_names]

    if not sources:
        await safe_edit_or_reply(
            update,
            f"{ego_header('Fleet Update All', '🚀')}\n"
            f"⚪ No apps on <b>{h(acc['label'])}</b> have a linked GitHub repo yet.\n"
            f"Deploy or Re-Deploy an app once and it will auto-link for 1-tap Fleet Updates!\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Fleet Status')}", callback_data="apps:fleet", api_kwargs={"style": "primary"})]]),
        )
        return

    status = await update.effective_chat.send_message(
        f"{ego_header('Fleet Update All', '🚀')}\n<code>{progress_bar(10)}</code>\n<i>Triggering latest GitHub builds for {len(sources)} app(s)...</i>",
        parse_mode=ParseMode.HTML,
    )

    gh_token = await get_github_token(context)
    gh = GitHubClient(token=gh_token, session=context.application.bot_data.get("http_session"))
    ok_list: list[str] = []
    fail_list: list[str] = []

    for idx, src in enumerate(sources, 1):
        name = src["app_name"]
        try:
            owner, repo = parse_repo_url(src["repo_url"])
            tarball = await gh.get_tarball_url(owner, repo, src["branch"])
            await client.create_build(name, tarball, version=f"fleet-{src['branch']}")
            ok_list.append(name)
        except Exception as exc:
            fail_list.append(f"{name} ({str(exc)[:40]})")

        pct = min(95, int((idx / len(sources)) * 90) + 10)
        try:
            await status.edit_text(
                f"{ego_header('Fleet Update All', '🚀')}\n<code>{progress_bar(pct)}</code>\n<i>Updated {idx}/{len(sources)}: {h(name)}</i>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

    await log_event(
        context,
        "Fleet Update All",
        [f"• <b>Triggered ({len(ok_list)}):</b> " + (", ".join(f"<code>{h(n)}</code>" for n in ok_list[:10]) or "None")],
        icon="🚀",
    )

    lines = [
        ego_header("Fleet Update Triggered", "✅"),
        f"<code>{progress_bar(100)}</code>",
        f"• <b>{sc('Triggered')}:</b> <code>{len(ok_list)}/{len(sources)}</code>",
    ]
    if ok_list:
        lines.append("• 🟢 " + ", ".join(f"<code>{h(n)}</code>" for n in ok_list[:12]))
    if fail_list:
        lines.append("• 🔴 " + ", ".join(h(x) for x in fail_list[:5]))
    lines.append(ego_footer(config.updates_url, config.developer_url))

    await status.edit_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"📊 {sc('Fleet Status')}", callback_data="apps:fleet", api_kwargs={"style": "primary"})]]),
        disable_web_page_preview=True,
    )


# ── 7. Voice Command AI Mode ──────────────────────────────────────────────────

@auth_required()
async def handle_voice_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not msg or not msg.voice:
        return

    ai = await get_ai_engine(context)
    if not ai.is_configured:
        await msg.reply_text(
            f"{ego_header('Voice AI Setup Needed', '🎙')}\n"
            f"Set a free <b>Groq</b> or <b>Gemini</b> key in AI Studio to use Voice Commands!\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🤖 {sc('AI Studio')}", callback_data="ai:menu", api_kwargs={"style": "primary"})]]),
            disable_web_page_preview=True,
        )
        return

    status = await msg.reply_text(
        f"{ego_header('Voice AI Listening', '🎙')}\n<code>{progress_bar(25)}</code>\n<i>Downloading voice note...</i>",
        parse_mode=ParseMode.HTML,
    )

    try:
        tg_file = await msg.voice.get_file()
        audio_bytes = bytes(await tg_file.download_as_bytearray())
        await animate_status(status, "Voice AI Listening", [(65, "Transcribing voice command...")], delay=0.2)
        transcript, provider = await ai.transcribe_voice(
            audio_bytes,
            mime_type=msg.voice.mime_type or "audio/ogg",
            whisper_model=config.groq_whisper_model,
        )
    except (AIError, Exception) as exc:
        await status.edit_text(
            f"❌ <b>{sc('Voice AI Error')}:</b> {h(str(exc))}",
            parse_mode=ParseMode.HTML,
        )
        return

    await status.edit_text(
        f"{ego_header('Voice Recognized', '🎙')}\n"
        f"<code>{progress_bar(100)}</code>\n"
        f"• <b>{sc('Heard')}:</b> <i>\"{h(transcript)}\"</i>\n"
        f"• <b>{sc('Engine')}:</b> <code>{h(provider)}</code>\n"
        f"",
        parse_mode=ParseMode.HTML,
    )

    # Route recognized voice command straight into AI DevOps Commander
    from bot.handlers.ai_assistant import process_ai_ask
    await process_ai_ask(update, context, transcript)


def register(application) -> None:
    application.add_handler(CommandHandler("watchdog", cb_watchdog_fleet))
    application.add_handler(CallbackQueryHandler(cb_watchdog_fleet, pattern=r"^wd:fleet$"))
    application.add_handler(CallbackQueryHandler(cb_watchdog_app, pattern=r"^wd:app:"))
    application.add_handler(CallbackQueryHandler(cb_logs_pro, pattern=r"^logs:view:"))
    application.add_handler(CallbackQueryHandler(cb_logs_download, pattern=r"^logs:dl:"))
    application.add_handler(CallbackQueryHandler(cb_app_backup, pattern=r"^pro:backup:"))
    application.add_handler(CallbackQueryHandler(cb_migrate_menu, pattern=r"^mig:menu:"))
    application.add_handler(CallbackQueryHandler(cb_migrate_exec, pattern=r"^mig:go:"))
    application.add_handler(CallbackQueryHandler(cb_addons_menu, pattern=r"^addon:menu:"))
    application.add_handler(CallbackQueryHandler(cb_addon_add, pattern=r"^addon:add:"))
    application.add_handler(CallbackQueryHandler(cb_addon_del, pattern=r"^addon:del:"))
    application.add_handler(CallbackQueryHandler(cb_fleet_update_all, pattern=r"^apps:update_all$"))
    application.add_handler(MessageHandler(filters.VOICE & filters.ChatType.PRIVATE, handle_voice_command))
