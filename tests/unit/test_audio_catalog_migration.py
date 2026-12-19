from __future__ import annotations

from pathlib import Path

from app.core.config.settings import Settings
from app.infrastructure.providers.model_registry import load_model_registry

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def test_audio_model_capabilities_are_owned_by_heart(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    audio = [
        entry
        for entry in registry.models
        if entry.task == "audio_generation"
        and entry.vendor in {"mureka", "seed", "seed-ark", "minimax", "elevenlabs", "sonilo"}
    ]
    assert len(audio) == 10
    by_model = {entry.model_name: entry for entry in audio}
    mureka = by_model["mureka-9.5"]
    assert mureka.vendor == "mureka"
    assert mureka.route_key == "mureka:mureka-9.5"
    assert mureka.status == "disabled"
    assert len(mureka.capability_definitions) == 7
    operations = {
        binding.capability.get("officialAudioOperation")
        for definition in mureka.capability_definitions
        for binding in definition.bindings
    }
    assert "mureka.post.lyrics_generate" in operations
    assert all(entry.capability_definitions for entry in audio)
    assert all(entry.route_key == f"{entry.provider}:{entry.model_name}" for entry in audio)
    assert not (ROOT / "configs" / "models" / "registry.audio.json").exists()
    for vendor in {"mureka", "elevenlabs", "minimax", "seed", "seed-ark", "sonilo"}:
        assert (ROOT / "configs" / "models" / f"registry.{vendor}.json").is_file()