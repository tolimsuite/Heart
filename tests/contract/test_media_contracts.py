from __future__ import annotations

from app.capabilities.media.video.nodes import build_default_nodes
from app.domain.ports import MediaNodePort


class _DummyStore:
    pass


def test_video_pipeline_node_names_are_frozen():
    nodes = build_default_nodes(_DummyStore(), _DummyStore())
    assert {
        "preprocess",
        "scene_detect",
        "keyframe",
        "ocr",
        "visual_caption",
        "asr",
        "summarize_entity",
        "embedding",
        "recursive",
    }.issubset(nodes)


def test_media_node_port_contract_exists():
    assert hasattr(MediaNodePort, "run")
    assert hasattr(MediaNodePort, "name")
