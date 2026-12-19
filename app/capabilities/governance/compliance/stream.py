"""V4-3 streaming chunk moderation placeholder."""

from __future__ import annotations

from typing import Any, Iterable

from app.capabilities.governance.compliance.guards import PromptInjectionGuard
from app.domain.policies.safety import ContentSafetyPolicy


class StreamModerationService:
    def __init__(self, settings: Any, *, audit: Any | None = None, metrics: Any | None = None) -> None:
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.safety = ContentSafetyPolicy()
        self.injection = PromptInjectionGuard(settings)

    @property
    def enabled(self) -> bool:
        return bool(
            getattr(self.settings, "compliance_enabled", True)
            and getattr(self.settings, "stream_moderation_enabled", False)
        )

    def _audit(self, action: str, *, tenant_id: str | None, user_id: str | None, detail: dict[str, Any]) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                action,
                tenant_id=tenant_id or "unknown",
                user_id=user_id or "stream-moderation",
                trace_id="stream-moderation",
                resource_type="stream_moderation",
                resource_id=str(detail.get("task_id") or ""),
                status="warning",
                detail=detail,
            )
        except Exception:
            pass
        if self.metrics is not None:
            try:
                self.metrics.incr(action.replace(".", "_"))
            except Exception:
                pass

    @staticmethod
    def _as_text(chunk: Any) -> str:
        if isinstance(chunk, bytes):
            return chunk.decode("utf-8", "ignore")
        return str(chunk or "")

    def moderate_chunks(
        self,
        chunks: Iterable[Any],
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
        task_id: str | None = None,
        chunk_type: str = "text",
    ) -> dict[str, Any]:
        items = list(chunks)
        if not self.enabled:
            return {
                "enabled": False,
                "allowed": True,
                "decision": "allow",
                "interrupted": False,
                "suspect": False,
                "chunk_size": int(getattr(self.settings, "stream_chunk_size", 512) or 512),
                "chunk_count": len(items),
                "chunks": [],
                "categories": [],
                "backend": "rule",
                "degraded": False,
            }
        chunk_size = max(1, int(getattr(self.settings, "stream_chunk_size", 512) or 512))
        categories: list[str] = []
        chunk_results: list[dict[str, Any]] = []
        blocked = False
        suspect = False
        blocked_index: int | None = None
        carry = ""
        for index, item in enumerate(items):
            text = self._as_text(item)
            for offset in range(0, len(text), chunk_size):
                part = text[offset : offset + chunk_size]
                window = (carry + part)[- (chunk_size + 128) :]
                safety = self.safety.check(window, stage="stream")
                inject = self.injection.check(window, stage="stream")
                carry = window[-128:] if len(window) > 128 else window
                chunk_block = bool(safety.blocked or inject.get("blocked"))
                chunk_suspect = bool(safety.decision == "review" or inject.get("suspect"))
                for category in list(safety.categories) + list(inject.get("categories") or []):
                    if category not in categories:
                        categories.append(category)
                decision = "block" if chunk_block else "suspect" if chunk_suspect else "allow"
                chunk_results.append(
                    {
                        "index": len(chunk_results),
                        "chunk_type": chunk_type,
                        "size": len(part),
                        "decision": decision,
                        "categories": list(safety.categories) + list(inject.get("categories") or []),
                        "rule_hits": list(inject.get("rule_hits") or []),
                    }
                )
                if chunk_block and not blocked:
                    blocked = True
                    blocked_index = index
                if chunk_suspect:
                    suspect = True
                if blocked:
                    break
            if blocked:
                break
        decision = "block" if blocked else "suspect" if suspect else "allow"
        result = {
            "enabled": True,
            "allowed": not blocked,
            "decision": decision,
            "interrupted": blocked,
            "suspect": suspect,
            "blocked_chunk_index": blocked_index,
            "chunk_size": chunk_size,
            "chunk_count": len(chunk_results),
            "chunks": chunk_results,
            "categories": categories,
            "backend": "rule",
            "degraded": False,
            "chunk_type": chunk_type,
        }
        if blocked:
            self._audit(
                "compliance.stream.blocked",
                tenant_id=tenant_id,
                user_id=user_id,
                detail={
                    "task_id": task_id,
                    "decision": "block",
                    "chunk_index": blocked_index,
                    "categories": categories,
                    "chunk_type": chunk_type,
                },
            )
        elif suspect:
            self._audit(
                "compliance.stream.suspect",
                tenant_id=tenant_id,
                user_id=user_id,
                detail={
                    "task_id": task_id,
                    "decision": "suspect",
                    "categories": categories,
                    "chunk_type": chunk_type,
                },
            )
        return result

    def moderate_text(
        self,
        text: str,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
        task_id: str | None = None,
        chunk_size: int | None = None,
        chunk_type: str = "text",
    ) -> dict[str, Any]:
        size = max(1, int(chunk_size or getattr(self.settings, "stream_chunk_size", 512) or 512))
        chunks = [text[i : i + size] for i in range(0, len(text or ""), size)] or []
        return self.moderate_chunks(
            chunks,
            tenant_id=tenant_id,
            user_id=user_id,
            task_id=task_id,
            chunk_type=chunk_type,
        )


__all__ = ["StreamModerationService"]
