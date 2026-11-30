"""Text helpers for safe Markdown generation."""
from __future__ import annotations

import html
import re

_WS = re.compile(r"\s+")


def slugify(value: str, max_len: int = 80) -> str:
    value = value.lower().strip()
    value = re.sub(r"^https?://", "", value)
    value = re.sub(r"[^a-z0-9]+", "_", value).strip("_")
    return (value or "site")[:max_len]


def collapse(value: str | None, max_len: int | None = None) -> str:
    if not value:
        return ""
    value = _WS.sub(" ", str(value)).strip()
    if max_len and len(value) > max_len:
        value = value[: max_len - 1] + "…"
    return value


def md_text(value: object, max_len: int | None = None) -> str:
    """Escape arbitrary (untrusted) text for inline Markdown.

    HTML special characters are entity-escaped so that scanner evidence, page content or model output
    can never inject markup into the rendered report.
    """
    text = collapse(str(value) if value is not None else "", max_len)
    text = html.escape(text, quote=False)
    # Characters with Markdown meaning that could break structure.
    text = text.replace("|", "\\|").replace("`", "'")
    text = re.sub(r"([*_\[\]])", r"\\\1", text)
    return text


def md_cell(value: object, max_len: int | None = 300) -> str:
    return md_text(value, max_len) or "—"


def md_code(value: object, max_len: int | None = 600) -> str:
    """Inline code span. Backticks are replaced so the span cannot be closed early."""
    text = collapse(str(value) if value is not None else "", max_len).replace("`", "'")
    if not text:
        return "—"
    return f"`{text}`"


def md_code_block(value: object, lang: str = "html", max_len: int = 2000) -> str:
    text = str(value or "").strip()
    if len(text) > max_len:
        text = text[:max_len] + "\n…(truncated)"
    text = text.replace("```", "'''")
    return f"```{lang}\n{text}\n```"
