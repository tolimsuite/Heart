from __future__ import annotations

import re

from pydantic import BaseModel


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
_MEANINGFUL_RE = re.compile(r"[^\W_]", re.UNICODE)


class FilterResult(BaseModel):
    passed: bool
    reason: str | None = None


class ContentFilter:
    """Reject empty, symbol-only and too-short content before persisting."""

    def __init__(self, min_length: int = 10, min_effective_chars: int = 4) -> None:
        self.min_length = min_length
        self.min_effective_chars = min_effective_chars

    def filter(self, text: str) -> FilterResult:
        content = (text or "").strip()
        if not content:
            return FilterResult(passed=False, reason="empty_content")

        if not _MEANINGFUL_RE.search(content):
            return FilterResult(passed=False, reason="symbol_only")

        compact = re.sub(r"\s+", "", content)
        cjk_count = len(_CJK_RE.findall(compact))
        alnum_count = len(_ALNUM_RE.findall(compact))
        effective_count = cjk_count + alnum_count

        if len(content) < self.min_length:
            return FilterResult(
                passed=False,
                reason=f"too_short:length<{self.min_length}",
            )
        if effective_count < self.min_effective_chars:
            return FilterResult(
                passed=False,
                reason=f"too_short:effective_chars<{self.min_effective_chars}",
            )
        return FilterResult(passed=True, reason=None)
