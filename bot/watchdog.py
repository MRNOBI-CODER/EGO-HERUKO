from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from telegram.constants import ParseMode
from telegram.ext import Application

from bot.ai_engine import AIEngine
from bot.config import config
from bot.database import Database
from bot.github_api import GitHubAPIError, GitHubClient, parse_repo_url
from bot.heroku_api import HerokuAPIError, HerokuClient
from bot.logger import get_log_group_id
from bot.ui import ego_footer, ego_header, h, sc

logger = logging.getLogger("ego_heroku_ai.watchdog")

CRASH_ALERT_COOLDOWN_SEC = 600  # 10 min cooldown between auto-heal alerts per app


async def _send_watchdog_alert(application: Application, text: str) -> None:
    target_id = await get_log_group_id(application)
    if not target_id:
        target_id = config.owner_id
    if not target_id:
        return
    try:
        await application.bot.send_message(
            chat_id=target_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except Exception as exc:
        logger.debug("Watchdog alert send skipped: %s", exc)


async def _build_ai_for_app(application: Application, db: Database) -> AIEngine:
    gemini_key = (await db.get_setting("gemini_api_key", "")).strip() or config.default_gemini_key
    groq_key = (await db.get_setting("groq_api_key", "")).strip() or config.default_groq_key
    return AIEngine(
        gemini_key=gemini_key,
        groq_key=groq_key,
        gemini_model=config.gemini_model,
        groq_model=config.groq_model,
        groq_fallback_model=config.groq_fallback_model,
        session=application.bot_data.get("http_session"),
    )


async def _check_rule(application: Application, db: Database, rule: dict[str, Any]) -> None:
    app_name = rule["app_name"]
    account = await db.get_account(int(rule["account_id"]))
    if not account:
        return

    client = HerokuClient(account["api_key"], session=application.bot_data.get("http_session"))
    now = time.time()

    # 1. Auto-Heal Crash Guard
    if int(rule.get("auto_heal") or 0) == 1:
        try:
            dynos = await client.list_dynos(app_name)
        except HerokuAPIError as exc:
            if exc.status == 404:
                await db.delete_watchdog(app_name)
            return

        crashed = [d for d in dynos if str(d.get("state", "")).lower() == "crashed"]
        if crashed:
            try:
                await client.restart_dynos(app_name)
            except HerokuAPIError as exc:
                logger.warning("Watchdog failed to restart %s: %s", app_name, exc.message)
                return

            await db.update_watchdog_timestamps(app_name, last_restart_ts=now)

            if (now - float(rule.get("last_alert_ts") or 0)) >= CRASH_ALERT_COOLDOWN_SEC:
                await db.update_watchdog_timestamps(app_name, last_alert_ts=now)
                ai_note = ""
                try:
                    logs = await client.get_logs(app_name, lines=80)
                    ai = await _build_ai_for_app(application, db)
                    if ai.is_configured and logs.strip():
                        diag, provider = await ai.diagnose_logs(app_name, logs)
                        ai_note = f"\n• <b>{sc('AI Crash Doctor')} ({h(provider)}):</b>\n{h(diag[:900])}"
                except Exception:
                    pass

                names = ", ".join(f"<code>{h(d.get('name', 'dyno'))}</code>" for d in crashed[:4])
                text = (
                    f"{ego_header('Auto-Heal Watchdog', '🛡')}\n"
                    f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code> ({h(account['label'])})\n"
                    f"• <b>{sc('Crashed Dynos')}:</b> {names}\n"
                    f"• <b>{sc('Action')}:</b> 🟢 Auto-restarted successfully!{ai_note}\n"
                    f"{ego_footer(config.updates_url, config.developer_url)}"
                )
                await _send_watchdog_alert(application, text[:4000])
            return

    # 2. Scheduled Auto-Restart Timer (RAM refresh)
    interval_h = int(rule.get("interval_hours") or 0)
    if interval_h > 0:
        last_ts = float(rule.get("last_restart_ts") or 0)
        if last_ts == 0:
            await db.update_watchdog_timestamps(app_name, last_restart_ts=now)
            return
        if (now - last_ts) >= interval_h * 3600:
            try:
                await client.restart_dynos(app_name)
                await db.update_watchdog_timestamps(app_name, last_restart_ts=now)
                text = (
                    f"{ego_header('Scheduled Auto-Restart', '⏰')}\n"
                    f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code> ({h(account['label'])})\n"
                    f"• <b>{sc('Schedule')}:</b> Every <code>{interval_h}h</code>\n"
                    f"• <b>{sc('Status')}:</b> 🟢 Dynos refreshed cleanly\n"
                    f"{ego_footer(config.updates_url, config.developer_url)}"
                )
                await _send_watchdog_alert(application, text)
            except HerokuAPIError as exc:
                logger.warning("Scheduled restart failed for %s: %s", app_name, exc.message)


async def _check_autodeploy(application: Application, db: Database, rule: dict[str, Any]) -> None:
    """Poll GitHub branch for a new commit SHA and trigger Heroku build automatically."""
    app_name = rule["app_name"]
    account = await db.get_account(int(rule["account_id"]))
    if not account:
        return

    gh_token = (await db.get_setting("github_token", "")).strip() or config.default_github_token
    session = application.bot_data.get("http_session")
    gh = GitHubClient(token=gh_token, session=session)

    try:
        owner, repo = parse_repo_url(rule["repo_url"])
        latest = await gh.get_latest_commit(owner, repo, rule["branch"])
    except (GitHubAPIError, ValueError) as exc:
        logger.debug("Auto-Deploy GitHub check skipped (%s): %s", app_name, exc)
        return

    sha = latest["sha"]
    if not sha:
        return

    old_sha = str(rule.get("last_sha") or "")
    if not old_sha:
        await db.update_autodeploy_sha(app_name, sha)
        return

    if sha == old_sha:
        return

    # New commit detected! Trigger Heroku build
    client = HerokuClient(account["api_key"], session=session)
    try:
        tarball = await gh.get_tarball_url(owner, repo, rule["branch"])
        await client.create_build(app_name, tarball, version=f"ci-{sha[:7]}")
        await db.update_autodeploy_sha(app_name, sha)
    except (HerokuAPIError, GitHubAPIError) as exc:
        logger.warning("Auto-Deploy build failed for %s: %s", app_name, exc)
        return

    text = (
        f"{ego_header('GitHub Auto-Deploy', '🔄')}\n"
        f"• <b>{sc('App')}:</b> <code>{h(app_name)}</code> ({h(account['label'])})\n"
        f"• <b>{sc('Repo')}:</b> <code>{h(owner)}/{h(repo)}@{h(rule['branch'])}</code>\n"
        f"• <b>{sc('Commit')}:</b> <code>{h(sha[:7])}</code> by {h(latest['author'])}\n"
        f"• <b>{sc('Message')}:</b> <i>{h(latest['message'])}</i>\n"
        f"• <b>{sc('Status')}:</b> 🚀 Fresh Heroku build triggered!\n"
        f"{ego_footer(config.updates_url, config.developer_url)}"
    )
    await _send_watchdog_alert(application, text[:4000])


async def watchdog_loop(application: Application) -> None:
    """Background 24x7 Auto-Heal Watchdog, Scheduled Auto-Restart, and GitHub Auto-Deploy loop."""
    logger.info("Watchdog + Auto-Deploy loop started (interval=%ss)", config.watchdog_interval_sec)
    try:
        await asyncio.sleep(15)
        while True:
            db: Database | None = application.bot_data.get("db")
            if db:
                try:
                    for rule in await db.list_watchdogs():
                        try:
                            await _check_rule(application, db, rule)
                        except Exception as exc:
                            logger.debug("Watchdog rule error (%s): %s", rule.get("app_name"), exc)

                    for ad_rule in await db.list_autodeploys():
                        try:
                            await _check_autodeploy(application, db, ad_rule)
                        except Exception as exc:
                            logger.debug("Auto-Deploy error (%s): %s", ad_rule.get("app_name"), exc)
                except Exception as exc:
                    logger.debug("Watchdog DB poll error: %s", exc)
            await asyncio.sleep(config.watchdog_interval_sec)
    except asyncio.CancelledError:
        logger.info("Watchdog loop stopped.")
        raise
