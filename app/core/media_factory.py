"""Composition root for optional media node adapters.

Kept outside application/infrastructure package boundaries so infrastructure
adapters can remain independent of application-layer imports.
"""

from __future__ import annotations

from typing import Any

from app.capabilities.media.video.nodes import build_default_nodes
from app.core.config.settings import Settings
from app.domain.ports import ObjectStore, VectorStore
from app.infrastructure.media.doubao_ai import (
    DoubaoEmbeddingAI,
    DoubaoSummaryAI,
    DoubaoVisionCaptionAI,
)
from app.infrastructure.media.adapters import (
    CLIPEmbedding,
    DoubaoVisionCaption,
    FasterWhisperASR,
    HeuristicKeyframeExtractor,
    LearnedKeyframeExtractor,
    HunyuanOCRAdapter,
    OpenAICompatibleOCRAdapter,
    OpenAICompatibleASRAdapter,
    OpenAICompatibleCaptionAdapter,
    OpenAICompatibleSummarizer,
    LLMSummarizer,
    PaddleOCRAdapter,
    PyAvPreprocessor,
    PyAvSceneScanner,
    PySceneDetectScanner,
    Qwen3ASR,
    Qwen3VLEmbedding,
    QwenVLCaption,
    TransNetV2Scanner,
    WeMMCaption,
)


def build_media_nodes(
    object_store: ObjectStore,
    vector_store: VectorStore,
    settings: Settings,
) -> dict[str, Any]:
    nodes = build_default_nodes(object_store, vector_store)
    fallbacks = dict(nodes)

    if settings.preprocess_backend.casefold() == "pyav":
        nodes["preprocess"] = PyAvPreprocessor(fallbacks["preprocess"], settings)

    scene = settings.scene_backend.casefold()
    if scene == "pyscenedetect":
        nodes["scene_detect"] = PySceneDetectScanner(fallbacks["scene_detect"], settings)
    elif scene == "transnetv2":
        nodes["scene_detect"] = TransNetV2Scanner(fallbacks["scene_detect"], settings)
    elif scene == "pyav":
        nodes["scene_detect"] = PyAvSceneScanner(fallbacks["scene_detect"], settings)

    if settings.keyframe_backend.casefold() == "heuristic":
        nodes["keyframe"] = HeuristicKeyframeExtractor(
            fallbacks["keyframe"], settings
        )
    elif settings.keyframe_backend.casefold() == "learned":
        nodes["keyframe"] = LearnedKeyframeExtractor(
            fallbacks["keyframe"], settings
        )

    ocr = settings.ocr_backend.casefold()
    if ocr == "paddleocr":
        nodes["ocr"] = PaddleOCRAdapter(fallbacks["ocr"], settings)
    elif ocr == "hunyuanocr":
        nodes["ocr"] = HunyuanOCRAdapter(fallbacks["ocr"], settings)
    elif ocr == "openai_compatible":
        nodes["ocr"] = OpenAICompatibleOCRAdapter(fallbacks["ocr"], settings)

    asr = settings.asr_backend.casefold()
    if asr == "faster_whisper":
        nodes["asr"] = FasterWhisperASR(fallbacks["asr"], settings)
    elif asr == "qwen3_asr":
        nodes["asr"] = Qwen3ASR(fallbacks["asr"], settings)
    elif asr == "openai_compatible":
        nodes["asr"] = OpenAICompatibleASRAdapter(fallbacks["asr"], settings)

    caption = settings.caption_backend.casefold()
    if caption == "doubao_vision":
        nodes["visual_caption"] = DoubaoVisionCaptionAI(
            fallbacks["visual_caption"], settings
        )
    elif caption == "qwen_vl":
        nodes["visual_caption"] = QwenVLCaption(fallbacks["visual_caption"], settings)
    elif caption == "wemm":
        nodes["visual_caption"] = WeMMCaption(fallbacks["visual_caption"], settings)
    elif caption == "openai_compatible":
        nodes["visual_caption"] = OpenAICompatibleCaptionAdapter(
            fallbacks["visual_caption"], settings
        )

    if settings.summary_backend.casefold() == "llm":
        nodes["summarize_entity"] = DoubaoSummaryAI(
            fallbacks["summarize_entity"], settings
        )
    elif settings.summary_backend.casefold() == "openai_compatible":
        nodes["summarize_entity"] = OpenAICompatibleSummarizer(
            fallbacks["summarize_entity"], settings
        )

    embedding = settings.embedding_backend.casefold()
    if embedding == "qwen3_vl":
        nodes["embedding"] = Qwen3VLEmbedding(fallbacks["embedding"], settings)
    elif embedding == "clip":
        nodes["embedding"] = CLIPEmbedding(fallbacks["embedding"], settings)
    elif embedding == "doubao":
        nodes["embedding"] = DoubaoEmbeddingAI(fallbacks["embedding"], settings)

    return nodes


__all__ = ["build_media_nodes"]
