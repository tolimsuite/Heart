from __future__ import annotations

from io import StringIO
from pathlib import Path
from types import SimpleNamespace

from app.capabilities.generation.prompt.harness import HarnessEngine
from app.capabilities.media.quality.gate import QualityGate
from app.core.config.settings import Settings
from app.core.main import create_app
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "rh-regression.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def test_container_seeds_bundled_tokenhub_harnesses_without_degraded_fallback(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    container = app.state.container
    products = {
        row["product"]
        for row in container.db.fetchall(
            "SELECT DISTINCT product FROM product_harness_profile"
        )
    }
    assert {"tokenhub.image", "tokenhub.video", "tokenhub.audio", "tokenhub.text"} <= products
    for product in ("tokenhub.image", "tokenhub.video"):
        selected = container.harness_engine.select(
            product, tenant_id="right-hand", user_id="3"
        )
        assert selected.degraded is False, selected.summary()
        assert selected.reason == "active"
        assert selected.source == "database"
        assert selected.profile.product == product
        assert selected.profile.status == "active"
        assert selected.candidates_considered >= 1


def test_lazy_harness_select_bootstraps_missing_product_from_config(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.init_schema()
    engine = HarnessEngine(db, settings.harness_dir)
    selected = engine.select("tokenhub.audio", tenant_id="right-hand", user_id="3")
    assert selected.degraded is False
    assert selected.profile.product == "tokenhub.audio"
    assert selected.reason == "active"
    row = db.fetchone(
        "SELECT product, status FROM product_harness_profile WHERE product = ?",
        ("tokenhub.audio",),
    )
    assert row["product"] == "tokenhub.audio" and row["status"] == "active"


def _image_response(content: str):
    return SimpleNamespace(
        content=content,
        artifact_uri=content.splitlines()[0] if content else "",
        provider="tencent",
        model_version="seedream-image-v5.0-flash",
        metadata={"provider_status": "ok", "degraded": False},
    )


def test_real_image_url_is_not_rejected_by_text_hallucination_rules() -> None:
    gate = QualityGate()
    url = "https://cos.example.test/generated/seedream.png?sign=abc&expires=999#value"
    result = gate.evaluate(
        provider_response=_image_response(url),
        prompt_schema={
            "raw_prompt": "A small blue circle on a plain white background.",
            "subject": "blue circle",
            "scene": "plain white background",
            "action": "a small blue circle on white",
            "negative_constraints": ["音画不同步"],
        },
        profile={},
    )
    assert "文本幻觉/格式错误" not in result.failure_modes, result.details.get("fast_gate")
    assert result.decision == "pass", result.details.get("fast_gate")
    fast = result.details["fast_gate"]
    assert fast["checks"]["keyword_coverage"]["details"]["reason"] == "media_url_output"
    assert fast["checks"]["embedding_similarity"]["details"]["reason"] == "media_url_output"
    assert fast["checks"]["negative_constraints"]["details"]["skipped"] is True


def test_real_text_gibberish_still_fails_text_quality_rules() -> None:
    gate = QualityGate()
    result = gate.evaluate(
        provider_response=_image_response("completely unrelated unrelated gibberish"),
        prompt_schema={
            "raw_prompt": "A small blue circle on a plain white background.",
            "subject": "blue circle",
            "scene": "plain white background",
            "negative_constraints": ["音画不同步"],
        },
        profile={},
    )
    assert "文本幻觉/格式错误" in result.failure_modes
    assert result.decision == "fail"
    assert result.details["fast_gate"]["checks"]["keyword_coverage"]["status"] == "fail"
