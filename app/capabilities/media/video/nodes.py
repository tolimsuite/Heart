"""Pluggable nodes used by the V1 video decomposition pipeline.

Every node is deliberately small and deterministic.  Real ASR / OCR / LLM
providers can be plugged in later by replacing the corresponding node in the
dictionary passed to :class:`app.capabilities.media.video.pipeline.VideoPipeline`.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.domain.ids import new_id, sha256_bytes, sha256_text
from app.domain.ports import ObjectStore, VectorStore


class NodeModel(BaseModel):
    """Base model for node payloads.

    ``extra="allow"`` keeps the schemas forward compatible: an upstream caller
    may add contextual fields without breaking an older node implementation.
    """

    model_config = ConfigDict(extra="allow")

    # Optional, additive observability fields for real backend adapters.
    degraded: bool = False
    backend: str = "mock"
    requested_backend: str | None = None
    degradation_reason: str | None = None


class VideoRef(NodeModel):
    id: str | None = None
    uri: str = ""
    filename: str | None = None
    mime_type: str | None = None
    size_bytes: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class PreprocessInput(NodeModel):
    video: VideoRef
    task_id: str | None = None
    run_id: str | None = None


class PreprocessOutput(NodeModel):
    video_id: str
    uri: str
    filename: str | None = None
    mime_type: str | None = None
    duration_ms: int = 12000
    fps: float = 24.0
    width: int = 1280
    height: int = 720
    scene_count: int = 2
    frame_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)
    metadata_uri: str | None = None
    task_id: str | None = None
    run_id: str | None = None


class Shot(NodeModel):
    index: int
    start_ms: int
    end_ms: int
    description: str = ""


class Scene(NodeModel):
    index: int
    start_ms: int
    end_ms: int
    shots: list[Shot] = Field(default_factory=list)


class SceneDetectOutput(NodeModel):
    video_id: str
    duration_ms: int
    scene_count: int
    scenes: list[Scene] = Field(default_factory=list)


class KeyframeInput(NodeModel):
    task_id: str = ""
    video_id: str = ""
    video_uri: str | None = None
    scenes: list[Scene] = Field(default_factory=list)
    scene_index: int | None = None
    shot: Shot | None = None
    run_id: str | None = None


class KeyframeArtifact(NodeModel):
    artifact_type: Literal["keyframe"] = "keyframe"
    uri: str
    sha256: str
    size_bytes: int
    content_type: str = "application/json"
    metadata: dict[str, Any] = Field(default_factory=dict)


class KeyframeOutput(NodeModel):
    video_id: str
    artifacts: list[KeyframeArtifact] = Field(default_factory=list)


class ASRInput(NodeModel):
    task_id: str = ""
    video_id: str = ""
    scene_index: int = 1
    shot_index: int = 1
    description: str = ""
    audio_uri: str | None = None


class ASROutput(NodeModel):
    asr_text: str
    language: str = "zh"
    confidence: float = 0.92


class OCRInput(NodeModel):
    task_id: str = ""
    video_id: str = ""
    scene_index: int = 1
    shot_index: int = 1
    description: str = ""
    image_uri: str | None = None


class OCROutput(NodeModel):
    ocr_text: str
    blocks: list[str] = Field(default_factory=list)
    confidence: float = 0.9


class VisualCaptionInput(NodeModel):
    task_id: str = ""
    video_id: str = ""
    scene_index: int = 1
    shot_index: int = 1
    description: str = ""
    image_uri: str | None = None


class VisualCaptionOutput(NodeModel):
    caption: str
    confidence: float = 0.9


class SummarizeInput(NodeModel):
    task_id: str = ""
    video_id: str = ""
    scene_index: int = 1
    shot_index: int = 1
    description: str = ""
    caption: str = ""
    asr_text: str = ""
    ocr_text: str = ""


class SummarizeOutput(NodeModel):
    summary: str
    entities: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    quality_score: float = 0.8
    title: str = ""


class EmbeddingInput(NodeModel):
    task_id: str = ""
    video_id: str = ""
    segment_id: str | None = None
    scene_index: int | None = None
    shot_index: int | None = None
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class EmbeddingOutput(NodeModel):
    embedding_id: str
    vector_preview: list[float] = Field(default_factory=list)
    dimensions: int = 0
    text_hash: str = ""


class RecursiveSceneSummary(NodeModel):
    scene_index: int
    summary: str = ""
    shot_count: int = 0
    start_ms: int = 0
    end_ms: int = 0


class RecursiveShotSummary(NodeModel):
    scene_index: int
    shot_index: int
    summary: str = ""
    start_ms: int = 0
    end_ms: int = 0
    segment_id: str | None = None
    quality_score: float = 0.0


class RecursiveInput(NodeModel):
    task: dict[str, Any] = Field(default_factory=dict)
    depth: int | None = None
    max_depth: int | None = None
    scenes: list[RecursiveSceneSummary] = Field(default_factory=list)
    scene_summaries: list[RecursiveSceneSummary] = Field(default_factory=list)
    shots: list[RecursiveShotSummary] = Field(default_factory=list)
    granularity: str = "scene"
    recursive_enabled: bool = True


class RecursiveChildScope(NodeModel):
    scope_type: Literal["scene", "shot", "segment"] = "scene"
    scene_index: int
    shot_index: int | None = None
    segment_id: str | None = None
    reason: str = ""
    summary: str = ""
    shot_count: int = 0
    start_ms: int = 0
    end_ms: int = 0


class RecursiveOutput(NodeModel):
    should_recurse: bool
    child_scopes: list[RecursiveChildScope] = Field(default_factory=list)
    depth: int = 0
    max_depth: int = 2
    reason: str = ""


InputT = TypeVar("InputT", bound=BaseModel)


def _ensure_model(payload: BaseModel | dict[str, Any], schema: type[InputT]) -> InputT:
    if isinstance(payload, schema):
        return payload
    if isinstance(payload, BaseModel):
        payload = payload.model_dump()
    return schema.model_validate(payload)


def _coerce_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _positive_float(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _safe_key_part(value: str) -> str:
    clean = re.sub(r"[^0-9A-Za-z._-]+", "_", value or "unknown")
    return clean.strip("._") or "unknown"


class PipelineNode(ABC):
    """A replaceable unit of work inside the video pipeline."""

    name: ClassVar[str]
    input_schema: ClassVar[type[BaseModel]]
    output_schema: ClassVar[type[BaseModel]]

    @abstractmethod
    def run(self, payload: BaseModel) -> BaseModel:
        """Execute the node and return an instance of ``output_schema``."""

    def execute(self, payload: BaseModel | dict[str, Any]) -> BaseModel:
        """Validate input, run the node and validate its output."""

        model = _ensure_model(payload, self.input_schema)  # type: ignore[arg-type]
        result = self.run(model)
        if isinstance(result, self.output_schema):
            return result
        if isinstance(result, BaseModel):
            result = result.model_dump()
        return self.output_schema.model_validate(result)


class PreprocessNode(PipelineNode):
    """Produce deterministic local preprocessing metadata.

    The metadata JSON is also written to object storage when a store is
    supplied.  The object key includes the run id so reruns never overwrite a
    previous run's metadata object.
    """

    name = "preprocess"
    input_schema = PreprocessInput
    output_schema = PreprocessOutput

    def __init__(self, object_store: ObjectStore | None = None) -> None:
        self.object_store = object_store

    def run(self, payload: PreprocessInput) -> PreprocessOutput:
        payload = _ensure_model(payload, PreprocessInput)
        video = payload.video

        raw = video.model_dump()
        metadata = _coerce_dict(video.metadata)
        metadata_json_value = raw.get("metadata_json")
        if metadata_json_value:
            metadata = {**_coerce_dict(metadata_json_value), **metadata}

        for key in (
            "duration_ms",
            "fps",
            "width",
            "height",
            "scene_count",
            "video_fingerprint",
        ):
            value = raw.get(key)
            if value is not None and key not in metadata:
                metadata[key] = value

        duration_ms = _positive_int(metadata.get("duration_ms"), 12000)
        fps = _positive_float(metadata.get("fps"), 24.0)
        width = _positive_int(metadata.get("width"), 1280)
        height = _positive_int(metadata.get("height"), 720)
        scene_count = _positive_int(metadata.get("scene_count"), 2)
        frame_count = int(round(duration_ms / 1000.0 * fps))
        metadata.setdefault("duration_ms", duration_ms)
        metadata.setdefault("fps", fps)
        metadata.setdefault("width", width)
        metadata.setdefault("height", height)
        metadata.setdefault("scene_count", scene_count)
        metadata.setdefault("frame_count", frame_count)

        video_id = video.id or f"video_{sha256_text(video.uri or video.filename or 'mock')[:12]}"
        output = PreprocessOutput(
            video_id=video_id,
            uri=video.uri,
            filename=video.filename,
            mime_type=video.mime_type,
            duration_ms=duration_ms,
            fps=fps,
            width=width,
            height=height,
            scene_count=scene_count,
            frame_count=frame_count,
            metadata=metadata,
            task_id=payload.task_id,
            run_id=payload.run_id,
        )

        if self.object_store is not None:
            run_key = _safe_key_part(payload.run_id or payload.task_id or new_id("run"))
            key = (
                f"videos/{_safe_key_part(video_id)}/runs/{run_key}/preprocess.json"
            )
            output.metadata_uri = self.object_store.put_json(
                key,
                {
                    "video": {
                        "id": video_id,
                        "uri": video.uri,
                        "filename": video.filename,
                        "mime_type": video.mime_type,
                        "size_bytes": video.size_bytes,
                    },
                    "preprocess": output.model_dump(),
                },
            )
        return output


class SceneDetectNode(PipelineNode):
    """Split a video into two fixed scenes, each with two fixed shots."""

    name = "scene_detect"
    input_schema = PreprocessOutput
    output_schema = SceneDetectOutput

    _SHOT_DESCRIPTIONS = (
        "角色在雨夜街头独自行走",
        "角色停下脚步，望向远处霓虹",
        "角色推门进入街边小店",
        "角色抬头看向路灯与雨幕",
    )

    def run(self, payload: PreprocessOutput) -> SceneDetectOutput:
        payload = _ensure_model(payload, PreprocessOutput)
        duration_ms = max(2, payload.duration_ms)
        scene_count = 2
        scenes: list[Scene] = []

        for scene_offset in range(scene_count):
            scene_start = round(duration_ms * scene_offset / scene_count)
            scene_end = round(duration_ms * (scene_offset + 1) / scene_count)
            shot_span = max(1, scene_end - scene_start)
            shots: list[Shot] = []
            for shot_offset in range(2):
                shot_start = scene_start + round(shot_span * shot_offset / 2)
                shot_end = scene_start + round(shot_span * (shot_offset + 1) / 2)
                description_index = (scene_offset * 2 + shot_offset) % len(
                    self._SHOT_DESCRIPTIONS
                )
                shots.append(
                    Shot(
                        index=shot_offset + 1,
                        start_ms=shot_start,
                        end_ms=shot_end,
                        description=(
                            f"第{scene_offset + 1}场第{shot_offset + 1}镜："
                            f"{self._SHOT_DESCRIPTIONS[description_index]}"
                        ),
                    )
                )
            scenes.append(
                Scene(
                    index=scene_offset + 1,
                    start_ms=scene_start,
                    end_ms=scene_end,
                    shots=shots,
                )
            )

        return SceneDetectOutput(
            video_id=payload.video_id,
            duration_ms=duration_ms,
            scene_count=scene_count,
            scenes=scenes,
        )


class KeyframeNode(PipelineNode):
    """Write deterministic mock keyframe JSON documents to object storage."""

    name = "keyframe"
    input_schema = KeyframeInput
    output_schema = KeyframeOutput

    def __init__(self, object_store: ObjectStore) -> None:
        self.object_store = object_store

    def _iter_shots(self, payload: KeyframeInput) -> list[tuple[int, Shot]]:
        shots: list[tuple[int, Shot]] = []
        if payload.shot is not None:
            shots.append((payload.scene_index or 1, payload.shot))
        for scene in payload.scenes:
            for shot in scene.shots:
                shots.append((scene.index, shot))
        return shots

    def run(self, payload: KeyframeInput) -> KeyframeOutput:
        payload = _ensure_model(payload, KeyframeInput)
        if self.object_store is None:
            raise RuntimeError("KeyframeNode requires an ObjectStore")

        artifacts: list[KeyframeArtifact] = []
        run_part = _safe_key_part(payload.run_id or payload.task_id or new_id("run"))
        video_part = _safe_key_part(payload.video_id or "video")

        for scene_index, shot in self._iter_shots(payload):
            key = (
                f"videos/{video_part}/runs/{run_part}/keyframes/"
                f"scene-{scene_index:02d}-shot-{shot.index:02d}.json"
            )
            content = {
                "kind": "mock_keyframe",
                "video_id": payload.video_id,
                "task_id": payload.task_id,
                "run_id": payload.run_id,
                "scene_index": scene_index,
                "shot_index": shot.index,
                "start_ms": shot.start_ms,
                "end_ms": shot.end_ms,
                "description": shot.description,
            }
            data = json.dumps(content, ensure_ascii=False, indent=2).encode("utf-8")
            uri = self.object_store.put_bytes(key, data, "application/json")
            artifacts.append(
                KeyframeArtifact(
                    uri=uri,
                    sha256=sha256_bytes(data),
                    size_bytes=len(data),
                    metadata={
                        "video_id": payload.video_id,
                        "task_id": payload.task_id,
                        "run_id": payload.run_id,
                        "scene_index": scene_index,
                        "shot_index": shot.index,
                        "start_ms": shot.start_ms,
                        "end_ms": shot.end_ms,
                        "description": shot.description,
                    },
                )
            )
        return KeyframeOutput(video_id=payload.video_id, artifacts=artifacts)


class ASRNode(PipelineNode):
    """Deterministic mock speech recognition node."""

    name = "asr"
    input_schema = ASRInput
    output_schema = ASROutput

    _LINES = (
        "角色在雨夜街头行走",
        "角色停下脚步，望向远处霓虹",
        "角色推门进入街边小店",
        "角色抬头看向路灯与雨幕",
    )

    def run(self, payload: ASRInput) -> ASROutput:
        payload = _ensure_model(payload, ASRInput)
        scene = max(1, int(payload.scene_index))
        shot = max(1, int(payload.shot_index))
        line = self._LINES[((scene - 1) * 2 + (shot - 1)) % len(self._LINES)]
        return ASROutput(
            asr_text=f"第{scene}场第{shot}镜：{line}。",
            language="zh",
            confidence=0.93,
        )


class OCRNode(PipelineNode):
    """Deterministic mock on-screen text / subtitle recognition node."""

    name = "ocr"
    input_schema = OCRInput
    output_schema = OCROutput

    _SUBTITLES = (
        "雨夜，街头只剩脚步声",
        "霓虹灯下，人影忽然停住",
        "小店门口，风铃轻轻作响",
        "路灯闪烁，雨幕低垂",
    )

    def run(self, payload: OCRInput) -> OCROutput:
        payload = _ensure_model(payload, OCRInput)
        scene = max(1, int(payload.scene_index))
        shot = max(1, int(payload.shot_index))
        subtitle = self._SUBTITLES[((scene - 1) * 2 + (shot - 1)) % len(self._SUBTITLES)]
        blocks = [
            f"外景 · 雨夜 · 第{scene}场第{shot}镜",
            f"字幕：{subtitle}",
        ]
        return OCROutput(
            ocr_text="；".join(blocks),
            blocks=blocks,
            confidence=0.9,
        )


class VisualCaptionNode(PipelineNode):
    """Deterministic mock visual-caption node.

    V1 returns the scene description as a placeholder caption. A V2/V3
    adapter can replace it with Doubao Vision / Qwen-VL / WeMM Video without
    changing pipeline callers.
    """

    name = "visual_caption"
    input_schema = VisualCaptionInput
    output_schema = VisualCaptionOutput

    def run(self, payload: VisualCaptionInput) -> VisualCaptionOutput:
        payload = _ensure_model(payload, VisualCaptionInput)
        return VisualCaptionOutput(
            caption=payload.description,
            confidence=0.9,
        )


class SummarizeNode(PipelineNode):
    """Merge ASR, OCR and shot descriptions into a searchable summary."""

    name = "summarize_entity"
    input_schema = SummarizeInput
    output_schema = SummarizeOutput

    def run(self, payload: SummarizeInput) -> SummarizeOutput:
        payload = _ensure_model(payload, SummarizeInput)
        scene = max(1, int(payload.scene_index))
        shot = max(1, int(payload.shot_index))
        prefix = f"第{scene}场第{shot}镜："

        def _strip_shot_prefix(value: str) -> str:
            text = value.strip()
            if text.startswith(prefix):
                return text[len(prefix) :].strip()
            return text

        description_body = _strip_shot_prefix(payload.description)
        asr_body = _strip_shot_prefix(payload.asr_text)
        summary = (
            f"{prefix}{description_body}。"
            f"语音：{asr_body}画面文字：{payload.ocr_text}。"
        )
        combined = " ".join(
            (payload.description, payload.asr_text, payload.ocr_text)
        )
        entity_pool = ("角色", "雨夜", "街头", "霓虹", "小店", "路灯", "雨幕")
        entities = [item for item in entity_pool if item in combined]
        if not entities:
            entities = ["视频片段"]

        keywords = [f"第{scene}场", f"第{shot}镜", *entities]
        quality_score = min(0.97, 0.82 + min(0.12, len(combined) / 500.0))
        return SummarizeOutput(
            summary=summary,
            entities=entities,
            keywords=keywords,
            quality_score=round(quality_score, 4),
            title=f"视频片段 第{scene}场第{shot}镜",
        )


class EmbeddingNode(PipelineNode):
    """Upsert a summary into the injected vector store."""

    name = "embedding"
    input_schema = EmbeddingInput
    output_schema = EmbeddingOutput

    def __init__(self, vector_store: VectorStore) -> None:
        self.vector_store = vector_store

    def run(self, payload: EmbeddingInput) -> EmbeddingOutput:
        payload = _ensure_model(payload, EmbeddingInput)
        embedding_id = new_id("emb")
        text_hash = sha256_text(payload.text)
        metadata = {
            **payload.metadata,
            "task_id": payload.task_id,
            "video_id": payload.video_id,
            "segment_id": payload.segment_id,
            "scene_index": payload.scene_index,
            "shot_index": payload.shot_index,
            "text_hash": text_hash,
        }
        self.vector_store.upsert(embedding_id, payload.text, metadata)
        vector = self.vector_store.embed(payload.text)
        return EmbeddingOutput(
            embedding_id=embedding_id,
            vector_preview=[round(float(value), 8) for value in vector[:8]],
            dimensions=len(vector),
            text_hash=text_hash,
        )


class RecursiveNode(PipelineNode):
    """Decide whether the current decomposition depth can recurse further."""

    name = "recursive"
    input_schema = RecursiveInput
    output_schema = RecursiveOutput

    def run(self, payload: RecursiveInput) -> RecursiveOutput:
        payload = _ensure_model(payload, RecursiveInput)
        task = dict(payload.task or {})
        depth_value = (
            payload.depth
            if payload.depth is not None
            else (task.get("depth") or 0)
        )
        max_depth_value = (
            payload.max_depth
            if payload.max_depth is not None
            else (task.get("max_depth") or 2)
        )
        depth = int(depth_value)
        max_depth = int(max_depth_value)
        if not payload.recursive_enabled:
            return RecursiveOutput(
                should_recurse=False,
                child_scopes=[],
                depth=depth,
                max_depth=max_depth,
                reason="recursive_decompose_disabled",
            )

        if depth >= max_depth:
            return RecursiveOutput(
                should_recurse=False,
                child_scopes=[],
                depth=depth,
                max_depth=max_depth,
                reason=f"已达到最大递归深度 {max_depth}",
            )
        granularity = str(payload.granularity or "scene").strip().casefold()
        if granularity in {"shot", "segment"}:
            shot_items = payload.shots or []
            if not shot_items:
                return RecursiveOutput(
                    should_recurse=False,
                    child_scopes=[],
                    depth=depth,
                    max_depth=max_depth,
                    reason="没有可继续拆解的镜头或片段",
                )
            child_scopes = []
            for shot in shot_items:
                segment_mode = granularity == "segment"
                child_scopes.append(
                    RecursiveChildScope(
                        scope_type="segment" if segment_mode else "shot",
                        scene_index=shot.scene_index,
                        shot_index=shot.shot_index,
                        segment_id=shot.segment_id if segment_mode else None,
                        reason=(
                            f"场景 {shot.scene_index} 镜头 {shot.shot_index} "
                            f"可继续{'片段级' if segment_mode else '镜头级'}递归拆解"
                        ),
                        summary=shot.summary,
                        shot_count=1,
                        start_ms=shot.start_ms,
                        end_ms=shot.end_ms,
                    )
                )
            return RecursiveOutput(
                should_recurse=True,
                child_scopes=child_scopes,
                depth=depth,
                max_depth=max_depth,
                reason=(
                    f"depth={depth} < max_depth={max_depth}，"
                    f"可生成{'片段级' if granularity == 'segment' else '镜头级'}子任务"
                ),
            )

        scene_items = payload.scenes or payload.scene_summaries
        if not scene_items:
            return RecursiveOutput(
                should_recurse=False,
                child_scopes=[],
                depth=depth,
                max_depth=max_depth,
                reason="没有可继续拆解的场景",
            )

        child_scopes = [
            RecursiveChildScope(
                scope_type="scene",
                scene_index=scene.scene_index,
                reason=(
                    f"场景 {scene.scene_index} 包含 {scene.shot_count} 个镜头，"
                    "可继续进行场景级递归拆解"
                ),
                summary=scene.summary,
                shot_count=scene.shot_count,
                start_ms=scene.start_ms,
                end_ms=scene.end_ms,
            )
            for scene in scene_items
        ]
        return RecursiveOutput(
            should_recurse=True,
            child_scopes=child_scopes,
            depth=depth,
            max_depth=max_depth,
            reason=f"depth={depth} < max_depth={max_depth}，可生成场景级子任务",
        )


def build_default_nodes(
    object_store: ObjectStore,
    vector_store: VectorStore,
) -> dict[str, PipelineNode]:
    """Build the default V1 node registry used by ``VideoPipeline``."""

    nodes: list[PipelineNode] = [
        PreprocessNode(object_store),
        SceneDetectNode(),
        KeyframeNode(object_store),
        OCRNode(),
        VisualCaptionNode(),
        ASRNode(),
        SummarizeNode(),
        EmbeddingNode(vector_store),
        RecursiveNode(),
    ]
    return {node.name: node for node in nodes}


__all__ = [
    "ASRInput",
    "ASRNode",
    "ASROutput",
    "EmbeddingInput",
    "EmbeddingNode",
    "EmbeddingOutput",
    "KeyframeArtifact",
    "KeyframeInput",
    "KeyframeNode",
    "KeyframeOutput",
    "NodeModel",
    "OCRInput",
    "OCRNode",
    "OCROutput",
    "VisualCaptionInput",
    "VisualCaptionNode",
    "VisualCaptionOutput",
    "PipelineNode",
    "PreprocessInput",
    "PreprocessNode",
    "PreprocessOutput",
    "RecursiveChildScope",
    "RecursiveInput",
    "RecursiveNode",
    "RecursiveOutput",
    "RecursiveSceneSummary",
    "Scene",
    "SceneDetectNode",
    "SceneDetectOutput",
    "Shot",
    "SummarizeInput",
    "SummarizeNode",
    "SummarizeOutput",
    "VideoRef",
    "build_default_nodes",
]
