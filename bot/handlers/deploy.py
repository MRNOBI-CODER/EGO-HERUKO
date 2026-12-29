from __future__ import annotations

import asyncio
import re
from typing import Any
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.constants import ChatType, ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from bot.config import config
from bot.github_api import GitHubAPIError, GitHubClient, canonical_repo_url, parse_repo_url
from bot.handlers import auth_required, get_db, get_github_token, get_heroku_client, safe_edit_or_reply
from bot.handlers.accounts import (
    accounts_menu,
    process_add_account_input,
    process_add_repo_input,
    process_set_gh_token,
    repos_menu,
)
from bot.handlers.ai_assistant import (
    ai_menu,
    process_ai_ask,
    process_ai_clean_env,
    process_ai_key_input,
    process_ai_scan_repo,
)
from bot.handlers.apps import cb_fleet_status, process_app_tool_input, show_apps_list
from bot.handlers.config_vars import process_var_text_input
from bot.handlers.settings import (
    process_add_sudo_ui,
    process_set_log_group,
    process_log_photo_url,
    process_start_photo_url,
    settings_menu,
)
from bot.handlers.start import cmd_help, cmd_ping, cmd_start
from bot.heroku_api import HerokuAPIError
from bot.logger import log_event, send_log
from bot.ui import (
    cb_store,
    ego_footer,
    ego_header,
    generate_app_name,
    h,
    parse_env_text,
    progress_bar,
    sc,
    validate_heroku_app_name,
)

_GH_URL_IN_TEXT = re.compile(r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


def _new_deploy_state() -> dict[str, Any]:
    return {"mode": "new", "env": {}, "region": "us", "stack": "heroku-24", "auto_start": True}


# ── Step 1: Start Host Wizard ─────────────────────────────────────────────────

@auth_required()
async def start_host_wizard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()

    client, acc = await get_heroku_client(context)
    if not client or not acc:
        await safe_edit_or_reply(
            update,
            "⚠️ <b>No Heroku account connected.</b>\nAdd your Heroku API key first to host a bot.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(f"➕ {sc('Add Account')}", callback_data="acc:add")]]
            ),
        )
        return

    context.user_data["deploy"] = _new_deploy_state()
    context.user_data.pop("awaiting", None)

    db = get_db(context)
    repos = await db.list_repos()

    text = (
        f"{ego_header('1-Click Bot Hoster', '🚀')}\n"
        f"• <b>Active Account:</b> {h(acc['label'])}\n"
        f"Choose a saved repo preset or paste any public/private GitHub URL:\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    rows = []
    for r in repos:
        rows.append([InlineKeyboardButton(f"📁 {r['name']}", callback_data=f"deploy:preset:{r['id']}")])
    rows.append([InlineKeyboardButton(f"🌐 {sc('Custom GitHub URL')}", callback_data="deploy:custom")])
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_deploy_urltok(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tok = update.callback_query.data.split(":")[2]
    pair = cb_store.get(tok)
    if not pair:
        await update.callback_query.answer("⚠️ Link expired.", show_alert=True)
        return
    owner, repo = pair
    await update.callback_query.answer("Loading repo branches...")
    context.user_data["deploy"] = _new_deploy_state()
    await _load_repo_branches(update, context, canonical_repo_url(owner, repo))


@auth_required()
async def cb_save_urltok_preset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tok = update.callback_query.data.split(":")[2]
    pair = cb_store.get(tok)
    if not pair:
        await update.callback_query.answer("⚠️ Link expired.", show_alert=True)
        return
    owner, repo = pair
    db = get_db(context)
    await db.add_repo(repo, canonical_repo_url(owner, repo), "")
    await update.callback_query.answer(f"✅ Saved {repo} to presets!", show_alert=True)


@auth_required()
async def cb_deploy_custom(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    deploy = context.user_data.setdefault("deploy", _new_deploy_state())
    context.user_data["awaiting"] = {"type": "deploy_repo_url"}
    back_cb = "deploy:start" if deploy.get("mode") == "new" else f"app:view:{cb_store.put(deploy.get('app_name', ''))}"
    await safe_edit_or_reply(
        update,
        f"{ego_header('Enter GitHub Repo', '🌐')}\n"
        f"Send a GitHub URL or <code>owner/repo</code>.\n"
        f"Example: <code>https://github.com/MrXjatav/my-bot</code>\n"
        f"<i>Private repos work automatically with /setgh. Send /cancel to abort.</i>\n"
        f"",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data=back_cb)]]),
    )


@auth_required()
async def cb_deploy_preset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    repo_id = int(update.callback_query.data.split(":")[2])
    await update.callback_query.answer("Loading repo branches...")
    db = get_db(context)
    preset = await db.get_repo(repo_id)
    if not preset:
        await safe_edit_or_reply(update, "⚠️ Repo preset not found.")
        return
    context.user_data.setdefault("deploy", _new_deploy_state())
    await _load_repo_branches(update, context, preset["repo_url"], preferred_branch=preset.get("default_branch", ""))


async def _load_repo_branches(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    raw_url: str,
    preferred_branch: str = "",
) -> None:
    try:
        owner, repo = parse_repo_url(raw_url)
    except ValueError as exc:
        await safe_edit_or_reply(update, f"⚠️ {h(str(exc))}")
        return

    gh_token = await get_github_token(context)
    session = context.application.bot_data.get("http_session")
    gh = GitHubClient(token=gh_token, session=session)

    try:
        info = await gh.get_repo_info(owner, repo)
        branches = await gh.list_branches(owner, repo)
    except GitHubAPIError as exc:
        await safe_edit_or_reply(
            update,
            f"❌ <b>GitHub Error:</b> {h(exc.message)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="deploy:start")]]),
        )
        return

    default_branch = preferred_branch or info.get("default_branch") or (branches[0] if branches else "main")
    if default_branch not in branches:
        branches.insert(0, default_branch)

    deploy = context.user_data.setdefault("deploy", _new_deploy_state())
    deploy["owner"] = owner
    deploy["repo"] = repo
    deploy["repo_url"] = canonical_repo_url(owner, repo)
    deploy["private"] = bool(info.get("private"))

    priv_badge = "🔒 Private" if deploy["private"] else "🌍 Public"
    text = (
        f"{ego_header('Select Branch', '🌿')}\n"
        f"• <b>Repo:</b> <code>{h(owner)}/{h(repo)}</code> ({priv_badge})\n"
        f"• <b>Default:</b> <code>{h(default_branch)}</code>\n"
        f"Choose the branch to deploy:\n"
        f""
    )

    rows = []
    for i in range(0, min(len(branches), 12), 2):
        row = []
        for br in branches[i : i + 2]:
            bt = cb_store.put(br)
            star = "⭐ " if br == default_branch else ""
            row.append(InlineKeyboardButton(f"{star}{br[:24]}", callback_data=f"deploy:branch:{bt}"))
        rows.append(row)
    rows.append([InlineKeyboardButton(f"✖️ {sc('Cancel')}", callback_data="ui:home", api_kwargs={"style": "danger"})])
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ── Step 2: Branch Selected -> Read app.json & Ask App Name (or Re-Deploy) ────

@auth_required()
async def cb_deploy_branch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    bt = update.callback_query.data.split(":")[2]
    branch = cb_store.get(bt)
    deploy = context.user_data.get("deploy")
    if not branch or not deploy:
        await update.callback_query.answer("⚠️ Session expired. Start /host again.", show_alert=True)
        return
    await update.callback_query.answer("Reading repository manifest...")

    deploy["branch"] = branch
    owner, repo = deploy["owner"], deploy["repo"]

    if deploy.get("mode") == "redeploy" and deploy.get("app_name"):
        await _execute_redeploy(update, context, deploy["app_name"], owner, repo, branch)
        return

    gh_token = await get_github_token(context)
    session = context.application.bot_data.get("http_session")
    gh = GitHubClient(token=gh_token, session=session)

    app_json = await gh.fetch_app_json(owner, repo, branch)
    has_container = await gh.detect_container_stack(owner, repo, branch)

    deploy["app_json"] = app_json or {}
    if (app_json and app_json.get("stack") == "container") or has_container:
        deploy["stack"] = "container"
    else:
        deploy["stack"] = "heroku-24"

    buildpacks = []
    if app_json and isinstance(app_json.get("buildpacks"), list):
        for bp in app_json["buildpacks"]:
            if isinstance(bp, dict) and bp.get("url"):
                buildpacks.append(bp["url"])
    deploy["buildpacks"] = buildpacks

    env_schema = (app_json or {}).get("env") or {}
    deploy["env_schema"] = env_schema if isinstance(env_schema, dict) else {}

    context.user_data["awaiting"] = {"type": "deploy_app_name"}
    suggested = generate_app_name(repo)
    deploy["suggested_name"] = suggested

    text = (
        f"{ego_header('Name Your App', '🏷')}\n"
        f"• <b>Source:</b> <code>{h(owner)}/{h(repo)}@{h(branch)}</code>\n"
        f"• <b>Stack:</b> <code>{h(deploy['stack'])}</code> • <b>Vars:</b> <code>{len(deploy['env_schema'])}</code>\n"
        f"Type a lowercase app name or tap <b>Auto-Generate</b> below:\n"
        f""
    )
    markup = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"🎲 Auto: {suggested}", callback_data="deploy:autoname")],
            [InlineKeyboardButton(f"🕵️ {sc('AI Scan This Repo')}", callback_data="ai:scan_deploy")],
            [InlineKeyboardButton(f"✖️ {sc('Cancel')}", callback_data="ui:home")],
        ]
    )
    await safe_edit_or_reply(update, text, reply_markup=markup)


@auth_required()
async def cb_deploy_autoname(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data.get("deploy")
    if not deploy:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("Checking name availability...")
    name = deploy.get("suggested_name") or generate_app_name(deploy.get("repo", "bot"))
    await _accept_app_name(update, context, name)


async def _accept_app_name(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_name: str) -> None:
    ok, cleaned = validate_heroku_app_name(raw_name)
    if not ok:
        await safe_edit_or_reply(update, f"⚠️ {h(cleaned)}\nTry another name or /cancel.")
        return

    client, _ = await get_heroku_client(context)
    try:
        available = await client.is_app_name_available(cleaned)
    except HerokuAPIError as exc:
        await safe_edit_or_reply(update, f"❌ {h(exc.message)}")
        return

    if not available:
        alt = generate_app_name(cleaned)
        context.user_data["deploy"]["suggested_name"] = alt
        await safe_edit_or_reply(
            update,
            f"⚠️ <code>{h(cleaned)}</code> is already taken on Heroku. Send another name or tap below:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🎲 Use {alt}", callback_data="deploy:autoname")]]),
        )
        return

    context.user_data.pop("awaiting", None)
    deploy = context.user_data["deploy"]
    deploy["app_name"] = cleaned
    await _show_predeploy_config(update, context)


async def _show_predeploy_config(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data["deploy"]
    region = deploy.get("region", "us")
    stack = deploy.get("stack", "heroku-24")
    auto_start = deploy.get("auto_start", True)
    env_count = len(deploy.get("env", {}))
    schema_count = len(deploy.get("env_schema", {}))

    text = (
        f"{ego_header('Configure & Launch', '⚙️')}\n"
        f"• <b>App:</b> <code>{h(deploy['app_name'])}</code>\n"
        f"• <b>Source:</b> <code>{h(deploy['owner'])}/{h(deploy['repo'])}@{h(deploy['branch'])}</code>\n"
        f"• <b>Region:</b> <code>{region.upper()}</code> • <b>Stack:</b> <code>{h(stack)}</code>\n"
        f"• <b>Auto-Start:</b> {'🟢 ON' if auto_start else '⚪ OFF'} • <b>Vars:</b> <code>{env_count}/{schema_count}</code>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    rows = [
        [
            InlineKeyboardButton(f"{'✅ ' if region == 'us' else ''}🇺🇸 US", callback_data="deploy:reg:us"),
            InlineKeyboardButton(f"{'✅ ' if region == 'eu' else ''}🇪🇺 EU", callback_data="deploy:reg:eu"),
            InlineKeyboardButton(f"🧱 {stack}", callback_data="deploy:togglestack"),
        ],
        [
            InlineKeyboardButton(f"⚡ Auto-Start: {'ON' if auto_start else 'OFF'}", callback_data="deploy:toggleauto", api_kwargs={"style": "success" if auto_start else "danger"}),
            InlineKeyboardButton(f"🕵️ {sc('AI Scan Repo')}", callback_data="ai:scan_deploy", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"⚡ {sc('Paste Bulk .env')}", callback_data="deploy:env_bulk"),
            InlineKeyboardButton(f"📝 {sc('Guided Vars')}", callback_data="deploy:env_guided"),
        ],
        [InlineKeyboardButton(f"🚀 {sc('Launch Deploy Now')}", callback_data="deploy:launch")],
        [InlineKeyboardButton(f"✖️ {sc('Cancel')}", callback_data="ui:home")],
    ]
    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_deploy_region(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    reg = update.callback_query.data.split(":")[2]
    deploy = context.user_data.get("deploy")
    if not deploy:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    deploy["region"] = reg
    await update.callback_query.answer(f"Region set to {reg.upper()}")
    await _show_predeploy_config(update, context)


@auth_required()
async def cb_deploy_togglestack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data.get("deploy")
    if not deploy:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    deploy["stack"] = "container" if deploy.get("stack") != "container" else "heroku-24"
    await update.callback_query.answer(f"Stack set to {deploy['stack']}")
    await _show_predeploy_config(update, context)


@auth_required()
async def cb_deploy_toggleauto(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data.get("deploy")
    if not deploy:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    deploy["auto_start"] = not deploy.get("auto_start", True)
    await update.callback_query.answer(f"Auto-Start Dyno: {'ON' if deploy['auto_start'] else 'OFF'}")
    await _show_predeploy_config(update, context)


@auth_required()
async def cb_deploy_env_bulk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data.get("deploy")
    if not deploy:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "deploy_bulk_env"}

    schema = deploy.get("env_schema") or {}
    hint = ""
    if schema:
        sample = "\n".join(f"{k}=" for k in list(schema.keys())[:15])
        hint = f"\n<b>Detected keys from app.json:</b>\n<pre>{h(sample)}</pre>"

    await safe_edit_or_reply(
        update,
        f"{ego_header('Paste Bulk .env', '⚡')}\n"
        f"Send all your <code>KEY=VALUE</code> lines in ONE message.{hint}\n"
        f"<i>Your message auto-deletes after reading. Send /cancel to abort.</i>",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="deploy:back_cfg")]]),
    )


@auth_required()
async def cb_deploy_env_guided(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data.get("deploy")
    if not deploy:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    schema = deploy.get("env_schema") or {}
    if not schema:
        await update.callback_query.answer("No app.json vars found — use Bulk .env or AI Scan Repo!", show_alert=True)
        return
    await update.callback_query.answer()
    deploy["guided_keys"] = list(schema.keys())
    deploy["guided_idx"] = 0
    await _prompt_next_guided_var(update, context)


async def _prompt_next_guided_var(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data["deploy"]
    keys = deploy.get("guided_keys", [])
    idx = deploy.get("guided_idx", 0)
    if idx >= len(keys):
        context.user_data.pop("awaiting", None)
        await _show_predeploy_config(update, context)
        return

    key = keys[idx]
    meta = deploy.get("env_schema", {}).get(key, {})
    desc = meta.get("description", "No description") if isinstance(meta, dict) else ""
    default_val = meta.get("value", "") if isinstance(meta, dict) else ""
    required = meta.get("required", True) if isinstance(meta, dict) else True

    context.user_data["awaiting"] = {"type": "deploy_guided_var", "key": key}
    req_badge = "🔴 Required" if required else "⚪ Optional"
    def_line = f"\n• <b>Default:</b> <code>{h(default_val)}</code>" if default_val else ""

    rows = []
    btn_row = []
    if default_val:
        btn_row.append(InlineKeyboardButton("✅ Use Default", callback_data="deploy:g_default", api_kwargs={"style": "success"}))
    btn_row.append(InlineKeyboardButton("⏭ Skip", callback_data="deploy:g_skip"))
    rows.append(btn_row)
    rows.append([InlineKeyboardButton(f"✅ Done ({idx}/{len(keys)})", callback_data="deploy:back_cfg", api_kwargs={"style": "success"})])

    await safe_edit_or_reply(
        update,
        f"📝 <b>{sc('Guided Config')}</b> ({idx + 1}/{len(keys)})\n\n"
        f"• <b>Key:</b> <code>{h(key)}</code> ({req_badge})\n"
        f"• <b>Info:</b> {h(desc)}{def_line}\n\n"
        f"Send the value for <code>{h(key)}</code>:",
        reply_markup=InlineKeyboardMarkup(rows),
    )


@auth_required()
async def cb_deploy_guided_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    action = update.callback_query.data.split(":")[1]
    deploy = context.user_data.get("deploy")
    if not deploy:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()
    keys = deploy.get("guided_keys", [])
    idx = deploy.get("guided_idx", 0)
    if idx < len(keys):
        key = keys[idx]
        if action == "g_default":
            meta = deploy.get("env_schema", {}).get(key, {})
            if isinstance(meta, dict) and meta.get("value") is not None:
                deploy["env"][key] = str(meta["value"])
        deploy["guided_idx"] = idx + 1
    await _prompt_next_guided_var(update, context)


@auth_required()
async def cb_deploy_back_cfg(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data.pop("awaiting", None)
    await _show_predeploy_config(update, context)


# ── Step 3: Launch Build & Animated Live Progress Tracker ─────────────────────

@auth_required()
async def cb_deploy_launch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data.get("deploy")
    if not deploy or not deploy.get("app_name"):
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("🚀 Launching deployment...")

    client, acc = await get_heroku_client(context)
    if not client or not acc:
        await safe_edit_or_reply(update, "⚠️ No active Heroku account.")
        return

    app_name = deploy["app_name"]
    owner, repo, branch = deploy["owner"], deploy["repo"], deploy["branch"]
    region, stack = deploy.get("region", "us"), deploy.get("stack", "heroku-24")
    auto_start = bool(deploy.get("auto_start", True))
    env_vars: dict[str, str] = deploy.get("env", {})
    buildpacks: list[str] = deploy.get("buildpacks", [])

    status_msg = await update.effective_chat.send_message(
        f"{ego_header('Deploying App', '🚀')}\n"
        f"• <b>App:</b> <code>{h(app_name)}</code>\n"
        f"<code>{progress_bar(15)}</code>\n"
        f"<i>Creating Heroku app ({region.upper()} / {h(stack)})...</i>\n"
        f"",
        parse_mode=ParseMode.HTML,
    )

    try:
        await client.create_app(app_name, region=region, stack=stack)

        if buildpacks and stack != "container":
            await status_msg.edit_text(
                f"{ego_header('Deploying App', '🚀')}\n"
                f"• <b>App:</b> <code>{h(app_name)}</code>\n"
                f"<code>{progress_bar(30)}</code>\n"
                f"<i>Attaching {len(buildpacks)} buildpack(s)...</i>\n"
                f"",
                parse_mode=ParseMode.HTML,
            )
            await client.set_buildpacks(app_name, buildpacks)

        if env_vars:
            await status_msg.edit_text(
                f"{ego_header('Deploying App', '🚀')}\n"
                f"• <b>App:</b> <code>{h(app_name)}</code>\n"
                f"<code>{progress_bar(45)}</code>\n"
                f"<i>Applying {len(env_vars)} config var(s)...</i>\n"
                f"",
                parse_mode=ParseMode.HTML,
            )
            await client.patch_config_vars(app_name, env_vars)

        await status_msg.edit_text(
            f"{ego_header('Deploying App', '🚀')}\n"
            f"• <b>App:</b> <code>{h(app_name)}</code>\n"
            f"<code>{progress_bar(55)}</code>\n"
            f"<i>Triggering build from {h(owner)}/{h(repo)}@{h(branch)}...</i>\n"
            f"",
            parse_mode=ParseMode.HTML,
        )

        gh_token = await get_github_token(context)
        session = context.application.bot_data.get("http_session")
        gh = GitHubClient(token=gh_token, session=session)
        tarball_url = await gh.get_tarball_url(owner, repo, branch)

        build = await client.create_build(app_name, tarball_url, version=branch)
        db = get_db(context)
        await db.save_app_source(app_name, canonical_repo_url(owner, repo), branch)
        context.user_data.pop("deploy", None)
    except (HerokuAPIError, GitHubAPIError) as exc:
        await status_msg.edit_text(
            f"❌ <b>Deployment Failed:</b>\n<code>{h(str(exc))}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    actor = update.effective_user.full_name if update.effective_user else "Owner"
    await log_event(
        context,
        "New App Deploy Started",
        [
            f"• <b>App:</b> <code>{h(app_name)}</code> ({region.upper()} / {h(stack)})",
            f"• <b>Source:</b> <code>{h(owner)}/{h(repo)}@{h(branch)}</code>",
            f"• <b>Account:</b> {h(acc['label'])}  •  <b>By:</b> {h(actor)}",
        ],
        icon="🚀",
    )

    asyncio.create_task(
        _track_build(
            context.application,
            client,
            status_msg,
            app_name,
            build["id"],
            auto_start=auto_start,
        )
    )


async def _track_build(
    application: Application,
    client: Any,
    msg: Message,
    app_name: str,
    build_id: str,
    auto_start: bool = False,
) -> None:
    """Polls Heroku Build API with animated progress bar, auto-starts dyno, and logs final status."""
    app_tok = cb_store.put(app_name)
    spinners = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧"]
    last_status = "pending"
    output_url = ""

    for step in range(90):
        await asyncio.sleep(5)
        try:
            info = await client.get_build(app_name, build_id)
        except Exception:
            continue

        last_status = info.get("status", "pending")
        output_url = info.get("output_stream_url") or output_url

        if last_status == "pending":
            if step % 2 == 0:
                spin = spinners[step % len(spinners)]
                pct = min(95, 60 + step * 2)
                try:
                    await msg.edit_text(
                        f"{ego_header('Building On Heroku', spin)}\n"
                        f"• <b>App:</b> <code>{h(app_name)}</code>\n"
                        f"<code>{progress_bar(pct)}</code>\n"
                        f"<i>Status: pending • Elapsed: {(step + 1) * 5}s</i>\n"
                        f"",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass
            continue
        break

    rows = []
    auto_note = ""
    if last_status == "succeeded":
        if auto_start:
            try:
                formation = await client.list_formation(app_name)
                if formation:
                    target = next((f for f in formation if f.get("type") == "worker"), formation[0])
                    if int(target.get("quantity", 0)) == 0:
                        await client.update_formation(app_name, target["type"], quantity=1)
                        auto_note = f"\n• ⚡ Auto-started <code>{h(target['type'])}</code> dyno (1x)."
            except Exception:
                pass

        header = (
            f"{ego_header('Build Succeeded', '✅')}\n"
            f"• <b>App:</b> <code>{h(app_name)}</code>\n"
            f"<code>{progress_bar(100)}</code>{auto_note}\n"
            f"{ego_footer(config.updates_url, config.developer_url)}"
        )
        rows.append(
            [
                InlineKeyboardButton(f"⚡ {sc('Dynos & Scale')}", callback_data=f"dyno:menu:{app_tok}", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"📦 {sc('App Panel')}", callback_data=f"app:view:{app_tok}"),
            ]
        )
        await send_log(
            application,
            "Build Succeeded",
            [f"• <b>App:</b> <code>{h(app_name)}</code>" + (f"\n• {auto_note.strip()}" if auto_note else "")],
            icon="✅",
        )
    elif last_status == "failed":
        header = (
            f"{ego_header('Build Failed', '❌')}\n"
            f"• <b>App:</b> <code>{h(app_name)}</code>\n"
            f"Tap <b>AI Diagnose</b> for instant root-cause &amp; fix!\n"
            f"{ego_footer(config.updates_url, config.developer_url)}"
        )
        rows.append(
            [
                InlineKeyboardButton(f"🧠 {sc('AI Diagnose')}", callback_data=f"ai:diagnose:{app_tok}", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"📦 {sc('App Panel')}", callback_data=f"app:view:{app_tok}"),
            ]
        )
        await send_log(
            application,
            "Build Failed",
            [f"• <b>App:</b> <code>{h(app_name)}</code>"],
            icon="❌",
        )
    else:
        header = (
            f"{ego_header('Build Running', '⏳')}\n"
            f"• <b>App:</b> <code>{h(app_name)}</code>\n"
            f"Check progress under <b>Tools → Build History</b>.\n"
            f"{ego_footer(config.updates_url, config.developer_url)}"
        )
        rows.append([InlineKeyboardButton(f"📦 {sc('App Panel')}", callback_data=f"app:view:{app_tok}")])

    if output_url:
        bt = cb_store.put((app_name, output_url, "latest"))
        rows.append([InlineKeyboardButton(f"📄 {sc('View Build Logs')}", callback_data=f"app:blog:{bt}")])

    try:
        await msg.edit_text(
            header,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
            disable_web_page_preview=True,
        )
    except Exception:
        pass


# ── 1-Tap Re-Deploy ───────────────────────────────────────────────────────────

@auth_required()
async def cb_redeploy_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer()

    db = get_db(context)
    saved_src = await db.get_app_source(app_name)
    presets = await db.list_repos()
    context.user_data["deploy"] = {"mode": "redeploy", "app_name": app_name}

    lines = [f"{ego_header('Re-Deploy App', '🔄')}", f"• <b>App:</b> <code>{h(app_name)}</code>"]
    rows = []

    if saved_src:
        lines.append(f"• <b>Last Source:</b> <code>{h(saved_src['repo_url'])}</code> (<code>{h(saved_src['branch'])}</code>)")
        rows.append([InlineKeyboardButton(f"⚡ Quick Re-Deploy ({saved_src['branch']})", callback_data=f"redeploy:quick:{app_tok}", api_kwargs={"style": "success"})])

    for p in presets[:6]:
        rows.append([InlineKeyboardButton(f"📁 {p['name']}", callback_data=f"deploy:preset:{p['id']}")])

    rows.append([InlineKeyboardButton(f"🌐 {sc('Custom GitHub URL')}", callback_data="deploy:custom")])
    rows.append([InlineKeyboardButton(f"⬅️ {sc('App Panel')}", callback_data=f"app:view:{app_tok}")])
    lines.append(ego_footer(config.updates_url, config.developer_url))
    await safe_edit_or_reply(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@auth_required()
async def cb_redeploy_quick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    db = get_db(context)
    src = await db.get_app_source(app_name)
    if not src:
        await update.callback_query.answer("No saved source found.", show_alert=True)
        return
    await update.callback_query.answer("🔄 Starting quick re-deploy...")
    owner, repo = parse_repo_url(src["repo_url"])
    await _execute_redeploy(update, context, app_name, owner, repo, src["branch"])


async def _execute_redeploy(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    app_name: str,
    owner: str,
    repo: str,
    branch: str,
) -> None:
    client, _ = await get_heroku_client(context)
    if not client:
        await safe_edit_or_reply(update, "⚠️ No active Heroku account.")
        return

    status_msg = await update.effective_chat.send_message(
        f"{ego_header('Re-Deploying App', '🔄')}\n"
        f"• <b>App:</b> <code>{h(app_name)}</code>\n"
        f"<code>{progress_bar(45)}</code>\n"
        f"<i>Source: {h(owner)}/{h(repo)}@{h(branch)}</i>\n"
        f"",
        parse_mode=ParseMode.HTML,
    )
    gh_token = await get_github_token(context)
    session = context.application.bot_data.get("http_session")
    gh = GitHubClient(token=gh_token, session=session)

    try:
        tarball_url = await gh.get_tarball_url(owner, repo, branch)
        build = await client.create_build(app_name, tarball_url, version=branch)
        db = get_db(context)
        await db.save_app_source(app_name, canonical_repo_url(owner, repo), branch)
        context.user_data.pop("deploy", None)
    except (HerokuAPIError, GitHubAPIError) as exc:
        await status_msg.edit_text(f"❌ <b>Re-Deploy Failed:</b>\n<code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)
        return

    await log_event(
        context,
        "App Re-Deploy Started",
        [
            f"• <b>App:</b> <code>{h(app_name)}</code>",
            f"• <b>Source:</b> <code>{h(owner)}/{h(repo)}@{h(branch)}</code>",
        ],
        icon="🔄",
    )

    asyncio.create_task(_track_build(context.application, client, status_msg, app_name, build["id"], auto_start=False))


# ── Central Text Input Router + ZERO-COMMAND Natural Assistant Mode ───────────

@auth_required()
async def handle_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not msg or not msg.text:
        return

    raw_text = msg.text.strip()
    state = context.user_data.get("awaiting")
    if state == "global_find":
        context.user_data.pop("awaiting", None)
        from bot.handlers.v5_ops import run_global_find
        await run_global_find(update, context, text)
        return
    if isinstance(state, str) and state.startswith("add_domain:"):
        context.user_data.pop("awaiting", None)
        _, dom_app, dom_tok = state.split(":", 2)
        from bot.handlers.v5_ops import handle_add_domain_text
        await handle_add_domain_text(update, context, dom_app, dom_tok, text)
        return

    # 1. Active wizard/form prompt handling
    if state:
        kind = state.get("type", "")
        if kind == "add_account":
            await process_add_account_input(update, context, raw_text)
        elif kind == "add_repo":
            await process_add_repo_input(update, context, raw_text)
        elif kind == "set_gh_token":
            await process_set_gh_token(update, context, raw_text)
        elif kind == "set_start_photo":
            await process_start_photo_url(update, context, raw_text)
        elif kind == "set_log_group":
            await process_set_log_group(update, context, raw_text)
        elif kind == "add_sudo_ui":
            await process_add_sudo_ui(update, context, raw_text)
        elif kind in ("ai_set_gemini", "ai_set_groq"):
            await process_ai_key_input(update, context, kind, raw_text)
        elif kind == "ai_scan_repo":
            await process_ai_scan_repo(update, context, raw_text)
        elif kind == "ai_clean_env":
            await process_ai_clean_env(update, context, raw_text)
        elif kind == "ai_ask":
            await process_ai_ask(update, context, raw_text)
        elif kind in ("edit_var", "add_var", "bulk_vars"):
            await process_var_text_input(update, context, state, raw_text)
        elif kind in ("rename_app", "set_buildpacks"):
            await process_app_tool_input(update, context, state, raw_text)
        elif kind == "deploy_repo_url":
            context.user_data.pop("awaiting", None)
            await _load_repo_branches(update, context, raw_text)
        elif kind == "deploy_app_name":
            await _accept_app_name(update, context, raw_text)
        elif kind == "deploy_bulk_env":
            try:
                await msg.delete()
            except Exception:
                pass
            parsed = parse_env_text(raw_text)
            if not parsed:
                await update.effective_chat.send_message(
                    "⚠️ No valid <code>KEY=VALUE</code> lines detected. Try again or /cancel.",
                    parse_mode=ParseMode.HTML,
                )
                return
            context.user_data["deploy"]["env"].update(parsed)
            context.user_data.pop("awaiting", None)
            await update.effective_chat.send_message(
                f"✅ Loaded <b>{len(parsed)}</b> config var(s) into deployment queue.",
                parse_mode=ParseMode.HTML,
            )
            await _show_predeploy_config(update, context)
        elif kind == "deploy_guided_var":
            try:
                await msg.delete()
            except Exception:
                pass
            deploy = context.user_data["deploy"]
            deploy["env"][state["key"]] = raw_text.strip()
            deploy["guided_idx"] = deploy.get("guided_idx", 0) + 1
            await _prompt_next_guided_var(update, context)
        return

    # 2. ZERO-COMMAND NATURAL MODE (works in private chat without any /command!)
    if update.effective_chat and update.effective_chat.type != ChatType.PRIVATE:
        return

    low = raw_text.lower()

    # 2a. Instant GitHub Repo URL detection -> smart 1-tap action card!
    gh_match = _GH_URL_IN_TEXT.search(raw_text)
    if gh_match:
        owner = gh_match.group(1)
        repo = gh_match.group(2).removesuffix(".git")
        rt = cb_store.put((owner, repo))
        await msg.reply_text(
            f"{ego_header('GitHub Repo Detected', '🌐')}\n"
            f"• <b>Repo:</b> <code>{h(owner)}/{h(repo)}</code>\n"
            f"Kya karna hai is repo ke saath?\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(f"🚀 {sc('Deploy Now')}", callback_data=f"deploy:urltok:{rt}", api_kwargs={"style": "success"}),
                        InlineKeyboardButton(f"🕵️ {sc('AI Scan Repo')}", callback_data=f"ai:scanurl:{rt}", api_kwargs={"style": "primary"}),
                    ],
                    [InlineKeyboardButton(f"📁 {sc('Save as Preset')}", callback_data=f"deploy:savetok:{rt}")],
                ]
            ),
        )
        return

    # 2b. Zero-latency keyword triggers (instant button panels without AI wait)
    if low in ("menu", "home", "dashboard", "start", "panel"):
        await cmd_start(update, context)
        return
    if low in ("apps", "my apps", "myapps", "my bots", "mybots", "heroku"):
        await show_apps_list(update, context, page=0)
        return
    if low in ("host", "deploy", "host bot", "new bot", "naya bot"):
        await start_host_wizard(update, context)
        return
    if low in ("fleet", "status", "all status", "fleet status"):
        await cb_fleet_status(update, context)
        return
    if low in ("accounts", "account", "heroku account"):
        await accounts_menu(update, context)
        return
    if low in ("repos", "presets", "saved repos"):
        await repos_menu(update, context)
        return
    if low in ("settings", "setting", "config", "logger"):
        await settings_menu(update, context)
        return
    if low in ("ai", "ai studio", "ai setup"):
        await ai_menu(update, context)
        return
    if low in ("help", "guide", "commands"):
        await cmd_help(update, context)
        return
    if low in ("ping", "alive"):
        await cmd_ping(update, context)
        return

    # 2c. Full Natural-Language AI DevOps Commander (like talking to Gemini!)
    await process_ai_ask(update, context, raw_text)


def register(app) -> None:
    app.add_handler(CommandHandler("host", start_host_wizard))
    app.add_handler(CallbackQueryHandler(start_host_wizard, pattern=r"^deploy:start$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_urltok, pattern=r"^deploy:urltok:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_save_urltok_preset, pattern=r"^deploy:savetok:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_custom, pattern=r"^deploy:custom$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_preset, pattern=r"^deploy:preset:\d+$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_branch, pattern=r"^deploy:branch:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_autoname, pattern=r"^deploy:autoname$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_region, pattern=r"^deploy:reg:(us|eu)$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_togglestack, pattern=r"^deploy:togglestack$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_toggleauto, pattern=r"^deploy:toggleauto$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_env_bulk, pattern=r"^deploy:env_bulk$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_env_guided, pattern=r"^deploy:env_guided$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_guided_action, pattern=r"^deploy:(g_default|g_skip)$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_back_cfg, pattern=r"^deploy:back_cfg$"))
    app.add_handler(CallbackQueryHandler(cb_deploy_launch, pattern=r"^deploy:launch$"))
    app.add_handler(CallbackQueryHandler(cb_redeploy_menu, pattern=r"^redeploy:menu:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_redeploy_quick, pattern=r"^redeploy:quick:[^:]+$"))

    # Unified text input + Zero-Command Natural Chat handler
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_input))
