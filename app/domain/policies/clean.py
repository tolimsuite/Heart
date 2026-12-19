from __future__ import annotations

import re

from pydantic import BaseModel, Field


_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TIMESTAMP_RE = re.compile(
    r"(?m)^[ \t]*\[?\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?\]?[ \t]*"
)
_URL_RE = re.compile(
    r"(?:https?://|ftp://|www\.)[^\s<>\"'，。！？；、）】》]+",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)"
    r"|(?<!\d)\+?\d{2,4}[-\s]\d{3,4}[-\s]\d{4}(?!\d)"
)


class CleanResult(BaseModel):
    text: str
    changed: bool = False
    pii_removed: list[str] = Field(default_factory=list)


class TextCleaner:
    """Normalize text and redact common personally identifiable information."""

    def clean(self, text: str) -> CleanResult:
        original = text or ""
        cleaned = original.replace("\r\n", "\n").replace("\r", "\n")
        cleaned = _CONTROL_RE.sub("", cleaned)
        cleaned = cleaned.replace("\t", " ")
        cleaned = _TIMESTAMP_RE.sub("", cleaned)

        pii_removed: list[str] = []
        cleaned, url_count = _URL_RE.subn("[URL]", cleaned)
        if url_count:
            pii_removed.append("url")
        cleaned, email_count = _EMAIL_RE.subn("[EMAIL]", cleaned)
        if email_count:
            pii_removed.append("email")
        cleaned, phone_count = _PHONE_RE.subn("[PHONE]", cleaned)
        if phone_count:
            pii_removed.append("phone")

        lines = [re.sub(r"[ \u00a0\u3000]+", " ", line).strip() for line in cleaned.split("\n")]
        cleaned = "\n".join(lines)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

        return CleanResult(
            text=cleaned,
            changed=cleaned != original,
            pii_removed=pii_removed,
        )
