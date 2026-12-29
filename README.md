# EGO Heroku Commander AI (v3.5 — Zero-Command + EGO UI Edition)

Powered by **𓆩 Eɢᴏ Nᴇᴛᴡᴏʀᴋꜱ 𓆪** (`@EGOxNETWORKs`) • Developer: `@EGOxCORE`

A modern, 100% async AI-powered Telegram bot for managing multiple Heroku accounts and hosting bots in 1 click—built to work **with `/commands`, without `/commands` (natural Hinglish/English chat), and 100% via animated inline buttons**.

## Telegram Bot API 9.4 Colored Buttons
- Official native **Green (`success`)**, **Blue (`primary`)**, and **Red (`danger`)** inline buttons applied semantically across all screens (100% free, no Premium required).

## What's New in v5.0.0 (Ultra DevOps AI Edition)
- **24x7 Auto-Heal Watchdog & Auto-Restart Timers:** Monitors guarded apps, auto-restarts crashed dynos with AI Crash Doctor alerts in your Logger Group, and supports 6h/12h/24h RAM-refresh timers.
- **1-Click Account-to-Account Bot Migration & JSON Backup:** Clone Config Vars, Buildpacks, Stack/Region, and trigger GitHub build onto another Heroku account in 1 tap, or export a `.json` backup.
- **Voice Command AI Mode:** Send Telegram Voice Notes in Hinglish/Hindi/English (powered by Groq Whisper `whisper-large-v3-turbo` with Gemini Audio fallback).
- **Live Log Filter & `.txt` Export:** Toggle `Errors Only` (`Traceback`/`H10`/`R14`), live-refresh logs, or download 500-line `.txt` files.
- **One-Tap Fleet Update (`Update All Repos`) & Heroku Add-ons Manager:** Pull latest GitHub commits across all linked bots in 1 tap and manage Postgres/Redis/Papertrail/Scheduler add-ons.

## What's New in v3.5

- **✨ Zero-Command Natural Chat Mode**: Talk to the bot directly in Private Chat without typing `/` commands (e.g., `"mera music bot restart kar de"`, `"sabhi apps ka status bata"`, `"olivia-bot crash kyu ho raha hai check kar"`).
- **🌐 Instant GitHub URL Detection**: Simply paste any GitHub repo link in chat—get an instant **Deploy Now | AI Scan Repo | Save as Preset** button card!
- **🎨 Signature EGO NETWORKS UI + Smooth Animations**: Selective Mathematical Bold Serif headings (`𓆩 𝐄𝐆𝐎 𝐇𝐄𝐑𝐎𝐊𝐔 𝐀𝐈 𓆪`), Small-Caps inline buttons, clean readable body text, animated boot splash, animated AI progress frames, and live build progress bars (`[████████▱▱] 80%`).
- **🤖 Verified 2026 Dual-Engine AI**: Google Gemini (`gemini-2.5-flash`) primary + Groq (`openai/gpt-oss-120b` → `openai/gpt-oss-20b` cascade) auto-fallback.
- **Strict Brand Links**: Updates/Support → `https://t.me/EGOxNETWORKs` • Developer → `https://t.me/EGOxCORE`.

## Full Feature Suite

- **AI DevOps Studio (`/ai`)**: AI Crash & Log Doctor, AI Repo Scanner, AI `.env` Cleaner, Natural-Language Commander (`/ask`), and 1-tap AI Engine Test.
- **1-Click Bot Hoster (`/host`)**: Public & Private GitHub repos (`/setgh`), auto branch & `app.json`/container detection, Bulk `.env` paste, Guided Vars, Live Build Progress Bar, Auto-Start Dyno, and 1-Tap Quick Re-Deploy.
- **App & Fleet Control (`/apps` & `/fleet`)**: Live Fleet Status + Restart All Running, Dynamic Dyno Scaling, Masked Config Vars + Reveal + Clone Vars + `.env` Export, Live Logs, Buildpacks, and Release Rollback.
- **Multi-Account, Banner & Logger (`/accounts` & `/settings`)**: Multi-account switcher, custom `/start` photo (`/setpic`), Telegram Logger Group (`LOG_GROUP_ID` / `/setlog`) with startup online card & security alerts, and Owner-only Sudo Access Manager.

## Quick Setup

```bash
git clone <your-repo-url>
cd EGO-HEROKU-MANAGER
pip install -r requirements.txt
cp .env.example .env
# Set BOT_TOKEN, OWNER_ID (and optional LOG_GROUP_ID, GEMINI_API_KEY, GROQ_API_KEY)
python3 -m bot
```
