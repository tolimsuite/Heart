from __future__ import annotations

import re
from pathlib import Path

from app.core.config.settings import Settings
from app.domain.models.provider import ProviderRequest
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "audit_contract.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def _shape(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path).rstrip(".,)")


def test_provider_request_boundary_fields_remain_frozen() -> None:
    fields = set(ProviderRequest.model_fields)
    assert fields == {
        "task_id", "trace_id", "provider", "model", "prompt", "params", "metadata"
    }
    assert "raw_prompt" not in fields
    assert ProviderRequest.model_config.get("extra") == "forbid"
