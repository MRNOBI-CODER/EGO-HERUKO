from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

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
from bot.heroku_api import HerokuAPIError
from bot.logger import log_event
from bot.ui import animate_status, cb_store, ego_footer, ego_header, h, mask_secret, sc


# ── AI Studio Main Menu (/ai) ─────────────────────────────────────────────────

@auth_required()
async def ai_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()

    ai = await get_ai_engine(context)
    gem_status = f"🟢 {mask_secret(ai.gemini_key, 4)} (<code>{h(ai.gemini_model)}</code>)" if ai.gemini_key else "⚪ Not set"
    grq_status = f"🟢 {mask_secret(ai.groq_key, 4)} (<code>{h(ai.groq_model)}</code>)" if ai.groq_key else "⚪ Not set"

    text = (
        f"{ego_header('AI DevOps Studio', '🤖')}\n"
        f"<i>Dual-Engine AI (Gemini + Groq Cascade)</i>\n"
        f"• <b>Gemini:</b> {gem_status}\n"
        f"• <b>Groq:</b> {grq_status}\n"
        f""
        f"• <b>💬 AI Commander:</b> Chat normally without /commands\n"
        f"• <b>🧠 Crash Doctor:</b> Auto-fix app &amp; build errors\n"
        f"• <b>🕵️ Repo Scanner:</b> Scan any repo for stack &amp; .env\n"
        f"• <b>🧹 .env Cleaner:</b> Fix messy config snippets\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )

    rows = [
        [
            InlineKeyboardButton(f"💬 {sc('AI Commander')}", callback_data="ai:ask_prompt", api_kwargs={"style": "primary"}),
            InlineKeyboardButton(f"🕵️ {sc('Scan Repo')}", callback_data="ai:scan_prompt", api_kwargs={"style": "primary"}),
        ],
        [
            InlineKeyboardButton(f"🧹 {sc('.env Cleaner')}", callback_data="ai:clean_prompt"),
            InlineKeyboardButton(f"🧪 {sc('Test AI')}", callback_data="ai:test", api_kwargs={"style": "success"}),
        ],
        [
            InlineKeyboardButton(f"🔑 {sc('Set Gemini Key')}", callback_data="ai:set_gemini"),
            InlineKeyboardButton(f"⚡ {sc('Set Groq Key')}", callback_data="ai:set_groq"),
        ],
    ]
    if ai.is_configured:
        rows.append([InlineKeyboardButton(f"🗑 {sc('Clear Saved AI Keys')}", callback_data="ai:clear", api_kwargs={"style": "danger"})])
    rows.append([InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home")])

    await safe_edit_or_reply(update, text, reply_markup=InlineKeyboardMarkup(rows))


# ── AI Key Setup & Test ───────────────────────────────────────────────────────

@auth_required()
async def cb_ai_set_key(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    provider = update.callback_query.data.split(":")[1]
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": f"ai_{provider}"}
    name = "Google Gemini" if provider == "set_gemini" else "Groq"
    hint = "aistudio.google.com/apikey" if provider == "set_gemini" else "console.groq.com/keys"
    await safe_edit_or_reply(
        update,
        f"{ego_header(f'Set {name} Key', '🔑')}\n"
        f"Send your <b>{name} API Key</b> (free at <code>{hint}</code>).\n"
        f"<i>Message auto-deletes for security. Send /cancel to abort.</i>\n"
        f"",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('Back')}", callback_data="ai:menu")]]),
    )


@auth_required()
async def cb_ai_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = get_db(context)
    await db.set_setting("gemini_api_key", "__NONE__")
    await db.set_setting("groq_api_key", "__NONE__")
    await update.callback_query.answer("🗑 Cleared AI API keys.")
    await ai_menu(update, context)


@auth_required()
async def cb_ai_test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ai = await get_ai_engine(context)
    if not ai.is_configured:
        await update.callback_query.answer("⚠️ Set a Gemini or Groq API key first!", show_alert=True)
        return
    await update.callback_query.answer("🧪 Testing AI engine...")
    status = await update.effective_chat.send_message("🧪 Connecting to AI engine...")
    await animate_status(status, "AI Engine Test", [(45, "Pinging provider..."), (85, "Verifying response...")], delay=0.35)
    try:
        reply, provider = await ai.complete(
            "Reply in 1 short energetic sentence confirming EGO AI DevOps engine is online.",
            "Status check",
        )
        await status.edit_text(
            f"{ego_header('AI Engine Online', '✅')}\n"
            f"• <b>Provider:</b> <code>{h(provider)}</code>\n"
            f"• <b>Reply:</b> {h(reply[:250])}\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except AIError as exc:
        await status.edit_text(f"❌ <b>AI Test Failed:</b>\n<code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)


async def process_ai_key_input(update: Update, context: ContextTypes.DEFAULT_TYPE, provider: str, raw_text: str) -> None:
    try:
        await update.effective_message.delete()
    except Exception:
        pass
    key = raw_text.strip()
    if len(key) < 10:
        await update.effective_chat.send_message("⚠️ That does not look like a valid API key. Try again or /cancel.")
        return

    db = get_db(context)
    setting_key = "gemini_api_key" if provider == "ai_set_gemini" else "groq_api_key"
    label = "Gemini" if provider == "ai_set_gemini" else "Groq"
    await db.set_setting(setting_key, key)
    context.user_data.pop("awaiting", None)

    await update.effective_chat.send_message(
        f"✅ <b>{label} API Key Saved!</b> (<code>{mask_secret(key, 4)}</code>)",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🧪 {sc('Test AI')}", callback_data="ai:test", api_kwargs={"style": "success"}),
                    InlineKeyboardButton(f"🤖 {sc('AI Studio')}", callback_data="ai:menu", api_kwargs={"style": "primary"}),
                ]
            ]
        ),
    )


# ── 🧠 AI Crash & Log Doctor ──────────────────────────────────────────────────

@auth_required()
async def cb_ai_diagnose(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app_tok = update.callback_query.data.split(":")[2]
    app_name = cb_store.get(app_tok)
    if not app_name:
        await update.callback_query.answer("⚠️ Session expired.", show_alert=True)
        return
    await update.callback_query.answer("🧠 AI analyzing logs...")
    await run_ai_diagnose(update, context, app_name)


async def run_ai_diagnose(update: Update, context: ContextTypes.DEFAULT_TYPE, app_name: str) -> None:
    ai = await get_ai_engine(context)
    if not ai.is_configured:
        await update.effective_chat.send_message(
            "⚠️ <b>AI not configured.</b> Add a Gemini or Groq key via AI Studio first.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🤖 {sc('Setup AI')}", callback_data="ai:menu", api_kwargs={"style": "primary"})]]),
        )
        return

    client, _ = await get_heroku_client(context)
    if not client:
        await update.effective_chat.send_message("⚠️ No active Heroku account.")
        return

    status_msg = await update.effective_chat.send_message("🧠 Initializing AI Crash Doctor...")
    await animate_status(
        status_msg,
        "AI Crash Doctor",
        [
            (30, f"Fetching live logs for {app_name}..."),
            (70, "Inspecting dyno formation & config keys..."),
        ],
        delay=0.35,
    )

    try:
        logs = await client.get_logs(app_name, lines=140)
        formation = await client.list_formation(app_name)
        env_vars = await client.get_config_vars(app_name)
        form_str = ", ".join(f"{f.get('type')}={f.get('quantity')}x({f.get('size')})" for f in formation) or "none"

        if not logs.strip():
            builds = await client.list_builds(app_name)
            if builds and builds[0].get("output_stream_url"):
                logs = f"[BUILD LOG - {builds[0].get('status')}]\n" + await client.fetch_text_url(
                    builds[0]["output_stream_url"], max_chars=12000
                )

        if not logs.strip():
            await status_msg.edit_text(
                f"ℹ️ No runtime or build logs found for <code>{h(app_name)}</code> to diagnose yet.",
                parse_mode=ParseMode.HTML,
            )
            return

        analysis, provider = await ai.diagnose_logs(app_name, logs, sorted(env_vars.keys()), form_str)
    except (HerokuAPIError, AIError) as exc:
        await status_msg.edit_text(f"❌ <b>Diagnosis Error:</b>\n<code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)
        return

    app_tok = cb_store.put(app_name)
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"🔐 {sc('Config Vars')}", callback_data=f"cv:list:{app_tok}:0", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"⚡ {sc('Dynos & Scale')}", callback_data=f"dyno:menu:{app_tok}", api_kwargs={"style": "primary"}),
            ],
            [
                InlineKeyboardButton(f"🔄 {sc('Re-Deploy')}", callback_data=f"redeploy:menu:{app_tok}", api_kwargs={"style": "primary"}),
                InlineKeyboardButton(f"📦 {sc('App Panel')}", callback_data=f"app:view:{app_tok}"),
            ],
        ]
    )
    await status_msg.edit_text(
        f"{ego_header('AI Crash Doctor', '🧠')}\n"
        f"• <b>App:</b> <code>{h(app_name)}</code>  •  <i>{h(provider)}</i>\n\n"
        f"{h(analysis[:3200])}\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
        disable_web_page_preview=True,
    )


# ── 🕵️ AI Repo Scanner ────────────────────────────────────────────────────────

@auth_required()
async def cb_ai_scan_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "ai_scan_repo"}
    await safe_edit_or_reply(
        update,
        f"{ego_header('AI Repo Scanner', '🕵️')}\n"
        f"Send any GitHub repo URL (or <code>owner/repo</code>).\n"
        f"AI inspects <code>app.json</code>, <code>Procfile</code>, <code>Dockerfile</code>, <code>config.py</code> &amp; <code>README</code>.\n"
        f"<i>Send /cancel to abort.</i>\n"
        f"",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('AI Studio')}", callback_data="ai:menu", api_kwargs={"style": "primary"})]]),
    )


@auth_required()
async def cb_ai_scan_deploy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deploy = context.user_data.get("deploy")
    if not deploy or not deploy.get("owner") or not deploy.get("repo"):
        await update.callback_query.answer("⚠️ No active deploy repo.", show_alert=True)
        return
    await update.callback_query.answer("🕵️ Scanning repository with AI...")
    await _run_repo_scan(update, context, deploy["owner"], deploy["repo"], deploy.get("branch", ""))


@auth_required()
async def cb_ai_scan_url_tok(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tok = update.callback_query.data.split(":")[2]
    pair = cb_store.get(tok)
    if not pair:
        await update.callback_query.answer("⚠️ Link expired.", show_alert=True)
        return
    owner, repo = pair
    await update.callback_query.answer("🕵️ Scanning repository...")
    await _run_repo_scan(update, context, owner, repo, "")


async def process_ai_scan_repo(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    try:
        owner, repo = parse_repo_url(raw_text)
    except ValueError as exc:
        await update.effective_message.reply_text(f"⚠️ {h(str(exc))}", parse_mode=ParseMode.HTML)
        return
    context.user_data.pop("awaiting", None)
    await _run_repo_scan(update, context, owner, repo, "")


async def _run_repo_scan(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    owner: str,
    repo: str,
    branch: str,
) -> None:
    ai = await get_ai_engine(context)
    if not ai.is_configured:
        await update.effective_chat.send_message(
            "⚠️ <b>AI not configured.</b> Set a Gemini or Groq key via AI Studio first.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🤖 {sc('Setup AI')}", callback_data="ai:menu", api_kwargs={"style": "primary"})]]),
        )
        return

    status_msg = await update.effective_chat.send_message("🕵️ Launching AI Repo Scanner...")
    await animate_status(
        status_msg,
        "AI Repo Scanner",
        [
            (35, f"Reading {owner}/{repo} manifests..."),
            (75, "Extracting stack & required env vars..."),
        ],
        delay=0.35,
    )

    gh_token = await get_github_token(context)
    session = context.application.bot_data.get("http_session")
    gh = GitHubClient(token=gh_token, session=session)

    try:
        if not branch:
            info = await gh.get_repo_info(owner, repo)
            branch = info.get("default_branch") or "main"
        snapshot = await gh.collect_repo_snapshot(owner, repo, branch)
        if not snapshot:
            await status_msg.edit_text("⚠️ Could not read any config/manifest files from that repository.")
            return
        report, provider = await ai.scan_repo(owner, repo, branch, snapshot)
    except (GitHubAPIError, AIError) as exc:
        await status_msg.edit_text(f"❌ <b>Scan Error:</b>\n<code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)
        return

    files_used = ", ".join(snapshot.keys())
    rt = cb_store.put((owner, repo))
    await status_msg.edit_text(
        f"{ego_header('AI Repo Analysis', '🕵️')}\n"
        f"• <b>Repo:</b> <code>{h(owner)}/{h(repo)}@{h(branch)}</code>\n"
        f"• <b>Scanned:</b> <i>{h(files_used)}</i> • <i>{h(provider)}</i>\n\n"
        f"{h(report[:3100])}\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🚀 {sc('Deploy This Repo')}", callback_data=f"deploy:urltok:{rt}", api_kwargs={"style": "success"}),
                    InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home"),
                ]
            ]
        ),
    )


# ── 🧹 AI .env Cleaner ────────────────────────────────────────────────────────

@auth_required()
async def cb_ai_clean_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "ai_clean_env"}
    await safe_edit_or_reply(
        update,
        f"{ego_header('AI .env Cleaner', '🧹')}\n"
        f"Paste any messy notes or broken config lines.\n"
        f"AI outputs a clean <code>KEY=VALUE</code> block for Bulk Import.\n"
        f"<i>Message auto-deletes for security. Send /cancel to abort.</i>\n"
        f"",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('AI Studio')}", callback_data="ai:menu", api_kwargs={"style": "primary"})]]),
    )


async def process_ai_clean_env(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    try:
        await update.effective_message.delete()
    except Exception:
        pass
    ai = await get_ai_engine(context)
    if not ai.is_configured:
        await update.effective_chat.send_message("⚠️ Set a Gemini or Groq API key via /ai first.")
        return

    status = await update.effective_chat.send_message("🧹 Cleaning environment variables with AI...")
    try:
        cleaned, provider = await ai.clean_env_snippet(raw_text)
    except AIError as exc:
        await status.edit_text(f"❌ <b>AI Error:</b> <code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)
        return

    context.user_data.pop("awaiting", None)
    await status.edit_text(
        f"{ego_header('Clean .env Block', '✅')}\n"
        f"• <i>Engine: {h(provider)}</i>\n\n"
        f"<pre>{h(cleaned[:3300])}</pre>\n"
        f"Copy &amp; paste this directly into <b>⚡ Bulk .env</b>!",
        parse_mode=ParseMode.HTML,
    )


# ── 💬 AI Natural-Language DevOps Commander (/ask + Zero-Command Mode) ────────

@auth_required()
async def cb_ai_ask_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    context.user_data["awaiting"] = {"type": "ai_ask"}
    await safe_edit_or_reply(
        update,
        f"{ego_header('AI DevOps Commander', '💬')}\n"
        f"Type anything in Hinglish or English — even without commands!\n"
        f"• <i>\"Sabhi apps ka live status bata\"</i>\n"
        f"• <i>\"Mera music bot restart kar de\"</i>\n"
        f"• <i>\"olivia-bot ke logs check karke crash fix bata\"</i>\n"
        f"• <i>\"Naya bot host karna hai\"</i>\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬅️ {sc('AI Studio')}", callback_data="ai:menu", api_kwargs={"style": "primary"})]]),
    )


@auth_required()
async def cmd_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    prompt = " ".join(context.args).strip()
    if not prompt:
        context.user_data["awaiting"] = {"type": "ai_ask"}
        await update.effective_message.reply_text(
            "💬 Send your Heroku command in Hinglish or English (or /cancel).\n"
            "Example: <code>sabhi apps ka status bata</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await process_ai_ask(update, context, prompt)


async def process_ai_ask(update: Update, context: ContextTypes.DEFAULT_TYPE, prompt: str) -> None:
    context.user_data.pop("awaiting", None)
    ai = await get_ai_engine(context)
    if not ai.is_configured:
        await update.effective_chat.send_message(
            f"{ego_header('AI Setup Required', '🤖')}\n"
            f"Zero-command AI chat ke liye pehle <b>Gemini</b> ya <b>Groq</b> API key set karo.\n"
            f"Tab tak neeche buttons se sab control kar sakte ho!\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(f"🤖 {sc('Setup AI Keys')}", callback_data="ai:menu", api_kwargs={"style": "primary"}),
                        InlineKeyboardButton(f"🏠 {sc('Dashboard')}", callback_data="ui:home"),
                    ]
                ]
            ),
        )
        return

    client, _ = await get_heroku_client(context)
    app_names: list[str] = []
    if client:
        try:
            app_names = [a["name"] for a in await client.list_apps()]
        except HerokuAPIError:
            pass

    thinking = await update.effective_chat.send_message(
        f"{ego_header('EGO AI Thinking', '◈')}\n<code>[███▱▱▱▱▱▱▱] 30%</code>\n<i>Understanding your request...</i>",
        parse_mode=ParseMode.HTML,
    )
    try:
        intent, provider = await ai.parse_devops_command(prompt, app_names)
    except AIError as exc:
        await thinking.edit_text(f"❌ <b>AI Error:</b> <code>{h(str(exc))}</code>", parse_mode=ParseMode.HTML)
        return

    action = str(intent.get("action") or "chat_reply")
    target = str(intent.get("app_name") or "").strip()
    reply_txt = str(intent.get("reply") or "").strip()

    # Quick navigation buttons for zero-command requests
    nav_map = {
        "dashboard": (f"🏠 {sc('Open Dashboard')}", "ui:home"),
        "host_bot": (f"🚀 {sc('Open Host Wizard')}", "deploy:start"),
        "list_apps": (f"📦 {sc('Open My Apps')}", "apps:list:0"),
        "fleet_status": (f"📊 {sc('Live Fleet Status')}", "apps:fleet"),
        "open_accounts": (f"👤 {sc('Open Accounts')}", "acc:menu"),
        "open_repos": (f"📁 {sc('Saved Repos')}", "repo:menu"),
        "open_settings": (f"🎨 {sc('Open Settings')}", "set:menu"),
        "open_ai": (f"🤖 {sc('Open AI Studio')}", "ai:menu"),
        "open_watchdog": (f"🛡 {sc('Open Watchdog')}", "wd:fleet"),
        "update_all": (f"🚀 {sc('Update All Repos')}", "apps:update_all"),
    }
    if action in nav_map:
        btn_label, btn_cb = nav_map[action]
        await thinking.edit_text(
            f"{ego_header('EGO AI Assistant', '🤖')}\n"
            f"• <i>{h(provider)}</i>\n\n"
            f"{h(reply_txt or 'Opening requested panel:')}\n"
            f"{ego_footer(config.updates_url, config.developer_url)}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(btn_label, callback_data=btn_cb)]]),
        )
        return

    if target and target in app_names:
        app_tok = cb_store.put(target)
        if action == "diagnose_app":
            await thinking.delete()
            await run_ai_diagnose(update, context, target)
            return
        if action == "app_info":
            await thinking.edit_text(
                f"{ego_header('App Matched', '🚀')}\n"
                f"• <b>App:</b> <code>{h(target)}</code>\n"
                f"{h(reply_txt)}\n"
                f"{ego_footer(config.updates_url, config.developer_url)}",
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"📦 Open {target}", callback_data=f"app:view:{app_tok}")]]),
            )
            return
        if action == "view_logs":
            await thinking.edit_text(
                f"{ego_header('Logs Ready', '📄')}\n"
                f"• <b>App:</b> <code>{h(target)}</code>\n"
                f"{h(reply_txt or 'Tap below to pull live logs:')}\n"
                f"{ego_footer(config.updates_url, config.developer_url)}",
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(f"📄 {sc('Fetch Logs')}", callback_data=f"app:logs:{app_tok}"),
                            InlineKeyboardButton(f"🧠 {sc('AI Diagnose')}", callback_data=f"ai:diagnose:{app_tok}", api_kwargs={"style": "primary"}),
                        ]
                    ]
                ),
            )
            return
        if action in ("restart_app", "dyno_on", "dyno_off"):
            et = cb_store.put((action, target))
            label_map = {
                "restart_app": f"🔁 Confirm Restart {target}",
                "dyno_on": f"▶️ Confirm Start {target}",
                "dyno_off": f"⏹ Confirm Stop {target}",
            }
            await thinking.edit_text(
                f"{ego_header('Confirm AI Action', '⚡')}\n"
                f"• <b>App:</b> <code>{h(target)}</code>\n"
                f"• <b>Action:</b> <code>{h(action)}</code>\n"
                f"{h(reply_txt)}\n"
                f"{ego_footer(config.updates_url, config.developer_url)}",
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton(label_map[action], callback_data=f"ai:exec:{et}")],
                        [InlineKeyboardButton(f"✖️ {sc('Cancel')}", callback_data="ui:close")],
                    ]
                ),
            )
            return

    await thinking.edit_text(
        f"{ego_header('EGO AI Assistant', '🤖')}\n"
        f"• <i>{h(provider)}</i>\n\n"
        f"{h(reply_txt or 'Done.')}\n"
        f"{ego_footer(config.updates_url, config.developer_url)}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(f"🚀 {sc('Host Bot')}", callback_data="deploy:start"),
                    InlineKeyboardButton(f"📦 {sc('My Apps')}", callback_data="apps:list:0", api_kwargs={"style": "primary"}),
                    InlineKeyboardButton(f"🏠 {sc('Menu')}", callback_data="ui:home"),
                ]
            ]
        ),
    )


@auth_required()
async def cb_ai_exec(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    et = update.callback_query.data.split(":")[2]
    pair = cb_store.get(et)
    if not pair:
        await update.callback_query.answer("⚠️ Action expired.", show_alert=True)
        return
    action, app_name = pair
    client, _ = await get_heroku_client(context)
    if not client:
        await update.callback_query.answer("⚠️ No active Heroku account.", show_alert=True)
        return

    try:
        if action == "restart_app":
            await client.restart_dynos(app_name)
            msg = f"🔁 Restarted all dynos on <code>{h(app_name)}</code>!"
        else:
            formation = await client.list_formation(app_name)
            if not formation:
                await update.callback_query.answer("⚠️ App has no dynos in formation.", show_alert=True)
                return
            target = next((f for f in formation if f.get("type") == "worker"), formation[0])
            qty = 1 if action == "dyno_on" else 0
            await client.update_formation(app_name, target["type"], quantity=qty)
            msg = f"⚡ Scaled <code>{h(app_name)}</code> (<code>{h(target['type'])}</code>) → <b>{qty}x</b>!"

        await update.callback_query.answer("✅ Executed!")
        await log_event(
            context,
            "AI Commander Action Executed",
            [f"• <b>App:</b> <code>{h(app_name)}</code>", f"• <b>Action:</b> <code>{h(action)}</code>"],
            icon="🤖",
        )
        app_tok = cb_store.put(app_name)
        await safe_edit_or_reply(
            update,
            f"✅ {msg}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"📦 {sc('App Panel')}", callback_data=f"app:view:{app_tok}")]]),
        )
    except HerokuAPIError as exc:
        await update.callback_query.answer(f"❌ {exc.message[:160]}", show_alert=True)


def register(app) -> None:
    app.add_handler(CommandHandler(["ai", "aistudio"], ai_menu))
    app.add_handler(CommandHandler("ask", cmd_ask))

    app.add_handler(CallbackQueryHandler(ai_menu, pattern=r"^ai:menu$"))
    app.add_handler(CallbackQueryHandler(cb_ai_set_key, pattern=r"^ai:(set_gemini|set_groq)$"))
    app.add_handler(CallbackQueryHandler(cb_ai_clear, pattern=r"^ai:clear$"))
    app.add_handler(CallbackQueryHandler(cb_ai_test, pattern=r"^ai:test$"))
    app.add_handler(CallbackQueryHandler(cb_ai_diagnose, pattern=r"^ai:diagnose:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_ai_scan_prompt, pattern=r"^ai:scan_prompt$"))
    app.add_handler(CallbackQueryHandler(cb_ai_scan_deploy, pattern=r"^ai:scan_deploy$"))
    app.add_handler(CallbackQueryHandler(cb_ai_scan_url_tok, pattern=r"^ai:scanurl:[^:]+$"))
    app.add_handler(CallbackQueryHandler(cb_ai_clean_prompt, pattern=r"^ai:clean_prompt$"))
    app.add_handler(CallbackQueryHandler(cb_ai_ask_prompt, pattern=r"^ai:ask_prompt$"))
    app.add_handler(CallbackQueryHandler(cb_ai_exec, pattern=r"^ai:exec:[^:]+$"))
