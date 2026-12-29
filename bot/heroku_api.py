from __future__ import annotations

import base64
import re
import aiohttp
from typing import Any, Optional

HEROKU_API_BASE = "https://api.heroku.com"

_HRKU_RE = re.compile(r"(HRKU-[A-Za-z0-9_-]{20,})")
_UUID_RE = re.compile(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")


def clean_heroku_api_key(raw: str) -> str:
    """Extract and sanitize a Heroku API key / OAuth token from messy mobile pastes."""
    s = (raw or "").replace("\u200b", "").replace("\ufeff", "").strip()
    m = _HRKU_RE.search(s)
    if m:
        return m.group(1)
    m_uuid = _UUID_RE.search(s)
    if m_uuid:
        return m_uuid.group(1)
    # Fallback: strip surrounding quotes/backticks and internal whitespace
    s = s.strip('"\'` ')
    return "".join(s.split())


class HerokuAPIError(Exception):
    """Raised when the Heroku Platform API returns an error response."""

    def __init__(self, status: int, message: str, error_id: str = "") -> None:
        self.status = status
        self.message = message
        self.error_id = error_id
        super().__init__(f"Heroku API ({status}): {message}")


class HerokuClient:
    """100% async Heroku Platform API v3 client powered by aiohttp."""

    def __init__(self, api_key: str, session: Optional[aiohttp.ClientSession] = None) -> None:
        self.api_key = clean_heroku_api_key(api_key)
        self._external_session = session
        self._auth_mode: str = "bearer"

    def _build_headers(self, auth_mode: str, has_payload: bool = False) -> dict[str, str]:
        if auth_mode == "basic":
            b64 = base64.b64encode(f":{self.api_key}".encode("utf-8")).decode("ascii")
            auth_val = f"Basic {b64}"
        else:
            auth_val = f"Bearer {self.api_key}"
        hdrs = {
            "Authorization": auth_val,
            "Accept": "application/vnd.heroku+json; version=3",
            "User-Agent": "EgoHerokuAI/5.0",
        }
        if has_payload:
            hdrs["Content-Type"] = "application/json"
        return hdrs

    @property
    def _headers(self) -> dict[str, str]:
        return self._build_headers(self._auth_mode, has_payload=True)

    async def _request(
        self,
        method: str,
        endpoint: str,
        payload: Optional[dict[str, Any]] = None,
        extra_headers: Optional[dict[str, str]] = None,
        timeout: int = 25,
    ) -> Any:
        url = f"{HEROKU_API_BASE}{endpoint}"
        has_payload = payload is not None
        modes = [self._auth_mode, "basic" if self._auth_mode == "bearer" else "bearer"]

        close_after = self._external_session is None
        session = self._external_session or aiohttp.ClientSession()
        try:
            last_err: Optional[HerokuAPIError] = None
            for idx, mode in enumerate(modes):
                headers = self._build_headers(mode, has_payload=has_payload)
                if extra_headers:
                    headers.update(extra_headers)
                async with session.request(
                    method.upper(),
                    url,
                    headers=headers,
                    json=payload if has_payload else None,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    text = await resp.text()
                    data: Any = None
                    if text:
                        try:
                            data = await resp.json(content_type=None)
                        except Exception:
                            data = text

                    if resp.status >= 400:
                        if isinstance(data, dict):
                            msg = data.get("message") or data.get("error") or text[:300]
                            err_id = data.get("id", "")
                        else:
                            msg = str(data)[:300] or resp.reason or "Unknown Heroku error"
                            err_id = ""
                        last_err = HerokuAPIError(resp.status, msg, err_id)
                        # On 401, retry once with alternate auth scheme (Bearer <-> Basic)
                        if resp.status == 401 and idx == 0:
                            continue
                        raise last_err
                    self._auth_mode = mode
                    return data
            if last_err:
                raise last_err
            return None
        finally:
            if close_after:
                await session.close()

    async def fetch_text_url(self, url: str, max_chars: int = 120_000, timeout: int = 20) -> str:
        close_after = self._external_session is None
        session = self._external_session or aiohttp.ClientSession()
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if resp.status >= 400:
                    raise HerokuAPIError(resp.status, f"Failed to fetch log stream ({resp.status})")
                raw = await resp.text(errors="replace")
                if len(raw) > max_chars:
                    return raw[-max_chars:]
                return raw
        finally:
            if close_after:
                await session.close()

    # ── Account ───────────────────────────────────────────────────────────────
    async def get_account(self) -> dict[str, Any]:
        return await self._request("GET", "/account")

    # ── Apps ──────────────────────────────────────────────────────────────────
    async def list_apps(self) -> list[dict[str, Any]]:
        apps = await self._request("GET", "/apps")
        return sorted(apps or [], key=lambda a: a.get("name", "").lower())

    async def get_app(self, app_name: str) -> dict[str, Any]:
        return await self._request("GET", f"/apps/{app_name}")

    async def is_app_name_available(self, app_name: str) -> bool:
        try:
            await self.get_app(app_name)
            return False
        except HerokuAPIError as exc:
            if exc.status == 404:
                return True
            if exc.status == 403:
                return False
            raise

    async def create_app(
        self,
        name: str,
        region: str = "us",
        stack: str = "heroku-24",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name, "region": region}
        if stack:
            payload["stack"] = stack
        return await self._request("POST", "/apps", payload=payload)

    async def rename_app(self, app_name: str, new_name: str) -> dict[str, Any]:
        return await self._request("PATCH", f"/apps/{app_name}", payload={"name": new_name})

    async def toggle_maintenance(self, app_name: str, enabled: bool) -> dict[str, Any]:
        return await self._request("PATCH", f"/apps/{app_name}", payload={"maintenance": enabled})

    async def delete_app(self, app_name: str) -> dict[str, Any]:
        return await self._request("DELETE", f"/apps/{app_name}")

    # ── Dynos & Formation ─────────────────────────────────────────────────────
    async def list_formation(self, app_name: str) -> list[dict[str, Any]]:
        return await self._request("GET", f"/apps/{app_name}/formation") or []

    async def update_formation(
        self,
        app_name: str,
        proc_type: str,
        quantity: Optional[int] = None,
        size: Optional[str] = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if quantity is not None:
            payload["quantity"] = quantity
        if size is not None:
            payload["size"] = size
        return await self._request("PATCH", f"/apps/{app_name}/formation/{proc_type}", payload=payload)

    async def list_dynos(self, app_name: str) -> list[dict[str, Any]]:
        return await self._request("GET", f"/apps/{app_name}/dynos") or []

    async def restart_dynos(self, app_name: str) -> None:
        await self._request("DELETE", f"/apps/{app_name}/dynos")

    # ── Config Vars ───────────────────────────────────────────────────────────
    async def get_config_vars(self, app_name: str) -> dict[str, str]:
        data = await self._request("GET", f"/apps/{app_name}/config-vars")
        return data if isinstance(data, dict) else {}

    async def patch_config_vars(self, app_name: str, updates: dict[str, Optional[str]]) -> dict[str, str]:
        return await self._request("PATCH", f"/apps/{app_name}/config-vars", payload=updates)

    # ── Buildpacks ────────────────────────────────────────────────────────────
    async def get_buildpacks(self, app_name: str) -> list[dict[str, Any]]:
        return await self._request("GET", f"/apps/{app_name}/buildpack-installations") or []

    async def set_buildpacks(self, app_name: str, buildpack_urls: list[str]) -> list[dict[str, Any]]:
        updates = [{"buildpack": url.strip()} for url in buildpack_urls if url.strip()]
        return await self._request(
            "PUT",
            f"/apps/{app_name}/buildpack-installations",
            payload={"updates": updates},
        )

    # ── Add-ons ───────────────────────────────────────────────────────────────
    async def list_addons(self, app_name: str) -> list[dict[str, Any]]:
        return await self._request("GET", f"/apps/{app_name}/addons") or []

    async def create_addon(self, app_name: str, plan: str) -> dict[str, Any]:
        return await self._request("POST", f"/apps/{app_name}/addons", payload={"plan": plan.strip()})

    async def delete_addon(self, app_name: str, addon_id: str) -> dict[str, Any]:
        return await self._request("DELETE", f"/apps/{app_name}/addons/{addon_id}")

    # ── Builds ────────────────────────────────────────────────────────────────
    async def create_build(
        self,
        app_name: str,
        tarball_url: str,
        version: str = "",
    ) -> dict[str, Any]:
        source_blob: dict[str, Any] = {"url": tarball_url}
        if version:
            source_blob["version"] = version
        return await self._request("POST", f"/apps/{app_name}/builds", payload={"source_blob": source_blob})

    async def list_builds(self, app_name: str) -> list[dict[str, Any]]:
        builds = await self._request("GET", f"/apps/{app_name}/builds") or []
        return sorted(builds, key=lambda b: b.get("created_at", ""), reverse=True)

    async def get_build(self, app_name: str, build_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/apps/{app_name}/builds/{build_id}")

    # ── Logs ──────────────────────────────────────────────────────────────────
    async def get_logs(self, app_name: str, lines: int = 150) -> str:
        session_info = await self._request(
            "POST",
            f"/apps/{app_name}/log-sessions",
            payload={"lines": lines, "tail": False},
        )
        logplex_url = session_info.get("logplex_url")
        if not logplex_url:
            return ""
        return await self.fetch_text_url(logplex_url)

    # ── Releases & Rollback ───────────────────────────────────────────────────
    async def list_releases(self, app_name: str, limit: int = 12) -> list[dict[str, Any]]:
        releases = await self._request(
            "GET",
            f"/apps/{app_name}/releases",
            extra_headers={"Range": f"version ..; order=desc, max={limit}"},
        ) or []
        return sorted(releases, key=lambda r: r.get("version", 0), reverse=True)[:limit]

    async def rollback_release(self, app_name: str, release_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/apps/{app_name}/releases", payload={"release": release_id})

    # ── Custom Domains ────────────────────────────────────────────────────────
    async def list_domains(self, app_name: str) -> list[dict[str, Any]]:
        return await self._request("GET", f"/apps/{app_name}/domains") or []

    async def add_domain(self, app_name: str, hostname: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/apps/{app_name}/domains",
            payload={"hostname": hostname.strip(), "sni_endpoint": None},
        )

    async def delete_domain(self, app_name: str, domain_id: str) -> dict[str, Any]:
        return await self._request("DELETE", f"/apps/{app_name}/domains/{domain_id}")
