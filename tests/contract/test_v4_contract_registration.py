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


def test_every_api_v1_route_is_registered_in_docs(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    paths = app.openapi().get("paths", {})
    docs_text = " ".join(
        path.read_text(encoding="utf-8")
        for path in list((ROOT / "docs").glob("*.md")) + [ROOT / "README.md"]
    )
    documented = {
        _shape(token)
        for token in re.findall(r"/api/v1/[A-Za-z0-9_/{}.\\-]+", docs_text)
    }
    missing: list[tuple[str, str]] = []
    for path, operations in paths.items():
        if not path.startswith("/api/v1"):
            continue
        if _shape(path) not in documented:
            for method in operations:
                missing.append((method.upper(), path))
    assert not missing, "undocumented API v1 routes: " + repr(missing)


def test_provider_request_boundary_fields_remain_frozen() -> None:
    fields = set(ProviderRequest.model_fields)
    assert fields == {
        "task_id", "trace_id", "provider", "model", "prompt", "params", "metadata"
    }
    assert "raw_prompt" not in fields
    assert ProviderRequest.model_config.get("extra") == "forbid"
