from __future__ import annotations

import os
from dataclasses import dataclass, field
from dotenv import load_dotenv

load_dotenv()


def _parse_int_set(raw: str) -> set[int]:
    result: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            result.add(int(part))
    return result


@dataclass
class Config:
    bot_token: str = ""
    owner_id: int = 0
    sudo_users: set[int] = field(default_factory=set)
    default_heroku_key: str = ""
    default_github_token: str = ""
    default_start_photo: str = ""
    default_log_group_id: int = 0
    default_log_photo: str = ""
    default_gemini_key: str = ""
    default_groq_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    groq_model: str = "openai/gpt-oss-120b"
    groq_fallback_model: str = "openai/gpt-oss-20b"
    groq_whisper_model: str = "whisper-large-v3-turbo"
    watchdog_interval_sec: int = 180
    db_path: str = "data/heroku_commander.db"
    port: int = 0
    bot_name: str = "Ego Heroku AI"
    updates_url: str = "https://t.me/EGOxNETWORKs"
    developer_url: str = "https://t.me/EGOxCORE"

    @property
    def owner_ids(self) -> set[int]:
        return {self.owner_id} if self.owner_id else set()

    @property
    def start_photo(self) -> str:
        return self.default_start_photo

    @property
    def log_group_id(self) -> int:
        return self.default_log_group_id

    @classmethod
    def from_env(cls) -> "Config":
        token = os.getenv("BOT_TOKEN", "").strip()
        if not token:
            raise RuntimeError("Missing BOT_TOKEN environment variable. Copy .env.example to .env and set BOT_TOKEN.")

        raw_owner = os.getenv("OWNER_ID", "").strip()
        if not raw_owner.isdigit():
            raise RuntimeError("Missing or invalid OWNER_ID environment variable. Set your numeric Telegram user ID.")
        owner_id = int(raw_owner)

        sudos = _parse_int_set(os.getenv("SUDO_USERS", ""))
        sudos.add(owner_id)

        raw_port = os.getenv("PORT", "0").strip()
        port = int(raw_port) if raw_port.isdigit() else 0

        raw_log = os.getenv("LOG_GROUP_ID", "").strip()
        log_group_id = int(raw_log) if raw_log.lstrip("-").isdigit() else 0

        raw_wd = os.getenv("WATCHDOG_INTERVAL_SEC", "180").strip()
        wd_sec = max(60, int(raw_wd)) if raw_wd.isdigit() else 180

        return cls(
            bot_token=token,
            owner_id=owner_id,
            sudo_users=sudos,
            default_heroku_key=os.getenv("HEROKU_API_KEY", "").strip(),
            default_github_token=os.getenv("GITHUB_TOKEN", "").strip(),
            default_start_photo=os.getenv("START_PHOTO", "").strip(),
            default_log_group_id=log_group_id,
            default_log_photo=os.getenv("LOG_PHOTO", "").strip(),
            default_gemini_key=os.getenv("GEMINI_API_KEY", "").strip(),
            default_groq_key=os.getenv("GROQ_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
            groq_model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b",
            groq_fallback_model=os.getenv("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b").strip() or "openai/gpt-oss-20b",
            groq_whisper_model=os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo").strip() or "whisper-large-v3-turbo",
            watchdog_interval_sec=wd_sec,
            db_path=os.getenv("DB_PATH", "data/heroku_commander.db").strip() or "data/heroku_commander.db",
            port=port,
            bot_name=os.getenv("BOT_NAME", "Ego Heroku AI").strip() or "Ego Heroku AI",
            updates_url=os.getenv("UPDATES_URL", "https://t.me/EGOxNETWORKs").strip() or "https://t.me/EGOxNETWORKs",
            developer_url=os.getenv("DEVELOPER_URL", "https://t.me/EGOxCORE").strip() or "https://t.me/EGOxCORE",
        )


config = Config.from_env()
