from __future__ import annotations

import asyncio
import io
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from bot.handlers import auth_required, get_heroku_client, safe_edit_or_reply
from bot.heroku_api import HerokuAPIError
from bot.logger import log_event
from bot.config import config
from bot.ui import cb_store, ego_footer, ego_header, h, paginate, sc, validate_heroku_app_name

DYNO_SIZES = ["eco", "basic", "standard-1x", "standard-2x", "performance-m"]


# ── Live Fleet Status (Concurrent Overview + Restart All) ─────────────────────

@auth_required()
async def cb_fleet_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer("Scanning all apps...")

    client, acc = await get_heroku_client(context)
    if not client or not acc:
        await safe_edit_or_reply(
            update,
            "⚠️ <b>No Heroku account connected.</b>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"➕ {sc('Add Account')}", callback_data="acc:add", api_kwargs={"style": "success"})]]),
        )
        return

    try:
        apps = await client.list_apps()
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    if not apps:
        await safe_edit_or_reply(
            update,
            f"📊 <b>{sc('Live Fleet Status')}</b>\n\nNo apps found on <b>{h(acc['label'])}</b>.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")]]),
        )
        return

    # Fetch formations concurrently (up to 25 apps)
    subset = apps[:25]
    formations = await asyncio.gather(
        *(client.list_formation(a["name"]) for a in subset),
        return_exceptions=True,
    )

    running_count = 0
    total_dynos = 0
    lines = [ego_header("Live Fleet Status", "📊"), f"• <b>{sc('Account')}:</b> <i>{h(acc['label'])}</i>"]
    for a, form in zip(subset, formations):
        name = a["name"]
        if isinstance(form, Exception) or not form:
            lines.append(f"⚪ <code>{h(name)}</code> — <i>no dynos</i>")
            continue
        active_procs = [f"{f.get('type')}:{f.get('quantity')}x({f.get('size')})" for f in form if int(f.get("quantity", 0)) > 0]
        if active_procs:
            running_count += 1
            total_dynos += sum(int(f.get("quantity", 0)) for f in form)
            lines.append(f"🟢 <code>{h(name)}</code> — {', '.join(active_procs)}")
        else:
            lines.append(f"🔴 <code>{h(name)}</code> — stopped")

    lines.insert(1, f"<b>Running:</b> <code>{running_count}/{len(subset)}</code>  •  <b>Active Dynos:</b> <code>{total_dynos}</code>\n")
    rows = [
        [
            InlineKeyboardButton(f"🔄 {sc('Refresh')}", callback_data="apps:fleet"),
            InlineKeyboardButton(f"🔁 {sc('Restart Running')}", callback_data="apps:restart_all", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"🚀 {sc('Update All Repos')}", callback_data="apps:update_all", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"🛡 {sc('Watchdog')}", callback_data="wd:fleet", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"📦 {sc('My Apps')}", callback_data="apps:list:0", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home"),
        ],
    ]
    lines.append(ego_footer(config.updates_url, config.developer_url))
    await safe_edit_or_reply(update, "\n".join(lines)[:3950], reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_restart_all_running(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    client, _ = await get_heroku_client(context)
    if not client:
        await update.callback_query.answer("⚠️ No active account.", show_alert=True)
        return
    await update.callback_query.answer("🔁 Restarting all running apps...")

    try:
        apps = (await client.list_apps())[:25]
        formations = await asyncio.gather(*(client.list_formation(a["name"]) for a in apps), return_exceptions=True)
        running = [
            a["name"]
            for a, f in zip(apps, formations)
            if not isinstance(f, Exception) and any(int(p.get("quantity", 0)) > 0 for p in (f or []))
        ]
        if not running:
            await update.effective_chat.send_message("ℹ️ No running apps to restart.")
            return
        await asyncio.gather(*(client.restart_dynos(name) for name in running), return_exceptions=True)
        await log_event(
            context,
            "Fleet Restarted",
            [f"• <b>Restarted ({len(running)}):</b> " + ", ".join(f"<code>{h(n)}</code>" for n in running[:10])],
            icon="🔁",
        )
        await update.effective_chat.send_message(
            f"🔁 Restarted <b>{len(running)}</b> running app(s)!",
            parse_mode=ParseMode.HTML,
        )
    except HerokuAPIError as exc:
        await update.effective_chat.send_message(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)


# ── Apps List (Paginated) ─────────────────────────────────────────────────────

@auth_required()
async def show_apps_list(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
    if update.callback_query:
        parts = update.callback_query.data.split(":")
        if len(parts) >= 3 and parts[2].isdigit():
            page = int(parts[2])
        await update.callback_query.answer()

    client, acc = await get_heroku_client(context)
    if not client or not acc:
        await safe_edit_or_reply(
            update,
            "⚠️ <b>No Heroku account connected.</b>\nTap below to add your Heroku API key.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(f"➕ {sc('Add Account')}", callback_data="acc:add")]]
            ),
        )
        return

    try:
        apps = await client.list_apps()
    except HerokuAPIError as exc:
        await safe_edit_or_reply(
            update,
            f"❌ <b>Heroku Error:</b> {h(exc.message)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")]]),
        )
        return

    if not apps:
        await safe_edit_or_reply(
            update,
            f"📦 <b>{sc('My Heroku Apps')}</b> — <i>{h(acc['label'])}</i>\n\n"
            f"No apps deployed on this account yet. Tap <b>Host New Bot</b> to deploy your first bot!",
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(f"🚀 {sc('Host New Bot')}", callback_data="deploy:start")],
                    [InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")],
                ]
            ),
        )
        return

    page_apps, safe_page, total_pages = paginate(apps, page, per_page=8)
    text = (
        f"📦 <b>{sc('My Heroku Apps')}</b>\n"
        f"<b>Account:</b> {h(acc['label'])}  •  <b>Total:</b> <code>{len(apps)}</code>  •  "
        f"<b>Page:</b> <code>{safe_page + 1}/{total_pages}</code>\n\n"
        f"Select an app to manage:"
    )

    rows = []
    for i in range(0, len(page_apps), 2):
        row = []
        for a in page_apps[i : i + 2]:
            tok = cb_store.put(a["name"])
            icon = "🛠" if a.get("maintenance") else "🚀"
            row.append(InlineKeyboardButton(f"{icon} {a['name'][:24]}", callback_data=f"app:view:{tok}"))
        rows.append(row)

    nav = []
    if safe_page > 0:
        nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"apps:list:{safe_page - 1}"))
    if safe_page + 1 < total_pages:
        nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"apps:list:{safe_page + 1}"))
    if nav:
        rows.append(nav)

    rows.append(
        [
            InlineKeyboardButton(f"🔍 {sc('Find App')}", callback_data="v5:find", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"📊 {sc('Fleet Status')}", callback_data="apps:fleet", api_kwargs={"style": "primary"}),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(f"🔄 {sc('Refresh')}", callback_data=f"apps:list:{safe_page}"),
            InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home"),
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ── Single App Control Panel ──────────────────────────────────────────────────

@auth_required()
async def cb_app_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired. Refresh /apps.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    if not client:
        await safe_edit_or_reply(update, "⚠️ No active Heroku account.")
        return

    try:
        app_info = await client.get_app(app_name)
        formation = await client.list_formation(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(
            update,
            f"❌ <b>Failed to load app:</b> {h(exc.message)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('My Apps')}", callback_data="apps:list:0", api_kwargs={"style": "primary"})]]),
        )
        return

    region = (app_info.get("region") or {}).get("name", "us").upper()
    stack = (app_info.get("build_stack") or app_info.get("stack") or {}).get("name", "unknown")
    maint = "🟡 ON" if app_info.get("maintenance") else "🟢 OFF"
    updated = (app_info.get("updated_at") or "")[:16].replace("T", " ")

    if formation:
        dyno_lines = []
        for f in formation:
            qty = f.get("quantity", 0)
            dot = "🟢" if qty > 0 else "🔴"
            dyno_lines.append(f"  {dot} <code>{h(f.get('type'))}</code>: <b>{qty}x</b> ({h(f.get('size'))})")
        dyno_summary = "\n".join(dyno_lines)
    else:
        dyno_summary = "  ⚪ <i>No formation processes yet (deploy a build first)</i>"

    text = (
        f"{ego_header(app_name, '🚀')}\n"
        f"• <b>{sc('Region')}:</b> <code>{h(region)}</code>  •  <b>{sc('Stack')}:</b> <code>{h(stack)}</code>\n"
        f"• <b>{sc('Maintenance')}:</b> {maint}  •  <b>{sc('Updated')}:</b> <code>{h(updated)}</code>\n"
        f"• <b>{sc('Dynos')}:</b>\n{dyno_summary}\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"⚡ {sc('Dynos & Scale')}", callback_data=f"dyno:menu:{app_tok}", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"🔐 {sc('Config Vars')}", callback_data=f"cv:list:{app_tok}:0", api_kwargs={"style": "primary"}),
            ],
            [
                InlineKeyboardButton(f"📄 {sc('Live Logs')}", callback_data=f"logs:view:{app_tok}:all", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"🧠 {sc('AI Diagnose')}", callback_data=f"ai:diagnose:{app_tok}", api_kwargs={"style": "primary"}),
            ],
            [
                InlineKeyboardButton(f"🔄 {sc('Re-Deploy')}", callback_data=f"redeploy:menu:{app_tok}", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"⏪ {sc('Releases')}", callback_data=f"app:releases:{app_tok}"),
            ],
            [
                InlineKeyboardButton(f"🛡 {sc('Watchdog')}", callback_data=f"wd:app:{app_tok}", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"🚚 {sc('Migrate App')}", callback_data=f"mig:menu:{app_tok}", api_kwargs={"style": "primary"}),
            ],
            [
                InlineKeyboardButton(f"🩺 {sc('Health Check')}", callback_data=f"v5:health:{app_tok}", api_kwargs={"style": "success"}),
                InlineKeyboardButton(f"🌍 {sc('Domains')}", callback_data=f"v5:domains:{app_tok}"),
            ],
            [
                InlineKeyboardButton(f"🧩 {sc('Add-ons')}", callback_data=f"addon:menu:{app_tok}"),
                InlineKeyboardButton(f"💾 {sc('Backup JSON')}", callback_data=f"pro:backup:{app_tok}"),
            ],
            [
                InlineKeyboardButton(f"🧱 {sc('Buildpacks')}", callback_data=f"bp:menu:{app_tok}"),
                InlineKeyboardButton(f"🛠 {sc('Tools')}", callback_data=f"app:tools:{app_tok}"),
            ],
            [
                InlineKeyboardButton(f"🗑 {sc('Delete App')}", callback_data=f"app:del:{app_tok}", api_kwargs={"style": "danger"}),
                InlineKeyboardButton(f"⬅️ {sc('My Apps')}", callback_data="apps:list:0", api_kwargs={"style": "primary"}),
            ],
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=markup)


# ── Dynamic Dyno Manager ──────────────────────────────────────────────────────

@auth_required()
async def cb_dyno_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    try:
        formation = await client.list_formation(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    if not formation:
        await safe_edit_or_reply(
            update,
            f"⚡ <b>{sc('Dyno Manager')}</b> — <code>{h(app_name)}</code>\n\n"
            f"No processes found in formation. Deploy a valid <code>Procfile</code> or <code>heroku.yml</code> first.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"app:view:{app_tok}")]]),
        )
        return

    lines = [f"⚡ <b>{sc('Dyno Manager')}</b> — <code>{h(app_name)}</code>\n"]
    rows = []
    for f in formation:
        ptype = f.get("type", "worker")
        qty = int(f.get("quantity", 0))
        size = f.get("size", "eco")
        dot = "🟢" if qty > 0 else "🔴"
        lines.append(f"{dot} <b>{h(ptype)}</b> — <code>{qty}x {h(size)}</code>")

        pt = cb_store.put((app_name, ptype))
        toggle_btn = (
            InlineKeyboardButton(f"⏹ Stop {ptype}", callback_data=f"dyno:qty:{pt}:0", api_kwargs={"style": "danger"})
            if qty > 0
            else InlineKeyboardButton(f"▶️ Start {ptype}", callback_data=f"dyno:qty:{pt}:1")
        )
        rows.append(
            [
                toggle_btn,
                InlineKeyboardButton(f"📐 Size ({size})", callback_data=f"dyno:size_menu:{pt}"),
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(f"🔁 {sc('Restart All Dynos')}", callback_data=f"dyno:restart:{app_tok}", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}"),
        ]
    )
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_dyno_qty(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    parts = update.callback_query.data.split(":")
    pt = parts[2]
    qty = int(parts[3])
    pair = cb_store.get(pt)
    if not pair:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, ptype = pair
    app_tok = cb_store.put(app_name)

    client, _ = await get_heroku_client(context)
    try:
        await client.update_formation(app_name, ptype, quantity=qty)
        await update.callback_query.answer(f"✅ {ptype} scaled to {qty}x!")
        await log_event(
            context,
            "Dyno Scaled",
            [f"• <b>App:</b> <code>{h(app_name)}</code>", f"• <b>Process:</b> <code>{h(ptype)}</code> → <b>{qty}x</b>"],
            icon="⚡",
        )
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)
        return

    update.callback_query.data = f"dyno:menu:{app_tok}"
    await cb_dyno_menu(update, context)


@auth_required()
async def cb_dyno_size_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    pt = update.callback_query.data.split(":")[2]
    pair = cb_store.get(pt)
    if not pair:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, ptype = pair
    app_tok = cb_store.put(app_name)
    await update.callback_query.answer()

    rows = []
    for i in range(0, len(DYNO_SIZES), 2):
        row = []
        for s in DYNO_SIZES[i : i + 2]:
            row.append(InlineKeyboardButton(s.upper(), callback_data=f"dyno:setsize:{pt}:{s}"))
        rows.append(row)
    rows.append([InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"dyno:menu:{app_tok}")])

    await safe_edit_or_reply(
        update,
        f"📐 <b>{sc('Select Dyno Size')}</b>\n<b>App:</b> <code>{h(app_name)}</code>  •  <b>Process:</b> <code>{h(ptype)}</code>",
        reply_markup=InlineKeyboardMarkup(rows),
    )


@auth_required()
async def cb_dyno_setsize(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    parts = update.callback_query.data.split(":")
    pt, size = parts[2], parts[3]
    pair = cb_store.get(pt)
    if not pair:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, ptype = pair
    app_tok = cb_store.put(app_name)

    client, _ = await get_heroku_client(context)
    try:
        await client.update_formation(app_name, ptype, size=size)
        await update.callback_query.answer(f"✅ {ptype} dyno changed to {size}!")
        await log_event(
            context,
            "Dyno Size Changed",
            [f"• <b>App:</b> <code>{h(app_name)}</code>", f"• <b>Process:</b> <code>{h(ptype)}</code> → <code>{h(size)}</code>"],
            icon="📐",
        )
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)
        return

    update.callback_query.data = f"dyno:menu:{app_tok}"
    await cb_dyno_menu(update, context)


@auth_required()
async def cb_dyno_restart(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    client, _ = await get_heroku_client(context)
    try:
        await client.restart_dynos(app_name)
        await update.callback_query.answer(f"🔁 Restarted all dynos on {app_name}!", show_alert=True)
        await log_event(context, "Dynos Restarted", [f"• <b>App:</b> <code>{h(app_name)}</code>"], icon="🔁")
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)


# ── Live Logs ─────────────────────────────────────────────────────────────────

@auth_required()
async def cb_app_logs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("📄 Fetching live logs...")

    client, _ = await get_heroku_client(context)
    try:
        logs = await client.get_logs(app_name, lines=150)
    except HerokuAPIError as exc:
        await update.effective_chat.send_message(f"❌ <b>Log Error:</b> {h(exc.message)}", parse_mode=ParseMode.HTML)
        return

    if not logs.strip():
        await update.effective_chat.send_message(f"ℹ️ No recent logs available for <code>{h(app_name)}</code>.", parse_mode=ParseMode.HTML)
        return

    tail = logs[-3200:]
    bio = io.BytesIO(logs.encode("utf-8"))
    bio.name = f"{app_name}_logs.txt"
    await update.effective_chat.send_document(
        document=bio,
        caption=f"📄 <b>Latest Logs</b> — <code>{h(app_name)}</code>\n<pre>{h(tail[-850:])}</pre>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🧠 {sc('AI Diagnose Logs')}", callback_data=f"ai:diagnose:{app_tok}", api_kwargs={"style": "primary"})]]),
    )


# ── Releases & 1-Tap Rollback ─────────────────────────────────────────────────

@auth_required()
async def cb_app_releases(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    try:
        releases = await client.list_releases(app_name, limit=8)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    lines = [f"⏪ <b>{sc('Recent Releases')}</b> — <code>{h(app_name)}</code>\n", "Tap a previous version to rollback:\n"]
    rows = []
    for idx, rel in enumerate(releases):
        ver = rel.get("version")
        desc = (rel.get("description") or "release")[:42]
        status = rel.get("status", "")
        tag = " (current)" if idx == 0 else ""
        lines.append(f"• <b>v{ver}</b>{tag} — {h(desc)} <i>[{h(status)}]</i>")
        if idx > 0 and rel.get("id"):
            rt = cb_store.put((app_name, rel["id"], ver))
            rows.append([InlineKeyboardButton(f"⏪ Rollback to v{ver}", callback_data=f"app:rb:{rt}")])

    rows.append([InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")])
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_app_rollback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = update.callback_query.data.split(":")[2]
    item = cb_store.get(rt)
    if not item:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, rel_id, ver = item
    app_tok = cb_store.put(app_name)
    client, _ = await get_heroku_client(context)
    try:
        await client.rollback_release(app_name, rel_id)
        await update.callback_query.answer(f"⏪ Rolled back {app_name} to v{ver}!", show_alert=True)
        await log_event(
            context,
            "Release Rolled Back",
            [f"• <b>App:</b> <code>{h(app_name)}</code>", f"• <b>Version:</b> <code>v{ver}</code>"],
            icon="⏪",
        )
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)
        return

    update.callback_query.data = f"app:releases:{app_tok}"
    await cb_app_releases(update, context)


# ── Buildpacks ────────────────────────────────────────────────────────────────

@auth_required()
async def cb_bp_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    try:
        bps = await client.get_buildpacks(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    urls = [b.get("buildpack", {}).get("url", "") for b in bps if b.get("buildpack")]
    if urls:
        bp_text = "\n".join(f"{idx}. <code>{h(u)}</code>" for idx, u in enumerate(urls, 1))
    else:
        bp_text = "<i>No buildpacks set (container stack or auto-detect).</i>"

    text = f"🧱 <b>{sc('Buildpacks')}</b> — <code>{h(app_name)}</code>\n\n{bp_text}"
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"➕ {sc('Set Buildpacks')}", callback_data=f"bp:set:{app_tok}"),
                InlineKeyboardButton(f"🧹 {sc('Clear All')}", callback_data=f"bp:clear:{app_tok}", api_kwargs={"style": "danger"}),
            ],
            [InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")],
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_bp_set(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "set_buildpacks", "app_name": app_name}
    await safe_edit_or_reply(
        update,
        f"🧱 Send buildpack URLs (one per line) for <code>{h(app_name)}</code>.\n"
        f"Example:\n<code>heroku/python</code>\n<code>https://github.com/jonathanong/heroku-buildpack-ffmpeg-latest.git</code>\n\n"
        f"<i>Send /cancel to abort.</i>",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"bp:menu:{app_tok}")]]),
    )


@auth_required()
async def cb_bp_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    client, _ = await get_heroku_client(context)
    try:
        await client.set_buildpacks(app_name, [])
        await update.callback_query.answer("🧹 Cleared all buildpacks.")
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)
        return
    update.callback_query.data = f"bp:menu:{app_tok}"
    await cb_bp_menu(update, context)


# ── Tools (Maintenance, Rename, Build History) & Delete ───────────────────────

@auth_required()
async def cb_app_tools(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    try:
        info = await client.get_app(app_name)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    is_maint = bool(info.get("maintenance"))
    maint_btn = (
        InlineKeyboardButton(f"🟢 {sc('Disable Maintenance')}", callback_data=f"app:maint:{app_tok}:0")
        if is_maint
        else InlineKeyboardButton(f"🟡 {sc('Enable Maintenance')}", callback_data=f"app:maint:{app_tok}:1")
    )

    text = f"🛠 <b>{sc('Advanced Tools')}</b> — <code>{h(app_name)}</code>"
    markup = InlineKeyboardMarkup(
        [
            [maint_btn],
            [
                InlineKeyboardButton(f"✏️ {sc('Rename App')}", callback_data=f"app:rename:{app_tok}"),
                InlineKeyboardButton(f"🏗 {sc('Build History')}", callback_data=f"app:builds:{app_tok}"),
            ],
            [InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")],
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_app_maint(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    parts = update.callback_query.data.split(":")
    app_tok, flag = parts[2], parts[3] == "1"
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    client, _ = await get_heroku_client(context)
    try:
        await client.toggle_maintenance(app_name, flag)
        await update.callback_query.answer(f"✅ Maintenance mode {'ON' if flag else 'OFF'}.")
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)
        return
    update.callback_query.data = f"app:tools:{app_tok}"
    await cb_app_tools(update, context)


@auth_required()
async def cb_app_rename(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "rename_app", "app_name": app_name}
    await safe_edit_or_reply(
        update,
        f"✏️ Send the new name for <code>{h(app_name)}</code> (3–30 lowercase letters, numbers, hyphens).\n"
        f"<i>Send /cancel to abort.</i>",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=f"app:tools:{app_tok}")]]),
    )


@auth_required()
async def cb_app_builds(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    client, _ = await get_heroku_client(context)
    try:
        builds = (await client.list_builds(app_name))[:5]
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    lines = [f"🏗 <b>{sc('Recent Builds')}</b> — <code>{h(app_name)}</code>\n"]
    rows = []
    for b in builds:
        st = b.get("status", "unknown")
        icon = "✅" if st == "succeeded" else ("⏳" if st == "pending" else "❌")
        ts = (b.get("created_at") or "")[:16].replace("T", " ")
        lines.append(f"{icon} <b>{h(st.upper())}</b> — <code>{h(ts)}</code>")
        if b.get("output_stream_url"):
            bt = cb_store.put((app_name, b["output_stream_url"], ts))
            rows.append([InlineKeyboardButton(f"📄 Logs ({ts})", callback_data=f"app:blog:{bt}")])

    rows.append([InlineKeyboardButton(f"⬅️ {sc('Tools')}", callback_data=f"app:tools:{app_tok}")])
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_build_log(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    bt = update.callback_query.data.split(":")[2]
    item = cb_store.get(bt)
    if not item:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    app_name, stream_url, ts = item
    await update.callback_query.answer("📄 Downloading build log...")
    client, _ = await get_heroku_client(context)
    try:
        raw = await client.fetch_text_url(stream_url)
    except HerokuAPIError as exc:
        await update.effective_chat.send_message(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)
        return

    bio = io.BytesIO((raw or "(empty build log)").encode("utf-8"))
    bio.name = f"{app_name}_build.txt"
    app_tok = cb_store.put(app_name)
    await update.effective_chat.send_document(
        document=bio,
        caption=f"🏗 <b>Build Log</b> — <code>{h(app_name)}</code> (<code>{h(ts)}</code>)",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🧠 {sc('AI Diagnose')}", callback_data=f"ai:diagnose:{app_tok}", api_kwargs={"style": "primary"})]]),
    )


@auth_required()
async def cb_app_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()
    await safe_edit_or_reply(
        update,
        f"⚠️ <b>{sc('Confirm Permanent Deletion')}</b>\n\n"
        f"Are you sure you want to permanently delete <code>{h(app_name)}</code>?\n"
        f"This action cannot be undone.",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🗑 {sc('Yes, Delete')}", callback_data=f"app:delok:{app_tok}", api_kwargs={"style": "danger"}),
                    InlineKeyboardButton(f"✖️ {sc('Cancel')}", callback_data=f"app:view:{app_tok}", api_kwargs={"style": "danger"}),
                ]
            ]
        ),
    )


@auth_required()
async def cb_app_delete_exec(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    client, _ = await get_heroku_client(context)
    try:
        await client.delete_app(app_name)
        await update.callback_query.answer(f"🗑 Deleted {app_name}!", show_alert=True)
        await log_event(
            context,
            "App Deleted",
            [
                f"• <b>App:</b> <code>{h(app_name)}</code>",
                f"• <b>By:</b> <code>{update.effective_user.id}</code>",
            ],
            icon="🗑",
        )
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:180]}", show_alert=True)
        return

    update.callback_query.data = "apps:list:0"
    await show_apps_list(update, context, page=0)


async def process_app_tool_input(update: Update, context: ContextTypes.DEFAULT_TYPE, state: dict, raw_text: str) -> None:
    app_name = state["app_name"]
    client, _ = await get_heroku_client(context)
    if not client:
        await update.effective_message.reply_text("⚠️ No active Heroku account.")
        return

    if state["type"] == "rename_app":
        ok, cleaned = validate_heroku_app_name(raw_text)
        if not ok:
            await update.effective_message.reply_text(f"⚠️ {h(cleaned)}", parse_mode=ParseMode.HTML)
            return
        try:
            await client.rename_app(app_name, cleaned)
        except HerokuAPIError as exc:
            await update.effective_message.reply_text(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)
            return
        context.user_data.pop("awaiting", None)
        await log_event(
            context,
            "App Renamed",
            [f"• <code>{h(app_name)}</code> → <code>{h(cleaned)}</code>"],
            icon="✏️",
        )
        new_tok = cb_store.put(cleaned)
        await update.effective_message.reply_text(
            f"✅ Renamed <code>{h(app_name)}</code> → <code>{h(cleaned)}</code>.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"📦 {sc('Open App')}", callback_data=f"app:view:{new_tok}")]]),
        )
    elif state["type"] == "set_buildpacks":
        urls = [line.strip() for line in raw_text.splitlines() if line.strip()]
        try:
            await client.set_buildpacks(app_name, urls)
        except HerokuAPIError as exc:
            await update.effective_message.reply_text(f"❌ {h(exc.message)}", parse_mode=ParseMode.HTML)
            return
        context.user_data.pop("awaiting", None)
        app_tok = cb_store.put(app_name)
        await update.effective_message.reply_text(
            f"✅ Updated buildpacks for <code>{h(app_name)}</code> (<code>{len(urls)}</code> set).",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🧱 {sc('Buildpacks')}", callback_data=f"bp:menu:{app_tok}")]]),
        )


def register(app) -> None:
    app.add_handler(CommandHandler(["apps", "myhost", "mybots", "heroku", "hosted"], show_apps_list))
    app.add_handler(CommandHandler("fleet", cb_fleet_status))
    app.add_handler(CallbackQueryHandler(cb_fleet_status, pattern=r"^apps:fleet$"))
    app.add_handler(CallbackQueryHandler(cb_restart_all_running, pattern=r"^apps:restart_all$"))
    app.add_handler(CallbackQueryHandler(show_apps_list, pattern=r"^apps:list:\d+$"))
    app.add_handler(CallbackQueryHandler(cb_app_view, pattern=r"^app:view:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_dyno_menu, pattern=r"^dyno:menu:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_dyno_qty, pattern=r"^dyno:qty:[^:]+:\d+$"))
    app.add_handler(CallbackQueryHandler(cb_dyno_size_menu, pattern=r"^dyno:size_menu:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_dyno_setsize, pattern=r"^dyno:setsize:[^:]+:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_dyno_restart, pattern=r"^dyno:restart:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_logs, pattern=r"^app:logs:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_releases, pattern=r"^app:releases:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_rollback, pattern=r"^app:rb:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_bp_menu, pattern=r"^bp:menu:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_bp_set, pattern=r"^bp:set:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_bp_clear, pattern=r"^bp:clear:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_tools, pattern=r"^app:tools:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_maint, pattern=r"^app:maint:[^:]+:[01]$"))
    app.add_handler(CallbackQueryHandler(cb_app_rename, pattern=r"^app:rename:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_builds, pattern=r"^app:builds:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_build_log, pattern=r"^app:blog:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_delete_confirm, pattern=r"^app:del:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_app_delete_exec, pattern=r"^app:delok:[^:]+$"))
