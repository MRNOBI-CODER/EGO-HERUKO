from __future__ import annotations

import base64
import json
import re
from typing import Any, Optional

import aiohttp


class AIError(Exception):
    """Raised when no AI provider is configured or all providers fail."""


class AIEngine:
    """
    Lightweight 100% async dual-engine AI client:
    - Google Gemini (primary, fast low-latency config)
    - Groq (auto-fallback with openai/gpt-oss-120b -> openai/gpt-oss-20b cascade)
    """

    def __init__(
        self,
        gemini_key: str = "",
        groq_key: str = "",
        gemini_model: str = "gemini-2.5-flash",
        groq_model: str = "openai/gpt-oss-120b",
        groq_fallback_model: str = "openai/gpt-oss-20b",
        session: Optional[aiohttp.ClientSession] = None,
    ) -> None:
        self.gemini_key = gemini_key.strip()
        self.groq_key = groq_key.strip()
        self.gemini_model = gemini_model.strip() or "gemini-2.5-flash"
        self.groq_model = groq_model.strip() or "openai/gpt-oss-120b"
        self.groq_fallback_model = groq_fallback_model.strip() or "openai/gpt-oss-20b"
        self._external_session = session

    @property
    def is_configured(self) -> bool:
        return bool(self.gemini_key or self.groq_key)

    async def _call_gemini(
        self,
        session: aiohttp.ClientSession,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
    ) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.gemini_model}:generateContent?key={self.gemini_key}"
        )
        gen_cfg: dict[str, Any] = {"temperature": 0.25, "maxOutputTokens": 1400}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }
        async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=35)) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                msg = (data.get("error") or {}).get("message") if isinstance(data, dict) else str(data)[:200]
                raise AIError(f"Gemini ({resp.status}): {msg}")
            candidates = data.get("candidates") or []
            if not candidates:
                raise AIError("Gemini returned no candidates.")
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
            if not text:
                raise AIError("Gemini returned empty text.")
            return text

    async def _call_groq_model(
        self,
        session: aiohttp.ClientSession,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
    ) -> str:
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.groq_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model_name,
            "temperature": 0.25,
            "max_tokens": 1400,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=35)) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                msg = (data.get("error") or {}).get("message") if isinstance(data, dict) else str(data)[:200]
                raise AIError(f"Groq {model_name} ({resp.status}): {msg}")
            choices = data.get("choices") or []
            if not choices:
                raise AIError("Groq returned no choices.")
            text = ((choices[0].get("message") or {}).get("content") or "").strip()
            if not text:
                raise AIError("Groq returned empty text.")
            return text

    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
    ) -> tuple[str, str]:
        """Try Gemini first, then cascade through Groq primary & fallback models."""
        if not self.is_configured:
            raise AIError("No AI key configured. Add a Gemini or Groq API key via AI Studio.")

        close_after = self._external_session is None
        session = self._external_session or aiohttp.ClientSession()
        errors: list[str] = []
        try:
            if self.gemini_key:
                try:
                    out = await self._call_gemini(session, system_prompt, user_prompt, json_mode=json_mode)
                    return out, f"Gemini ({self.gemini_model})"
                except Exception as exc:
                    errors.append(str(exc))

            if self.groq_key:
                for model_name in dict.fromkeys([self.groq_model, self.groq_fallback_model]):
                    try:
                        out = await self._call_groq_model(session, model_name, system_prompt, user_prompt, json_mode=json_mode)
                        return out, f"Groq ({model_name})"
                    except Exception as exc:
                        errors.append(str(exc))

            raise AIError(" | ".join(errors) or "AI request failed.")
        finally:
            if close_after:
                await session.close()

    # ── High-Level DevOps Tasks ───────────────────────────────────────────────

    async def diagnose_logs(
        self,
        app_name: str,
        logs: str,
        config_keys: Optional[list[str]] = None,
        formation_summary: str = "Active dyno",
    ) -> tuple[str, str]:
        config_keys = config_keys or []
        system = (
            "You are an expert Heroku & Telegram Bot DevOps engineer. "
            "Analyze the provided Heroku app logs, formation, and existing config var names (values are never sent). "
            "Reply concisely in clear Hinglish/English plain text (no markdown tables, max 220 words) with:\n"
            "1. Status & Root Cause (exact error line/reason)\n"
            "2. Exact Fix Steps (numbered, actionable — e.g. which env var to set, dyno to turn on, or package/code fix)\n"
            "3. Quick Prevention Tip (1 line)."
        )
        user = (
            f"App: {app_name}\n"
            f"Formation: {formation_summary}\n"
            f"Configured Var Names: {', '.join(config_keys[:40]) or 'None'}\n\n"
            f"Recent Logs (tail):\n{logs[-7000:]}"
        )
        return await self.complete(system, user)

    async def scan_repo(
        self,
        owner: str,
        repo: str,
        branch: str,
        files_map: dict[str, str],
    ) -> tuple[str, str]:
        system = (
            "You are an expert Heroku & Telegram Bot deployment architect. "
            "Inspect the repository files provided and give a concise deployment brief (plain text, max 260 words) containing:\n"
            "1. Bot Type & Recommended Heroku Stack (container vs heroku-24) + Process Type (worker vs web)\n"
            "2. Required vs Optional Env Vars (detect even if app.json is missing by reading config.py/.env.example/README)\n"
            "3. Ready-to-fill .env template block (KEY= lines only, no fake secrets)."
        )
        chunks = [f"Repository: {owner}/{repo}@{branch}\n"]
        for fname, content in files_map.items():
            chunks.append(f"--- FILE: {fname} ---\n{content[:2200]}\n")
        return await self.complete(system, "\n".join(chunks))

    async def clean_env_snippet(self, raw_text: str) -> tuple[str, str]:
        system = (
            "Extract all environment variables from the user's messy text, notes, or config snippet. "
            "Output ONLY clean KEY=VALUE lines (one per line, uppercase valid env keys, no markdown fences, no commentary). "
            "Preserve exact token/secret values without altering them."
        )
        text, provider = await self.complete(system, raw_text[:6000])
        cleaned = re.sub(r"^```[a-zA-Z]*\n?", "", text.strip())
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
        return cleaned, provider

    async def parse_devops_command(self, user_prompt: str, app_names: list[str]) -> tuple[dict[str, Any], str]:
        system = (
            "You are EGO HEROKU AI, a warm, sharp Hinglish/English Heroku DevOps assistant inside Telegram. "
            "The user can talk to you naturally WITHOUT slash commands! "
            "Map their request to a single JSON object with keys:\n"
            '  "action": one of ["dashboard", "host_bot", "list_apps", "fleet_status", "open_accounts", '
            '"open_repos", "open_settings", "open_ai", "open_watchdog", "update_all", "app_info", "diagnose_app", "view_logs", '
            '"restart_app", "dyno_on", "dyno_off", "chat_reply"]\n'
            '  "app_name": exact matching app name from the provided list (or "" if none/not applicable)\n'
            '  "reply": a concise, friendly Hinglish/English reply (max 120 words).\n'
            "Match fuzzy app names smartly (e.g. 'music bot' -> closest app name containing music). "
            "If the user just chats or asks a coding/Heroku question, use action 'chat_reply' with a helpful answer. "
            "Return ONLY valid JSON."
        )
        user = f"Available Heroku Apps: {json.dumps(app_names)}\nUser Message: {user_prompt}"
        raw, provider = await self.complete(system, user, json_mode=True)
        try:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            parsed = json.loads(match.group(0) if match else raw)
            if not isinstance(parsed, dict):
                raise ValueError("Not a JSON object")
        except Exception:
            parsed = {"action": "chat_reply", "app_name": "", "reply": raw[:900]}
        return parsed, provider

    async def transcribe_voice(
        self,
        audio_bytes: bytes,
        mime_type: str = "audio/ogg",
        whisper_model: str = "whisper-large-v3-turbo",
    ) -> tuple[str, str]:
        """
        Transcribe a Telegram voice note using Groq Whisper (ultra-fast Hinglish/Hindi/English)
        with automatic fallback to Gemini multimodal inline audio.
        """
        if not self.is_configured:
            raise AIError("No AI key configured. Set GEMINI_API_KEY or GROQ_API_KEY in AI Studio.")

        close_after = self._external_session is None
        session = self._external_session or aiohttp.ClientSession()
        errors: list[str] = []
        try:
            # 1. Groq Whisper REST API
            if self.groq_key:
                try:
                    form = aiohttp.FormData()
                    form.add_field("file", audio_bytes, filename="voice.ogg", content_type=mime_type)
                    form.add_field("model", whisper_model)
                    form.add_field("response_format", "json")
                    async with session.post(
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {self.groq_key}"},
                        data=form,
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        data = await resp.json(content_type=None)
                        if resp.status < 400 and isinstance(data, dict) and data.get("text"):
                            return str(data["text"]).strip(), f"Groq Whisper ({whisper_model})"
                        msg = (data.get("error", {}) if isinstance(data, dict) else {}).get("message", f"HTTP {resp.status}")
                        errors.append(f"Groq Whisper: {msg}")
                except Exception as exc:
                    errors.append(f"Groq Whisper: {exc}")

            # 2. Gemini Multimodal Inline Audio Fallback
            if self.gemini_key:
                try:
                    b64 = base64.b64encode(audio_bytes).decode("ascii")
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{self.gemini_model}:generateContent?key={self.gemini_key}"
                    )
                    payload = {
                        "contents": [
                            {
                                "role": "user",
                                "parts": [
                                    {
                                        "text": (
                                            "Transcribe this Telegram voice command accurately in the speaker's "
                                            "language (Hinglish/Hindi/English). Output ONLY the plain transcript text."
                                        )
                                    },
                                    {"inline_data": {"mime_type": mime_type, "data": b64}},
                                ],
                            }
                        ],
                        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 300},
                    }
                    async with session.post(
                        url,
                        json=payload,
                        timeout=aiohttp.ClientTimeout(total=35),
                    ) as resp:
                        data = await resp.json(content_type=None)
                        if resp.status < 400 and isinstance(data, dict):
                            cands = data.get("candidates") or []
                            parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
                            text = "".join(str(pt.get("text", "")) for pt in parts).strip()
                            if text:
                                return text, f"Gemini Audio ({self.gemini_model})"
                        errors.append(f"Gemini Audio: HTTP {resp.status}")
                except Exception as exc:
                    errors.append(f"Gemini Audio: {exc}")

            raise AIError(" | ".join(errors) or "Voice transcription failed.")
        finally:
            if close_after:
                await session.close()
