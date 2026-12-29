from __future__ import annotations

import asyncio
import hashlib
import html
import random
import re
import string
from typing import Any, Sequence, TypeVar

from telegram import InlineKeyboardButton, Message
from telegram.constants import ParseMode

T = TypeVar("T")

# Exact EGO NETWORKS mixed Unicode font:
#   Uppercase A-Z -> Mathematical Bold Serif (𝐀..𝐙)
#   Lowercase a-z -> Unicode Small-Caps (ᴀ..ᴢ)
#   Example: "Host New Bot" -> "𝐇ᴏsᴛ 𝐍ᴇᴡ 𝐁ᴏᴛ"
_BOLD_SERIF_UPPER = "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙"
_SMALL_CAPS_LOWER = "ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ"
_EGO_FONT_MAP = str.maketrans(
    string.ascii_uppercase + string.ascii_lowercase,
    _BOLD_SERIF_UPPER + _SMALL_CAPS_LOWER,
)

# Preserve /commands, @handles, URLs, and HTML tags when stylizing mixed text
_PRESERVE_RE = re.compile(r"(<[^>]+>|https?://\S+|/[a-zA-Z0-9_]+|@[a-zA-Z0-9_]+)")

_HEROKU_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,28}[a-z0-9]$")


def ego_font(text: str) -> str:
    """
    Convert ASCII text into the exact EGO NETWORKS mixed Unicode font:
    Bold Serif uppercase (𝐀..𝐙) + Small-Caps lowercase (ᴀ..ᴢ).
    Preserves /commands, @handles, URLs, HTML tags, numbers, emojis, and punctuation.
    """
    parts = _PRESERVE_RE.split(str(text))
    for i in range(0, len(parts), 2):
        parts[i] = parts[i].translate(_EGO_FONT_MAP)
    return "".join(parts)


def btn(
    text: str,
    callback_data: str | None = None,
    *,
    url: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    """
    Telegram Bot API 9.4 colored InlineKeyboardButton helper (100% free, no Premium required).
      style="primary" -> Blue
      style="success" -> Green
      style="danger"  -> Red
      style=None      -> Default neutral button
    """
    kwargs: dict[str, Any] = {}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style in ("primary", "success", "danger"):
        kwargs["api_kwargs"] = {"style": style}
    return InlineKeyboardButton(text, **kwargs)


def sc(text: str) -> str:
    """Style inline buttons and labels in the exact EGO NETWORKS mixed font."""
    return ego_font(text)


def bserif(text: str) -> str:
    """Style headings in the exact EGO NETWORKS mixed font."""
    return ego_font(text)


def _normalize_title_case(title: str) -> str:
    """If an all-caps title like 'EGO HEROKU AI' is passed, convert to clean Title Case preserving 'AI'."""
    if title.isupper() and len(title) > 3:
        words = []
        for w in title.split():
            if w in ("AI", "UI", "API", "URL", "ID", "US", "EU", "DB"):
                words.append(w)
            else:
                words.append(w.capitalize())
        return " ".join(words)
    return title


def ego_header(title: str, icon: str = "⚡") -> str:
    """Render a sleek, zero-wrap mobile-friendly EGO NETWORKS heading."""
    return f"{icon} <b>𓆩 {ego_font(_normalize_title_case(title))} 𓆪</b>"


def ego_footer(updates_url: str = "https://t.me/EGOxNETWORKs", dev_url: str = "https://t.me/EGOxCORE") -> str:
    """Render sleek 1-line EGO NETWORKS footer with clickable owner signature & strict hyperlink separation."""
    return (
        f"\n⚡ <a href=\"{updates_url}\">𓆩 {ego_font('Ego Networks')} 𓆪</a>  •  "
        f"<a href=\"{dev_url}\">{ego_font('Egoistic')} &lt;3&gt; !!</a>"
    )


def progress_bar(percent: int, width: int = 10) -> str:
    pct = max(0, min(100, int(percent)))
    filled = round((pct / 100) * width)
    return f"[{'█' * filled}{'▱' * (width - filled)}] {pct}%"


async def animate_status(
    msg: Message,
    title: str,
    steps: Sequence[tuple[int, str]],
    delay: float = 0.42,
) -> None:
    """Play a smooth multi-frame progress animation on a Telegram status message."""
    for pct, label in steps:
        frame = (
            f"{ego_header(title, '◈')}\n\n"
            f"<blockquote><code>{progress_bar(pct)}</code>\n"
            f"<i>{ego_font(h(label))}</i></blockquote>"
        )
        try:
            await msg.edit_text(frame, parse_mode=ParseMode.HTML)
        except Exception:
            pass
        await asyncio.sleep(delay)


def h(text: Any) -> str:
    """Escape text safely for Telegram HTML parse mode."""
    return html.escape(str(text if text is not None else ""))


def mask_secret(value: str, visible: int = 4) -> str:
    """Mask sensitive tokens/keys while keeping a short preview."""
    val = str(value or "")
    if not val:
        return "(empty)"
    if len(val) <= visible * 2:
        return "•" * len(val)
    return f"{val[:visible]}••••{val[-visible:]}"


def validate_heroku_app_name(name: str) -> tuple[bool, str]:
    cleaned = name.strip().lower()
    if len(cleaned) < 3 or len(cleaned) > 30:
        return False, "App name must be 3–30 characters long."
    if not _HEROKU_NAME_RE.match(cleaned):
        return False, "Use only lowercase letters, numbers, and hyphens (must start with a letter and end with a letter/number)."
    return True, cleaned


def generate_app_name(base: str = "bot") -> str:
    clean_base = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:18] or "bot"
    if not clean_base[0].isalpha():
        clean_base = "b-" + clean_base
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=5))
    return f"{clean_base}-{suffix}"[:30].rstrip("-")


def parse_env_text(raw: str) -> dict[str, str]:
    """
    Parse bulk KEY=VALUE lines (like a .env file) into a dictionary.
    Ignores blank lines and # comments, strips surrounding quotes.
    """
    result: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        result[key] = val
    return result


def format_env_text(env_vars: dict[str, str]) -> str:
    """Export config vars into a clean .env formatted string."""
    lines = []
    for k in sorted(env_vars.keys()):
        v = str(env_vars[k])
        if any(ch in v for ch in (" ", "#", "\n", '"', "'")):
            escaped = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
            lines.append(f'{k}="{escaped}"')
        else:
            lines.append(f"{k}={v}")
    return "\n".join(lines) + "\n"


def paginate(items: Sequence[T], page: int, per_page: int = 8) -> tuple[list[T], int, int]:
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * per_page
    return list(items[start : start + per_page]), safe_page, total_pages


class CallbackStore:
    """
    Maps arbitrary strings (like long app_name + var_name pairs) to short 10-char tokens
    so Telegram callback_data NEVER exceeds the strict 64-byte limit.
    """

    def __init__(self, max_entries: int = 4000) -> None:
        self._store: dict[str, Any] = {}
        self._max_entries = max_entries

    def put(self, payload: Any) -> str:
        raw = repr(payload).encode("utf-8")
        token = hashlib.blake2s(raw, digest_size=5).hexdigest()
        if len(self._store) >= self._max_entries:
            for k in list(self._store.keys())[: self._max_entries // 4]:
                self._store.pop(k, None)
        self._store[token] = payload
        return token

    def get(self, token: str) -> Any:
        return self._store.get(token)


cb_store = CallbackStore()
