import os
import aiosqlite
from typing import Any, Optional


class Database:
    """Async SQLite storage for multi-account Heroku keys, saved repo presets, sudo users, app sources, and watchdog rules."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def init(self) -> None:
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL,
                email TEXT DEFAULT '',
                api_key TEXT NOT NULL UNIQUE,
                is_active INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS repos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                repo_url TEXT NOT NULL,
                default_branch TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS app_sources (
                app_name TEXT PRIMARY KEY,
                repo_url TEXT NOT NULL,
                branch TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS sudo_users (
                user_id INTEGER PRIMARY KEY,
                added_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS watchdog_rules (
                app_name TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL,
                auto_heal INTEGER DEFAULT 0,
                interval_hours INTEGER DEFAULT 0,
                last_restart_ts REAL DEFAULT 0,
                last_alert_ts REAL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS autodeploy_rules (
                app_name TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL,
                repo_url TEXT NOT NULL,
                branch TEXT NOT NULL,
                last_sha TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1
            );
            """
        )
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if not self._conn:
            raise RuntimeError("Database not initialized. Call await db.init() first.")
        return self._conn

    # ── Settings ──────────────────────────────────────────────────────────────
    async def get_setting(self, key: str, default: str = "") -> str:
        async with self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
            return str(row["value"]) if row else default

    async def set_setting(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()

    async def delete_setting(self, key: str) -> None:
        await self.conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        await self.conn.commit()

    # ── Heroku Accounts ───────────────────────────────────────────────────────
    async def list_accounts(self) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT id, label, email, api_key, is_active FROM accounts ORDER BY is_active DESC, id ASC"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def get_account(self, account_id: int) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT id, label, email, api_key, is_active FROM accounts WHERE id = ?",
            (account_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_active_account(self) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT id, label, email, api_key, is_active FROM accounts WHERE is_active = 1 LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
            if row:
                return dict(row)
        async with self.conn.execute(
            "SELECT id, label, email, api_key, is_active FROM accounts ORDER BY id ASC LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
            if row:
                await self.set_active_account(row["id"])
                return dict(row)
        return None

    async def add_account(self, label: str, email: str, api_key: str, make_active: bool = True) -> int:
        if make_active:
            await self.conn.execute("UPDATE accounts SET is_active = 0")
        cur = await self.conn.execute(
            "INSERT INTO accounts (label, email, api_key, is_active) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(api_key) DO UPDATE SET label = excluded.label, email = excluded.email, is_active = excluded.is_active",
            (label, email, api_key, 1 if make_active else 0),
        )
        await self.conn.commit()
        return cur.lastrowid or 0

    async def set_active_account(self, account_id: int) -> bool:
        async with self.conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)) as cur:
            if not await cur.fetchone():
                return False
        await self.conn.execute("UPDATE accounts SET is_active = 0")
        await self.conn.execute("UPDATE accounts SET is_active = 1 WHERE id = ?", (account_id,))
        await self.conn.commit()
        return True

    async def delete_account(self, account_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        await self.conn.execute("DELETE FROM watchdog_rules WHERE account_id = ?", (account_id,))
        await self.conn.commit()
        if cur.rowcount:
            await self.get_active_account()
            return True
        return False

    # ── Saved Repo Presets ────────────────────────────────────────────────────
    async def list_repos(self) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT id, name, repo_url, default_branch FROM repos ORDER BY name ASC"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def get_repo(self, repo_id: int) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT id, name, repo_url, default_branch FROM repos WHERE id = ?", (repo_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def add_repo(self, name: str, repo_url: str, default_branch: str = "") -> None:
        await self.conn.execute(
            "INSERT INTO repos (name, repo_url, default_branch) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET repo_url = excluded.repo_url, default_branch = excluded.default_branch",
            (name.strip(), repo_url.strip(), default_branch.strip()),
        )
        await self.conn.commit()

    async def delete_repo(self, repo_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM repos WHERE id = ?", (repo_id,))
        await self.conn.commit()
        return bool(cur.rowcount)

    # ── App Source History (for 1-Tap Re-Deploy & Fleet Update) ───────────────
    async def save_app_source(self, app_name: str, repo_url: str, branch: str) -> None:
        await self.conn.execute(
            "INSERT INTO app_sources (app_name, repo_url, branch, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(app_name) DO UPDATE SET repo_url = excluded.repo_url, branch = excluded.branch, updated_at = CURRENT_TIMESTAMP",
            (app_name, repo_url, branch),
        )
        await self.conn.commit()

    async def get_app_source(self, app_name: str) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT app_name, repo_url, branch FROM app_sources WHERE app_name = ?", (app_name,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def list_app_sources(self) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT app_name, repo_url, branch FROM app_sources ORDER BY app_name ASC"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ── Watchdog & Auto-Restart Rules ─────────────────────────────────────────
    async def get_watchdog(self, app_name: str) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT app_name, account_id, auto_heal, interval_hours, last_restart_ts, last_alert_ts "
            "FROM watchdog_rules WHERE app_name = ?",
            (app_name,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def set_watchdog(
        self,
        app_name: str,
        account_id: int,
        auto_heal: int,
        interval_hours: int,
        last_restart_ts: float = 0.0,
    ) -> None:
        if not auto_heal and not interval_hours:
            await self.delete_watchdog(app_name)
            return
        await self.conn.execute(
            "INSERT INTO watchdog_rules (app_name, account_id, auto_heal, interval_hours, last_restart_ts, last_alert_ts) "
            "VALUES (?, ?, ?, ?, ?, 0) "
            "ON CONFLICT(app_name) DO UPDATE SET account_id = excluded.account_id, "
            "auto_heal = excluded.auto_heal, interval_hours = excluded.interval_hours",
            (app_name, account_id, int(bool(auto_heal)), max(0, int(interval_hours)), float(last_restart_ts)),
        )
        await self.conn.commit()

    async def update_watchdog_timestamps(
        self,
        app_name: str,
        last_restart_ts: Optional[float] = None,
        last_alert_ts: Optional[float] = None,
    ) -> None:
        if last_restart_ts is not None:
            await self.conn.execute(
                "UPDATE watchdog_rules SET last_restart_ts = ? WHERE app_name = ?",
                (float(last_restart_ts), app_name),
            )
        if last_alert_ts is not None:
            await self.conn.execute(
                "UPDATE watchdog_rules SET last_alert_ts = ? WHERE app_name = ?",
                (float(last_alert_ts), app_name),
            )
        await self.conn.commit()

    async def list_watchdogs(self) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT app_name, account_id, auto_heal, interval_hours, last_restart_ts, last_alert_ts "
            "FROM watchdog_rules ORDER BY app_name ASC"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def delete_watchdog(self, app_name: str) -> None:
        await self.conn.execute("DELETE FROM watchdog_rules WHERE app_name = ?", (app_name,))
        await self.conn.commit()

    # ── Sudo Users ────────────────────────────────────────────────────────────
    async def list_sudos(self) -> list[int]:
        async with self.conn.execute("SELECT user_id FROM sudo_users ORDER BY user_id ASC") as cur:
            return [int(r["user_id"]) for r in await cur.fetchall()]

    async def add_sudo(self, user_id: int, added_by: int) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO sudo_users (user_id, added_by) VALUES (?, ?)",
            (user_id, added_by),
        )
        await self.conn.commit()

    async def remove_sudo(self, user_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM sudo_users WHERE user_id = ?", (user_id,))
        await self.conn.commit()
        return bool(cur.rowcount)

    # ── GitHub Auto-Deploy Rules (CI/CD) ──────────────────────────────────────
    async def get_autodeploy(self, app_name: str) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT app_name, account_id, repo_url, branch, last_sha, enabled "
            "FROM autodeploy_rules WHERE app_name = ?",
            (app_name,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def set_autodeploy(
        self,
        app_name: str,
        account_id: int,
        repo_url: str,
        branch: str,
        last_sha: str,
        enabled: int = 1,
    ) -> None:
        if not enabled:
            await self.delete_autodeploy(app_name)
            return
        await self.conn.execute(
            "INSERT INTO autodeploy_rules (app_name, account_id, repo_url, branch, last_sha, enabled) "
            "VALUES (?, ?, ?, ?, ?, 1) "
            "ON CONFLICT(app_name) DO UPDATE SET account_id = excluded.account_id, "
            "repo_url = excluded.repo_url, branch = excluded.branch, last_sha = excluded.last_sha, enabled = 1",
            (app_name, account_id, repo_url, branch, last_sha),
        )
        await self.conn.commit()

    async def update_autodeploy_sha(self, app_name: str, last_sha: str) -> None:
        await self.conn.execute(
            "UPDATE autodeploy_rules SET last_sha = ? WHERE app_name = ?",
            (last_sha, app_name),
        )
        await self.conn.commit()

    async def list_autodeploys(self) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT app_name, account_id, repo_url, branch, last_sha, enabled "
            "FROM autodeploy_rules WHERE enabled = 1 ORDER BY app_name ASC"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def delete_autodeploy(self, app_name: str) -> None:
        await self.conn.execute("DELETE FROM autodeploy_rules WHERE app_name = ?", (app_name,))
        await self.conn.commit()
