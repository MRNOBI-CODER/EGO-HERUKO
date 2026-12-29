from __future__ import annotations

import asyncio
import base64
import json
import re
from typing import Any, Optional

import aiohttp

GITHUB_API_BASE = "https://api.github.com"

_REPO_PATTERN = re.compile(
    r"^(?:https?://(?:www\.)?github\.com/|git@github\.com:)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git|/.*)?$"
)


class GitHubAPIError(Exception):
    """Raised when a GitHub API request fails."""


def parse_repo_url(raw: str) -> tuple[str, str]:
    """Parse 'https://github.com/owner/repo' or 'owner/repo' into (owner, repo)."""
    cleaned = raw.strip().rstrip("/")
    match = _REPO_PATTERN.match(cleaned)
    if not match:
        raise ValueError("Invalid GitHub repository URL. Example: https://github.com/user/repo or user/repo")
    return match.group(1), match.group(2)


def canonical_repo_url(owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}"


class GitHubClient:
    """Async GitHub helper supporting both public and private repos (via PAT)."""

    def __init__(self, token: str = "", session: Optional[aiohttp.ClientSession] = None) -> None:
        self.token = token.strip()
        self._external_session = session

    @property
    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "HerokuCommanderPro/3.0",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    async def _get_json(self, endpoint: str) -> Any:
        url = f"{GITHUB_API_BASE}{endpoint}"
        close_after = self._external_session is None
        session = self._external_session or aiohttp.ClientSession()
        try:
            async with session.get(url, headers=self._headers, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status == 404:
                    raise GitHubAPIError("Repository or file not found. If it is private, set a GitHub token via /setgh.")
                if resp.status == 401:
                    raise GitHubAPIError("GitHub token is invalid or expired. Update it via /setgh.")
                if resp.status == 403:
                    raise GitHubAPIError("GitHub API rate limit reached or access denied. Add a GitHub token via /setgh.")
                if resp.status >= 400:
                    raise GitHubAPIError(f"GitHub API error ({resp.status}).")
                return await resp.json()
        finally:
            if close_after:
                await session.close()

    async def get_repo_info(self, owner: str, repo: str) -> dict[str, Any]:
        return await self._get_json(f"/repos/{owner}/{repo}")

    async def list_branches(self, owner: str, repo: str) -> list[str]:
        data = await self._get_json(f"/repos/{owner}/{repo}/branches?per_page=30")
        return [b["name"] for b in data if isinstance(b, dict) and "name" in b]

    async def fetch_text_file(self, owner: str, repo: str, branch: str, path: str) -> Optional[str]:
        try:
            data = await self._get_json(f"/repos/{owner}/{repo}/contents/{path}?ref={branch}")
        except GitHubAPIError:
            return None
        if not isinstance(data, dict) or "content" not in data:
            return None
        try:
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        except Exception:
            return None

    async def fetch_app_json(self, owner: str, repo: str, branch: str) -> Optional[dict[str, Any]]:
        raw = await self.fetch_text_file(owner, repo, branch, "app.json")
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    async def collect_repo_snapshot(self, owner: str, repo: str, branch: str) -> dict[str, str]:
        """Concurrently fetch key manifest/config files for the AI Repo Scanner."""
        targets = [
            "app.json",
            "Procfile",
            "heroku.yml",
            "Dockerfile",
            "requirements.txt",
            ".env.example",
            "sample.env",
            "config.py",
            "README.md",
        ]
        results = await asyncio.gather(
            *(self.fetch_text_file(owner, repo, branch, path) for path in targets),
            return_exceptions=True,
        )
        snapshot: dict[str, str] = {}
        for name, res in zip(targets, results):
            if isinstance(res, str) and res.strip():
                snapshot[name] = res
        return snapshot

    async def detect_container_stack(self, owner: str, repo: str, branch: str) -> bool:
        """Check if the repo root contains heroku.yml (indicates container stack)."""
        try:
            data = await self._get_json(f"/repos/{owner}/{repo}/contents?ref={branch}")
            names = {item.get("name", "").lower() for item in data if isinstance(item, dict)}
            return "heroku.yml" in names
        except GitHubAPIError:
            return False

    async def get_tarball_url(self, owner: str, repo: str, branch: str) -> str:
        """
        Return a direct tarball URL that Heroku can download.
        For private repos (when a GitHub token is configured), resolves the temporary
        signed codeload redirect URL so Heroku's build server can fetch it cleanly.
        """
        if not self.token:
            return f"https://github.com/{owner}/{repo}/tarball/{branch}"

        url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/tarball/{branch}"
        close_after = self._external_session is None
        session = self._external_session or aiohttp.ClientSession()
        try:
            async with session.get(
                url,
                headers=self._headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location", "")
                    if location:
                        return location
                if resp.status >= 400:
                    raise GitHubAPIError(f"Unable to get tarball URL ({resp.status}). Check repo access/token.")
                return str(resp.url)
        finally:
            if close_after:
                await session.close()

    async def get_latest_commit(self, owner: str, repo: str, branch: str) -> dict[str, str]:
        """Fetch latest commit SHA, message, and author for a branch (used by GitHub Auto-Deploy CI/CD)."""
        data = await self._get_json(f"/repos/{owner}/{repo}/commits/{branch}")
        if not isinstance(data, dict):
            raise GitHubAPIError("Unexpected commit response from GitHub.")
        commit_obj = data.get("commit") or {}
        author_obj = commit_obj.get("author") or {}
        msg = str(commit_obj.get("message") or "").splitlines()[0][:120]
        return {
            "sha": str(data.get("sha") or ""),
            "message": msg or "(no commit message)",
            "author": str(author_obj.get("name") or "GitHub"),
        }
