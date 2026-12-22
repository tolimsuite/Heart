"""Orchestration for the V1 video repeated-decomposition pipeline."""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from typing import Any, Protocol

from app.domain.ids import iso_now, new_id
from app.domain.ports import AuditPort, DatabasePort, ObjectStore, VectorStore
from app.core.observability.logging import log_event, set_trace_id
from app.capabilities.media.video.nodes import (
    ASRInput,
    ASRNode,
    EmbeddingInput,
    EmbeddingNode,
    KeyframeInput,
    KeyframeNode,
    OCRInput,
    PipelineNode,
    PreprocessInput,
    PreprocessNode,
    RecursiveInput,
    RecursiveNode,
    RecursiveSceneSummary,
    RecursiveShotSummary,
    Scene,
    SceneDetectOutput,
    SummarizeInput,
    VideoRef,
    VisualCaptionInput,
    VisualCaptionNode,
    build_default_nodes,
)


PIPELINE_VERSION = "video-pipeline-v1"


class MemoryServiceLike(Protocol):
    """Structural protocol for the injected memory service."""

    def write(self, **kwargs: Any) -> Any:
        ...


@dataclass
class _MemoryWriteOutcome:
    written: bool
    memory_id: str | None
    decision: str | None
    similarity: float | None
    raw: Any


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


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


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _average_vectors(vectors: list[list[float]]) -> list[float]:
    usable = [vector for vector in vectors if vector]
    if not usable:
        return []
    dimensions = min(len(vector) for vector in usable)
    return [
        round(sum(vector[index] for vector in usable) / len(usable), 8)
        for index in range(dimensions)
    ]


class VideoPipeline:
    """Run the fixed V1 chain and persist versioned decomposition records."""

    def __init__(
        self,
        db: DatabasePort,
        object_store: ObjectStore,
        vector_store: VectorStore,
        memory_service: MemoryServiceLike,
        audit: AuditPort | None = None,
        nodes: dict[str, PipelineNode] | list[PipelineNode] | None = None,
        quality_gate: Any | None = None,
        deduplicator: Any | None = None,
        settings: Any | None = None,
        policy_engine: Any | None = None,
    ) -> None:
        self.db = db
        self.object_store = object_store
        self.vector_store = vector_store
        self.memory_service = memory_service
        self.audit = audit
        if quality_gate is None and nodes is not None and not isinstance(
            nodes, (dict, list)
        ):
            # Preserve compatibility for callers that treated the last
            # positional slot as quality_gate before nodes was introduced.
            quality_gate = nodes
            nodes = None
        self.quality_gate = quality_gate
        self.deduplicator = deduplicator
        self.settings = settings
        self.policy_engine = policy_engine
        self.nodes = build_default_nodes(object_store, vector_store)
        if nodes:
            if isinstance(nodes, dict):
                self.nodes.update(nodes)
            else:
                self.nodes.update({node.name: node for node in nodes})
        self._degradation_events: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def run(
        self,
        task: dict[str, Any],
        video: dict[str, Any],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        options = dict(options or {})
        if not isinstance(task, dict) or not task.get("id"):
            raise ValueError("task['id'] is required")
        if not isinstance(video, dict):
            raise ValueError("video must be a dict")

        task_id = str(task["id"])
        video = self._normalize_video(video)
        video_id = str(video.get("id") or "")
        if not video_id:
            raise ValueError("video['id'] is required")

        tenant_id = str(task.get("tenant_id") or video.get("tenant_id") or "tenant_demo")
        user_id = str(task.get("user_id") or video.get("user_id") or "user_demo")
        try:
            set_trace_id(str(task.get("trace_id") or task_id))
        except Exception:
            pass
        depth = int(task.get("depth") or 0)
        parent_task_id = task.get("parent_task_id")
        pipeline_version = str(
            options.get("pipeline_version")
            or task.get("pipeline_version")
            or PIPELINE_VERSION
        )
        run_id = str(options.get("run_id") or new_id("vrun"))
        scope = self._resolve_scope(task, options)
        scope = self._expand_scope(scope, video_id, task)
        memory_scope = str(options.get("memory_scope") or task.get("memory_scope") or "project")
        video_metadata = video.get("metadata") or {}
        project_id = (
            task.get("project_id")
            or options.get("project_id")
            or scope.get("project_id")
            or video.get("project_id")
            or video_metadata.get("project_id")
        )
        canvas_id = (
            task.get("canvas_id")
            or options.get("canvas_id")
            or scope.get("canvas_id")
            or video.get("canvas_id")
            or video_metadata.get("canvas_id")
        )
        video_fingerprint = self._resolve_video_fingerprint(task, video, options)
        video_fingerprint_info = video.get("video_fingerprint_info") or video_fingerprint
        if video_fingerprint:
            video.setdefault("metadata", {})
            video["metadata"].setdefault("video_fingerprint", video_fingerprint)

        self._audit(
            "video_pipeline.started",
            tenant_id=tenant_id,
            user_id=user_id,
            trace_id=str(task.get("trace_id") or task_id),
            resource_id=task_id,
            detail={
                "video_id": video_id,
                "depth": depth,
                "scope": scope,
                "pipeline_version": pipeline_version,
                "run_id": run_id,
            },
        )
        log_event(
            "video_pipeline.started",
            task_id=task_id,
            video_id=video_id,
            depth=depth,
            run_id=run_id,
        )

        try:
            result = self._run_pipeline(
                task=task,
                video=video,
                options=options,
                task_id=task_id,
                video_id=video_id,
                tenant_id=tenant_id,
                user_id=user_id,
                depth=depth,
                parent_task_id=parent_task_id,
                pipeline_version=pipeline_version,
                run_id=run_id,
                scope=scope,
                memory_scope=memory_scope,
                project_id=project_id,
                canvas_id=canvas_id,
                video_fingerprint=video_fingerprint,
            )
        except Exception as exc:
            self._audit(
                "video_pipeline.failed",
                tenant_id=tenant_id,
                user_id=user_id,
                trace_id=str(task.get("trace_id") or task_id),
                resource_id=task_id,
                status="error",
                detail={"video_id": video_id, "error": str(exc), "run_id": run_id},
            )
            log_event(
                "video_pipeline.failed",
                level="error",
                task_id=task_id,
                video_id=video_id,
                error_type=type(exc).__name__,
            )
            raise

        self._audit(
            "video_pipeline.succeeded",
            tenant_id=tenant_id,
            user_id=user_id,
            trace_id=str(task.get("trace_id") or task_id),
            resource_id=task_id,
            detail={
                "video_id": video_id,
                "run_id": run_id,
                "counts": result["counts"],
            },
        )
        log_event(
            "video_pipeline.completed",
            task_id=task_id,
            video_id=video_id,
            status=result.get("status"),
            run_id=run_id,
        )
        return result

    # ------------------------------------------------------------------
    # Pipeline internals
    # ------------------------------------------------------------------
    def _run_pipeline(
        self,
        *,
        task: dict[str, Any],
        video: dict[str, Any],
        options: dict[str, Any],
        task_id: str,
        video_id: str,
        tenant_id: str,
        user_id: str,
        depth: int,
        parent_task_id: Any,
        pipeline_version: str,
        run_id: str,
        scope: dict[str, Any],
        memory_scope: str,
        project_id: Any,
        canvas_id: Any,
        video_fingerprint: str | None,
    ) -> dict[str, Any]:
        self._degradation_events = []
        video_fingerprint_info = video.get("video_fingerprint_info") or video_fingerprint
        preprocess = self._execute(
            "preprocess",
            PreprocessInput(
                video=VideoRef.model_validate(video),
                task_id=task_id,
                run_id=run_id,
            ),
        )
        scene_result = self._execute("scene_detect", preprocess)
        if not isinstance(scene_result, SceneDetectOutput):
            raise TypeError("scene_detect node did not return SceneDetectOutput")

        scenes = self._filter_scenes(scene_result.scenes, scope)
        self._upsert_decomposition(
            task_id,
            video_id,
            {
                "pipeline_version": pipeline_version,
                "run_id": run_id,
                "depth": depth,
                "parent_task_id": parent_task_id,
                "scope": scope,
                "video_fingerprint": video_fingerprint,
                "video": {
                    "id": video_id,
                    "uri": video.get("uri"),
                    "filename": video.get("filename"),
                    "mime_type": video.get("mime_type"),
                },
                "preprocess": preprocess.model_dump(),
                "video_id": video_id,
                "uri": preprocess.uri,
                "filename": preprocess.filename,
                "metadata": preprocess.metadata,
                "duration_ms": preprocess.duration_ms,
                "fps": preprocess.fps,
                "width": preprocess.width,
                "height": preprocess.height,
                "scene_count": len(scenes),
                "scene_indices": [scene.index for scene in scenes],
            },
        )

        sequence = 0
        segment_count = 0
        artifact_count = 0
        memory_written = 0
        memory_duplicates = 0
        memory_skipped = 0
        quality_gate_failed = 0
        quality_gate_suspect = 0
        quality_gate_passed = 0
        quality_evaluations_preview: list[dict[str, Any]] = []
        duplicate_details: list[dict[str, Any]] = []
        segments_preview: list[dict[str, Any]] = []
        artifacts_preview: list[dict[str, Any]] = []
        shot_quality_scores: list[float] = []
        scene_quality_scores: list[float] = []
        scene_summaries: list[RecursiveSceneSummary] = []
        shot_scope_summaries: list[RecursiveShotSummary] = []
        semantic_duplicate_details: list[dict[str, Any]] = []
        semantic_duplicate_count = 0
        scene_preview_by_id: dict[str, dict[str, Any]] = {}

        for scene in scenes:
            sequence += 1
            scene_segment_id = new_id("seg")
            scene_metadata = {
                "scene_index": scene.index,
                "shot_count": len(scene.shots),
                "pipeline_version": pipeline_version,
                "run_id": run_id,
                "depth": depth,
            }
            self._insert_segment(
                segment_id=scene_segment_id,
                tenant_id=tenant_id,
                video_id=video_id,
                task_id=task_id,
                parent_segment_id=None,
                segment_type="scene",
                sequence=sequence,
                start_ms=scene.start_ms,
                end_ms=scene.end_ms,
                metadata=scene_metadata,
            )
            segment_count += 1
            self._write_segment_lineage(
                tenant_id=tenant_id,
                segment_id=scene_segment_id,
                video_id=video_id,
                task_id=task_id,
                metadata={"segment_type": "scene", "scene_index": scene.index},
            )
            scene_preview = {
                "id": scene_segment_id,
                "segment_type": "scene",
                "scene_index": scene.index,
                "shot_index": None,
                "sequence": sequence,
                "start_ms": scene.start_ms,
                "end_ms": scene.end_ms,
                "summary": "",
                "quality_score": 0.0,
            }
            segments_preview.append(scene_preview)
            scene_preview_by_id[scene_segment_id] = scene_preview

            shot_texts: list[str] = []
            shot_summaries: list[str] = []
            shot_asr: list[str] = []
            shot_ocr: list[str] = []
            shot_entities: list[str] = []
            shot_keywords: list[str] = []
            shot_vectors: list[list[float]] = []
            shot_segment_ids: list[str] = []

            for shot in scene.shots:
                sequence += 1
                shot_segment_id = new_id("seg")

                keyframe_result = self._execute(
                    "keyframe",
                    KeyframeInput(
                        task_id=task_id,
                        video_id=video_id,
                        video_uri=preprocess.uri,
                        scene_index=scene.index,
                        shot=shot,
                        run_id=run_id,
                    ),
                )
                if not keyframe_result.artifacts:
                    raise RuntimeError(
                        f"keyframe node returned no artifact for scene {scene.index} shot {shot.index}"
                    )
                keyframe = keyframe_result.artifacts[0]
                artifact_id = new_id("art")
                self._insert_artifact(
                    artifact_id=artifact_id,
                    tenant_id=tenant_id,
                    task_id=task_id,
                    video_id=video_id,
                    segment_id=shot_segment_id,
                    artifact_type=keyframe.artifact_type,
                    uri=keyframe.uri,
                    sha256=keyframe.sha256,
                    size_bytes=keyframe.size_bytes,
                    metadata=keyframe.metadata,
                )
                artifact_count += 1
                artifacts_preview.append(
                    {
                        "id": artifact_id,
                        "artifact_type": keyframe.artifact_type,
                        "uri": keyframe.uri,
                        "sha256": keyframe.sha256,
                        "size_bytes": keyframe.size_bytes,
                        "scene_index": scene.index,
                        "shot_index": shot.index,
                        "segment_id": shot_segment_id,
                    }
                )

                asr_result = self._execute(
                    "asr",
                    ASRInput(
                        task_id=task_id,
                        video_id=video_id,
                        scene_index=scene.index,
                        shot_index=shot.index,
                        description=shot.description,
                        audio_uri=preprocess.uri,
                    ),
                )
                ocr_result = self._execute(
                    "ocr",
                    OCRInput(
                        task_id=task_id,
                        video_id=video_id,
                        scene_index=scene.index,
                        shot_index=shot.index,
                        description=shot.description,
                        image_uri=keyframe.uri,
                    ),
                )
                caption_result = self._execute(
                    "visual_caption",
                    VisualCaptionInput(
                        task_id=task_id,
                        video_id=video_id,
                        scene_index=scene.index,
                        shot_index=shot.index,
                        description=shot.description,
                        image_uri=keyframe.uri,
                    ),
                )
                summary_result = self._execute(
                    "summarize_entity",
                    SummarizeInput(
                        task_id=task_id,
                        video_id=video_id,
                        scene_index=scene.index,
                        shot_index=shot.index,
                        description=shot.description,
                        caption=caption_result.caption,
                        asr_text=asr_result.asr_text,
                        ocr_text=ocr_result.ocr_text,
                    ),
                )
                semantic_dedup_decision: Any | None = None
                semantic_enabled = True
                semantic_duplicate_threshold = 0.92
                semantic_suspect_threshold = 0.78
                if self.settings is not None:
                    semantic_enabled = bool(
                        getattr(self.settings, "semantic_dedup_enabled", True)
                    )
                    try:
                        semantic_duplicate_threshold = float(
                            getattr(
                                self.settings,
                                "semantic_dedup_duplicate_threshold",
                                0.92,
                            )
                        )
                        semantic_suspect_threshold = float(
                            getattr(
                                self.settings,
                                "semantic_dedup_suspect_threshold",
                                0.78,
                            )
                        )
                    except (TypeError, ValueError):
                        pass
                if self.policy_engine is not None:
                    try:
                        policy_cfg = self.policy_engine.get_effective_config("dedup", tenant_id)
                        if isinstance(policy_cfg, dict):
                            if policy_cfg.get("semantic_duplicate_threshold") is not None:
                                semantic_duplicate_threshold = float(policy_cfg["semantic_duplicate_threshold"])
                            if policy_cfg.get("semantic_suspect_threshold") is not None:
                                semantic_suspect_threshold = float(policy_cfg["semantic_suspect_threshold"])
                    except Exception:
                        pass
                if semantic_enabled and summary_result.summary.strip():
                    try:
                        if self.deduplicator is not None and hasattr(
                            self.deduplicator, "check_semantic_segment"
                        ):
                            semantic_dedup_decision = (
                                self.deduplicator.check_semantic_segment(
                                    summary_result.summary,
                                    tenant_id,
                                    shot_segment_id,
                                    video_id=video_id,
                                    project_id=project_id,
                                    canvas_id=canvas_id,
                                    memory_type="artifact_memory",
                                    start_ms=shot.start_ms,
                                    threshold_duplicate=semantic_duplicate_threshold,
                                    threshold_suspect=semantic_suspect_threshold,
                                )
                            )
                        else:
                            from app.capabilities.media.dedup.semantic import (
                                check_semantic_segment,
                            )

                            semantic_dedup_decision = check_semantic_segment(
                                self.db,
                                self.vector_store,
                                None,
                                text=summary_result.summary,
                                tenant_id=tenant_id,
                                segment_id=shot_segment_id,
                                video_id=video_id,
                                project_id=project_id,
                                canvas_id=canvas_id,
                                memory_type="artifact_memory",
                                start_ms=shot.start_ms,
                                threshold_duplicate=semantic_duplicate_threshold,
                                threshold_suspect=semantic_suspect_threshold,
                            )
                    except Exception:
                        semantic_dedup_decision = None
                if (
                    semantic_dedup_decision is not None
                    and semantic_dedup_decision.decision
                    in {"duplicate", "suspected_duplicate"}
                ):
                    semantic_duplicate_count += 1
                    semantic_duplicate_details.append(
                        {
                            "segment_id": shot_segment_id,
                            "scene_index": scene.index,
                            "shot_index": shot.index,
                            "decision": semantic_dedup_decision.decision,
                            "similarity": semantic_dedup_decision.similarity,
                            "candidate_segment_id": semantic_dedup_decision.candidate_id,
                            "relation_id": semantic_dedup_decision.relation_id,
                        }
                    )
                quality_evaluation = self._evaluate_decomposition_quality(
                    text=summary_result.summary,
                    metadata={
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "trace_id": str(task.get("trace_id") or task_id),
                        "video_id": video_id,
                        "task_id": task_id,
                        "segment_id": shot_segment_id,
                        "scene_index": scene.index,
                        "shot_index": shot.index,
                        "start_ms": shot.start_ms,
                        "end_ms": shot.end_ms,
                        "summary": summary_result.summary,
                        "summary_quality_score": summary_result.quality_score,
                        "quality_score": summary_result.quality_score,
                        "segment_count": len(scene.shots),
                        "avg_quality": summary_result.quality_score,
                        "empty_ratio": 0.0,
                        "pipeline_version": pipeline_version,
                        "run_id": run_id,
                        "video_fingerprint": video_fingerprint_info,
                    },
                    fallback_score=summary_result.quality_score,
                )
                quality_evaluation_id: str | None = None
                gate_decision: str | None = None
                if quality_evaluation is not None:
                    gate_decision = str(quality_evaluation["decision"])
                    quality_evaluation_id = self._persist_quality_evaluation(
                        tenant_id=tenant_id,
                        task_id=task_id,
                        segment_id=shot_segment_id,
                        evaluation=quality_evaluation,
                        metadata={
                            "scene_index": scene.index,
                            "shot_index": shot.index,
                        "video_fingerprint": video_fingerprint_info,
                        },
                    )
                    if gate_decision == "fail":
                        quality_gate_failed += 1
                    elif gate_decision == "suspect":
                        quality_gate_suspect += 1
                    else:
                        quality_gate_passed += 1
                    quality_evaluations_preview.append(
                        {
                            "id": quality_evaluation_id,
                            "segment_id": shot_segment_id,
                            "scene_index": scene.index,
                            "shot_index": shot.index,
                            "decision": gate_decision,
                            "quality_score": quality_evaluation["quality_score"],
                            "failure_modes": quality_evaluation["failure_modes"],
                        }
                    )
                embedding_result = self._execute(
                    "embedding",
                    EmbeddingInput(
                        task_id=task_id,
                        video_id=video_id,
                        segment_id=shot_segment_id,
                        scene_index=scene.index,
                        shot_index=shot.index,
                        text=summary_result.summary,
                        metadata={
                            "keywords": summary_result.keywords,
                            "depth": depth,
                            "pipeline_version": pipeline_version,
                            "tenant_id": tenant_id,
                            "user_id": user_id,
                            "project_id": project_id,
                            "canvas_id": canvas_id,
                            "memory_type": "artifact_memory",
                        },
                    ),
                )

                shot_metadata = {
                    "scene_index": scene.index,
                    "shot_index": shot.index,
                    "keyframe_artifact_id": artifact_id,
                    "keyframe_uri": keyframe.uri,
                    "embedding_id": embedding_result.embedding_id,
                    "keywords": summary_result.keywords,
                    "pipeline_version": pipeline_version,
                    "run_id": run_id,
                    "depth": depth,
                }
                if gate_decision is not None:
                    shot_metadata["gate_decision"] = gate_decision
                if quality_evaluation_id is not None:
                    shot_metadata["quality_evaluation_id"] = quality_evaluation_id
                if video_fingerprint:
                    shot_metadata["video_fingerprint"] = video_fingerprint
                if semantic_dedup_decision is not None:
                    shot_metadata["semantic_dedup_decision"] = (
                        semantic_dedup_decision.decision
                    )
                    shot_metadata["semantic_dedup_similarity"] = (
                        semantic_dedup_decision.similarity
                    )
                    if semantic_dedup_decision.candidate_id:
                        shot_metadata["semantic_duplicate_of_segment_id"] = (
                            semantic_dedup_decision.candidate_id
                        )
                    if semantic_dedup_decision.relation_id:
                        shot_metadata["semantic_dedup_relation_id"] = (
                            semantic_dedup_decision.relation_id
                        )
                self._insert_segment(
                    segment_id=shot_segment_id,
                    tenant_id=tenant_id,
                    video_id=video_id,
                    task_id=task_id,
                    parent_segment_id=scene_segment_id,
                    segment_type="shot",
                    sequence=sequence,
                    start_ms=shot.start_ms,
                    end_ms=shot.end_ms,
                    text=summary_result.summary,
                    summary=summary_result.summary,
                    entities=summary_result.entities,
                    asr_text=asr_result.asr_text,
                    ocr_text=ocr_result.ocr_text,
                    embedding=embedding_result.vector_preview,
                    quality_score=summary_result.quality_score,
                    metadata=shot_metadata,
                )
                segment_count += 1
                self._write_segment_lineage(
                    tenant_id=tenant_id,
                    segment_id=shot_segment_id,
                    video_id=video_id,
                    task_id=task_id,
                    metadata={
                        "segment_type": "shot",
                        "scene_index": scene.index,
                        "shot_index": shot.index,
                    },
                )

                shot_scope_summaries.append(
                    RecursiveShotSummary(
                        scene_index=scene.index,
                        shot_index=shot.index,
                        summary=summary_result.summary,
                        start_ms=shot.start_ms,
                        end_ms=shot.end_ms,
                        segment_id=shot_segment_id,
                        quality_score=summary_result.quality_score,
                    )
                )

                memory_outcome: _MemoryWriteOutcome | None = None
                if gate_decision == "fail":
                    memory_skipped += 1
                else:
                    memory_metadata = {
                        "video_id": video_id,
                        "task_id": task_id,
                        "trace_id": task.get("trace_id"),
                        "batch_id": task_id,
                        "segment_id": shot_segment_id,
                        "scene_index": scene.index,
                        "shot_index": shot.index,
                        "keyframe_artifact_id": artifact_id,
                        "embedding_id": embedding_result.embedding_id,
                        "pipeline_version": pipeline_version,
                        "run_id": run_id,
                    }
                    memory_metadata["quality_decision"] = gate_decision or "pass"
                    memory_metadata["confidence"] = (
                        quality_evaluation["quality_score"]
                        if quality_evaluation is not None
                        else summary_result.quality_score
                    )
                    if gate_decision is not None:
                        memory_metadata["gate_decision"] = gate_decision
                    if quality_evaluation_id is not None:
                        memory_metadata["quality_evaluation_id"] = quality_evaluation_id
                    if video_fingerprint:
                        memory_metadata["video_fingerprint"] = video_fingerprint_info
                    memory_outcome = self._write_memory(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        content=summary_result.summary,
                        memory_type="artifact_memory",
                        source_type="segment",
                        source_id=shot_segment_id,
                        metadata=memory_metadata,
                        title=summary_result.title,
                        keywords=summary_result.keywords,
                        quality_score=(
                            quality_evaluation["quality_score"]
                            if quality_evaluation is not None
                            else summary_result.quality_score
                        ),
                        importance=0.45 if gate_decision == "suspect" else 0.6,
                        scope=memory_scope,
                        project_id=project_id,
                        canvas_id=canvas_id,
                        task_id=task_id,
                    )
                    if memory_outcome.written:
                        memory_written += 1
                    else:
                        memory_skipped += 1
                    if (
                        memory_outcome.decision
                        and memory_outcome.decision.lower() != "unique"
                    ):
                        memory_duplicates += 1
                        duplicate_details.append(
                            {
                                "segment_id": shot_segment_id,
                                "scene_index": scene.index,
                                "shot_index": shot.index,
                                "decision": memory_outcome.decision,
                                "similarity": memory_outcome.similarity,
                                "memory_id": memory_outcome.memory_id,
                            }
                        )

                if memory_outcome is not None and memory_outcome.memory_id:
                    shot_metadata["memory_id"] = memory_outcome.memory_id
                    if memory_outcome.decision:
                        shot_metadata["dedup_decision"] = memory_outcome.decision
                    self._update_segment_metadata(shot_segment_id, shot_metadata)
                    self._ensure_lineage(
                        tenant_id=tenant_id,
                        child_type="memory",
                        child_id=memory_outcome.memory_id,
                        parent_type="segment",
                        parent_id=shot_segment_id,
                        relation="derived_from",
                        depth=1,
                        metadata={"task_id": task_id, "video_id": video_id},
                    )
                    self._ensure_lineage(
                        tenant_id=tenant_id,
                        child_type="memory",
                        child_id=memory_outcome.memory_id,
                        parent_type="task",
                        parent_id=task_id,
                        relation="produced_by",
                        depth=1,
                        metadata={"segment_id": shot_segment_id, "video_id": video_id},
                    )

                shot_texts.append(summary_result.summary)
                shot_summaries.append(summary_result.summary)
                shot_asr.append(asr_result.asr_text)
                shot_ocr.append(ocr_result.ocr_text)
                shot_entities.extend(summary_result.entities)
                shot_keywords.extend(summary_result.keywords)
                shot_vectors.append(embedding_result.vector_preview)
                shot_segment_ids.append(shot_segment_id)
                shot_quality_scores.append(summary_result.quality_score)

                segments_preview.append(
                    {
                        "id": shot_segment_id,
                        "segment_type": "shot",
                        "scene_index": scene.index,
                        "shot_index": shot.index,
                        "sequence": sequence,
                        "start_ms": shot.start_ms,
                        "end_ms": shot.end_ms,
                        "summary": summary_result.summary,
                        "quality_score": summary_result.quality_score,
                        "memory_id": (
                            memory_outcome.memory_id if memory_outcome else None
                        ),
                        "gate_decision": gate_decision,
                    }
                )

            scene_text = "\n".join(shot_texts)
            scene_summary = "；".join(shot_summaries)
            scene_entities = list(dict.fromkeys(shot_entities))
            scene_keywords = list(dict.fromkeys(shot_keywords))
            scene_quality = (
                round(sum(shot_quality_scores[-len(scene.shots) :]) / len(scene.shots), 4)
                if scene.shots
                else 0.0
            )
            scene_quality_scores.append(scene_quality)
            scene_metadata.update(
                {
                    "shot_segment_ids": shot_segment_ids,
                    "keywords": scene_keywords,
                }
            )
            self._update_scene_segment(
                segment_id=scene_segment_id,
                text=scene_text,
                summary=scene_summary,
                entities=scene_entities,
                asr_text="\n".join(shot_asr),
                ocr_text="\n".join(shot_ocr),
                embedding=_average_vectors(shot_vectors),
                quality_score=scene_quality,
                metadata=scene_metadata,
            )
            preview = scene_preview_by_id[scene_segment_id]
            preview["summary"] = scene_summary
            preview["quality_score"] = scene_quality

            scene_summaries.append(
                RecursiveSceneSummary(
                    scene_index=scene.index,
                    summary=scene_summary,
                    shot_count=len(scene.shots),
                    start_ms=scene.start_ms,
                    end_ms=scene.end_ms,
                )
            )

        max_depth = _coerce_int(options.get("max_depth") or task.get("max_depth")) or 2
        recursive_granularity = str(
            options.get("recursive_granularity")
            or options.get("granularity")
            or options.get("recursion_level")
            or task.get("recursive_granularity")
            or "scene"
        ).strip().casefold()
        recursive_enabled = True
        if self.settings is not None:
            recursive_enabled = bool(
                getattr(self.settings, "recursive_decompose_enabled", True)
            )
        recursive_result = self._execute(
            "recursive",
            RecursiveInput(
                task=task,
                depth=depth,
                max_depth=max_depth,
                scenes=scene_summaries,
                shots=shot_scope_summaries,
                granularity=recursive_granularity,
                recursive_enabled=recursive_enabled,
            ),
        )
        recursive_plan = recursive_result.model_dump()

        previous_task_id = parent_task_id
        if not previous_task_id:
            previous_row = self.db.fetchone(
                """
                SELECT id FROM task_run
                 WHERE video_id = ? AND task_type = 'video_decompose' AND id != ?
                 ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (video_id, task_id),
            )
            previous_task_id = previous_row["id"] if previous_row else None
        reused_segment_ids: list[str] = []
        if previous_task_id:
            previous_segments = self.db.fetchall(
                "SELECT id, segment_type, metadata_json FROM segment "
                "WHERE task_id = ? AND video_id = ?",
                (previous_task_id, video_id),
            )
            selected_scene_indices = {scene.index for scene in scenes}
            selected_shot_keys = {
                (scene.index, shot.index)
                for scene in scenes
                for shot in scene.shots
            }
            for row in previous_segments:
                metadata = _coerce_dict(row.get("metadata_json"))
                scene_index = _coerce_int(metadata.get("scene_index"))
                shot_index = _coerce_int(metadata.get("shot_index"))
                if row.get("segment_type") == "scene":
                    is_reused = scene_index not in selected_scene_indices
                else:
                    is_reused = (scene_index, shot_index) not in selected_shot_keys
                if is_reused:
                    reused_segment_ids.append(str(row["id"]))
        reused_segment_count = len(reused_segment_ids)
        recomputed_segment_count = segment_count

        counts = {
            "segments": segment_count,
            "artifacts": artifact_count,
            "memory_written": memory_written,
            "memory_duplicates": memory_duplicates,
            "memory_skipped": memory_skipped,
            "quality_gate_failed": quality_gate_failed,
            "quality_gate_suspect": quality_gate_suspect,
            "quality_gate_passed": quality_gate_passed,
            "quality_failed": quality_gate_failed,
            "quality_suspect": quality_gate_suspect,
            "scenes": len(scenes),
            "shots": len(shot_quality_scores),
            "semantic_duplicates": semantic_duplicate_count,
            "recomputed_segments": recomputed_segment_count,
            "reused_segments": reused_segment_count,
        }
        quality_summary = {
            "average_score": (
                round(sum(shot_quality_scores) / len(shot_quality_scores), 4)
                if shot_quality_scores
                else 0.0
            ),
            "min_score": min(shot_quality_scores) if shot_quality_scores else 0.0,
            "max_score": max(shot_quality_scores) if shot_quality_scores else 0.0,
            "scene_scores": scene_quality_scores,
            "shot_count": len(shot_quality_scores),
            "video_id": video_id,
            "duration_ms": preprocess.duration_ms,
            "fps": preprocess.fps,
            "width": preprocess.width,
            "height": preprocess.height,
            "scene_count": len(scenes),
            "scene_indices": [scene.index for scene in scenes],
            "pipeline_version": pipeline_version,
            "run_id": run_id,
            "depth": depth,
            "scope": scope,
            "preprocess": preprocess.model_dump(),
            "recursive_plan": recursive_plan,
            "quality_gate": {
                "passed": quality_gate_passed,
                "suspect": quality_gate_suspect,
                "failed": quality_gate_failed,
            },
        }

        self._upsert_decomposition(
            task_id,
            video_id,
            {
                "pipeline_version": pipeline_version,
                "run_id": run_id,
                "depth": depth,
                "parent_task_id": parent_task_id,
                "scope": scope,
                "video_fingerprint": video_fingerprint,
                "video": {
                    "id": video_id,
                    "uri": video.get("uri"),
                    "filename": video.get("filename"),
                    "mime_type": video.get("mime_type"),
                },
                "preprocess": preprocess.model_dump(),
                "video_id": video_id,
                "uri": preprocess.uri,
                "filename": preprocess.filename,
                "metadata": preprocess.metadata,
                "duration_ms": preprocess.duration_ms,
                "fps": preprocess.fps,
                "width": preprocess.width,
                "height": preprocess.height,
                "scene_count": len(scenes),
                "scene_indices": [scene.index for scene in scenes],
                "counts": counts,
                "quality_summary": quality_summary,
                "recursive_plan": recursive_plan,
                "media_degraded": bool(self._degradation_events),
                "media_degradations": self._degradation_events,
            },
        )

        if self._degradation_events:
            self._audit(
                "media.backend.degraded",
                tenant_id=tenant_id,
                user_id=user_id,
                trace_id=str(task.get("trace_id") or task_id),
                resource_id=task_id,
                status="warning",
                detail={"events": self._degradation_events},
            )

        return {
            "task_id": task_id,
            "video_id": video_id,
            "status": "partial" if self._degradation_events else "succeeded",
            "counts": counts,
            "segments_preview": segments_preview[:30],
            "artifacts_preview": artifacts_preview[:30],
            "recursive_plan": recursive_plan,
            "pipeline_version": pipeline_version,
            "depth": depth,
            "parent_task_id": parent_task_id,
            "quality_summary": quality_summary,
            "quality_evaluations_preview": quality_evaluations_preview[:30],
            "memory_duplicates_detail": duplicate_details,
            "semantic_duplicates_detail": semantic_duplicate_details,
            "reused_segment_count": reused_segment_count,
            "recomputed_segment_count": recomputed_segment_count,
            "reused_segment_ids": reused_segment_ids,
            "run_id": run_id,
            "scope": scope,
            "video_fingerprint": video_fingerprint,
            "media_degraded": bool(self._degradation_events),
            "media_degradations": self._degradation_events,
            "cost_placeholder": {
                "worker_cost_placeholder": 0.0,
                "provider_cost_placeholder": 0.0,
                "note": "V2-4 cost fields are placeholders only.",
            },
        }

    # ------------------------------------------------------------------
    # Node execution
    # ------------------------------------------------------------------
    def _execute(self, node_name: str, payload: Any) -> Any:
        node = self.nodes.get(node_name)
        if node is None:
            raise KeyError(f"pipeline node is not registered: {node_name}")
        execute = getattr(node, "execute", None)
        if callable(execute):
            result = execute(payload)
            self._record_degradation(node_name, result)
            return result
        model = (
            payload
            if isinstance(payload, node.input_schema)
            else node.input_schema.model_validate(
                payload.model_dump() if hasattr(payload, "model_dump") else payload
            )
        )
        result = node.run(model)
        if isinstance(result, node.output_schema):
            validated = result
        else:
            validated = node.output_schema.model_validate(
                result.model_dump() if hasattr(result, "model_dump") else result
            )
        self._record_degradation(node_name, validated)
        return validated

    def _record_degradation(self, node_name: str, result: Any) -> None:
        if hasattr(result, "model_dump"):
            data = result.model_dump()
        elif isinstance(result, dict):
            data = result
        else:
            return
        if not data.get("degraded"):
            return
        event = {
            "node": node_name,
            "requested_backend": data.get("requested_backend"),
            "effective_backend": data.get("backend", "mock"),
            "reason": data.get("degradation_reason"),
        }
        if event not in self._degradation_events:
            self._degradation_events.append(event)

    # ------------------------------------------------------------------
    # Memory service adapter
    # ------------------------------------------------------------------
    def _write_memory(self, **kwargs: Any) -> _MemoryWriteOutcome:
        writer = getattr(self.memory_service, "write", None)
        if writer is None:
            raise RuntimeError("memory_service.write is required by VideoPipeline")

        call_kwargs = self._filter_kwargs(writer, kwargs)
        result = writer(**call_kwargs)
        memory = _value(result, "memory")
        memory_id: str | None
        if isinstance(memory, str):
            memory_id = memory
        elif memory is None:
            memory_id = _value(result, "memory_id")
        else:
            memory_id = _value(memory, "id") or _value(memory, "memory_id")
        if memory_id is not None:
            memory_id = str(memory_id)

        dedup = _value(result, "dedup")
        decision_value = _value(dedup, "decision")
        decision = str(decision_value) if decision_value is not None else None
        similarity_value = _value(dedup, "similarity")
        try:
            similarity = float(similarity_value) if similarity_value is not None else None
        except (TypeError, ValueError):
            similarity = None

        written = bool(_value(result, "written", memory_id is not None))
        return _MemoryWriteOutcome(
            written=written,
            memory_id=memory_id,
            decision=decision,
            similarity=similarity,
            raw=result,
        )

    @staticmethod
    def _filter_kwargs(writer: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
        try:
            signature = inspect.signature(writer)
        except (TypeError, ValueError):
            return kwargs
        parameters = signature.parameters
        if any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        ):
            return kwargs
        allowed = {
            name
            for name, parameter in parameters.items()
            if parameter.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        return {key: value for key, value in kwargs.items() if key in allowed}

    @staticmethod
    def _resolve_video_fingerprint(
        task: dict[str, Any],
        video: dict[str, Any],
        options: dict[str, Any],
    ) -> str | None:
        metadata = _coerce_dict(video.get("metadata"))
        metadata_json = _coerce_dict(video.get("metadata_json"))
        task_metadata = _coerce_dict(task.get("metadata"))
        option_metadata = _coerce_dict(options.get("metadata"))
        candidates = (
            options.get("video_fingerprint"),
            option_metadata.get("video_fingerprint"),
            task.get("video_fingerprint"),
            task_metadata.get("video_fingerprint"),
            video.get("video_fingerprint"),
            metadata.get("video_fingerprint"),
            metadata_json.get("video_fingerprint"),
        )
        for value in candidates:
            if value is not None and str(value).strip():
                return str(value).strip()
        return None

    def _evaluate_decomposition_quality(
        self,
        *,
        text: str,
        metadata: dict[str, Any],
        fallback_score: float,
    ) -> dict[str, Any] | None:
        """Evaluate one shot summary before it is allowed into memory."""

        if self.quality_gate is None:
            return None

        evaluator = getattr(self.quality_gate, "evaluate_decomposition", None)
        raw: Any = None
        if callable(evaluator):
            raw = evaluator(text=text, metadata=metadata)

        if raw is None:
            score = max(0.0, min(1.0, float(fallback_score)))
            return {
                "quality_score": score,
                "failure_modes": [],
                "decision": "pass" if score >= 0.5 else "suspect",
                "retry_action": "none" if score >= 0.5 else "manual_review",
                "details": {"fallback": "summary_quality_score"},
                "raw": None,
            }

        nested = _value(raw, "result")
        if _value(raw, "decision") is None and nested is not None:
            raw = nested

        score_value = _value(raw, "quality_score", _value(raw, "score", fallback_score))
        try:
            score = float(score_value)
        except (TypeError, ValueError):
            score = float(fallback_score)
        score = max(0.0, min(1.0, score))

        decision_value = _value(raw, "decision", "pass")
        decision = str(decision_value or "pass").strip().lower()
        decision_aliases = {
            "passed": "pass",
            "failed": "fail",
            "failure": "fail",
            "warning": "suspect",
            "manual_review": "suspect",
        }
        decision = decision_aliases.get(decision, decision)
        if decision not in {"pass", "suspect", "fail"}:
            decision = "pass"

        raw_failures = _value(raw, "failure_modes", [])
        if isinstance(raw_failures, str):
            try:
                raw_failures = json.loads(raw_failures)
            except json.JSONDecodeError:
                raw_failures = [raw_failures] if raw_failures else []
        failure_modes = (
            [str(item) for item in raw_failures]
            if isinstance(raw_failures, (list, tuple, set))
            else []
        )

        retry_action = str(_value(raw, "retry_action", "none") or "none")
        raw_details = _value(raw, "details", {})
        if hasattr(raw_details, "model_dump"):
            raw_details = raw_details.model_dump()
        details = dict(raw_details) if isinstance(raw_details, dict) else {}

        return {
            "quality_score": score,
            "failure_modes": failure_modes,
            "decision": decision,
            "retry_action": retry_action,
            "details": details,
            "raw": raw,
        }

    def _persist_quality_evaluation(
        self,
        *,
        tenant_id: str,
        task_id: str,
        segment_id: str,
        evaluation: dict[str, Any],
        metadata: dict[str, Any],
    ) -> str:
        """Persist a decomposition quality evaluation row.

        Prefer ``QualityGate.persist`` when the injected gate provides it, but
        verify that the row actually exists and fall back to a direct insert
        for lightweight/fake gates used by tests and adapters.
        """

        persist = getattr(self.quality_gate, "persist", None)
        raw = evaluation.get("raw")
        if (
            callable(persist)
            and raw is not None
            and hasattr(raw, "quality_score")
            and hasattr(raw, "failure_modes")
        ):
            try:
                persisted_id = persist(
                    tenant_id=tenant_id,
                    task_id=task_id,
                    target_type="decomposition",
                    target_id=segment_id,
                    result=raw,
                )
                if persisted_id:
                    existing = self.db.fetchone(
                        "SELECT id FROM quality_evaluation WHERE id = ?",
                        (str(persisted_id),),
                    )
                    if existing is not None:
                        return str(persisted_id)
            except Exception:
                pass

        evaluation_id = new_id("quality")
        details = dict(evaluation.get("details") or {})
        details.update(
            {key: value for key, value in metadata.items() if value is not None}
        )
        self.db.execute(
            """
            INSERT INTO quality_evaluation
              (id, tenant_id, task_id, target_type, target_id, quality_score,
               failure_modes_json, decision, retry_action, details_json, created_at)
            VALUES (?, ?, ?, 'decomposition', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evaluation_id,
                tenant_id,
                task_id,
                segment_id,
                float(evaluation["quality_score"]),
                _json_dumps(evaluation["failure_modes"]),
                str(evaluation["decision"]),
                str(evaluation["retry_action"]),
                _json_dumps(details),
                iso_now(),
            ),
        )
        return evaluation_id

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_video(video: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(video)
        metadata = _coerce_dict(normalized.get("metadata"))
        metadata_json = _coerce_dict(normalized.get("metadata_json"))
        normalized["metadata"] = {**metadata_json, **metadata}
        return normalized

    @staticmethod
    def _resolve_scope(task: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        selected: Any = None
        for candidate in (
            options.get("scope"),
            options.get("scope_json"),
            task.get("scope_json"),
            task.get("scope"),
        ):
            if candidate:
                selected = candidate
                break
        scope = _coerce_dict(selected)
        if options.get("scene_index") is not None:
            scope["scene_index"] = options["scene_index"]
        for key in (
            "shot_index",
            "shot_indices",
            "segment_id",
            "segment_ids",
            "start_ms",
            "end_ms",
            "time_range",
        ):
            if options.get(key) is not None and scope.get(key) is None:
                scope[key] = options[key]
        return scope

    def _expand_scope(
        self,
        scope: dict[str, Any],
        video_id: str,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        expanded = dict(scope or {})
        time_range = expanded.get("time_range")
        start = _coerce_int(expanded.get("start_ms"))
        end = _coerce_int(expanded.get("end_ms"))
        if isinstance(time_range, dict):
            if start is None:
                start = _coerce_int(
                    time_range.get("start_ms", time_range.get("start", time_range.get("from")))
                )
            if end is None:
                end = _coerce_int(
                    time_range.get("end_ms", time_range.get("end", time_range.get("to")))
                )
        elif isinstance(time_range, (list, tuple)) and len(time_range) == 2:
            if start is None:
                start = _coerce_int(time_range[0])
            if end is None:
                end = _coerce_int(time_range[1])
        if start is not None:
            expanded["start_ms"] = start
        if end is not None:
            expanded["end_ms"] = end

        raw_segment_ids = expanded.get("segment_ids") or expanded.get("segment_id")
        if isinstance(raw_segment_ids, str):
            raw_segment_ids = [raw_segment_ids]
        if isinstance(raw_segment_ids, (list, tuple, set)) and raw_segment_ids:
            segment_ids = [str(item) for item in raw_segment_ids if str(item).strip()]
            if segment_ids:
                placeholders = ", ".join("?" for _ in segment_ids)
                rows = self.db.fetchall(
                    f"SELECT * FROM segment WHERE video_id = ? AND id IN ({placeholders})",
                    [video_id, *segment_ids],
                )
                if not rows:
                    raise ValueError("scope segment_ids were not found for this video")
                pairs: list[list[int]] = []
                existing_pairs = expanded.get("shot_pairs") or []
                for pair in existing_pairs:
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        parsed = [_coerce_int(pair[0]), _coerce_int(pair[1])]
                        if None not in parsed:
                            pairs.append([int(parsed[0]), int(parsed[1])])
                scene_targets: set[int] = set()
                for row in rows:
                    metadata = _coerce_dict(row.get("metadata_json"))
                    scene_index = _coerce_int(metadata.get("scene_index"))
                    shot_index = _coerce_int(metadata.get("shot_index"))
                    if row.get("segment_type") == "scene":
                        if scene_index is not None:
                            scene_targets.add(scene_index)
                    elif scene_index is not None and shot_index is not None:
                        pair = [scene_index, shot_index]
                        if pair not in pairs:
                            pairs.append(pair)
                if scene_targets:
                    all_shot_rows = self.db.fetchall(
                        "SELECT metadata_json FROM segment "
                        "WHERE video_id = ? AND segment_type = 'shot'",
                        (video_id,),
                    )
                    for row in all_shot_rows:
                        metadata = _coerce_dict(row.get("metadata_json"))
                        scene_index = _coerce_int(metadata.get("scene_index"))
                        shot_index = _coerce_int(metadata.get("shot_index"))
                        if (
                            scene_index in scene_targets
                            and shot_index is not None
                            and [scene_index, shot_index] not in pairs
                        ):
                            pairs.append([scene_index, shot_index])
                if pairs:
                    expanded["shot_pairs"] = pairs
                expanded["resolved_segment_ids"] = [row["id"] for row in rows]
        return expanded

    @staticmethod
    def _filter_scenes(scenes: list[Scene], scope: dict[str, Any]) -> list[Scene]:
        raw_index = scope.get("scene_index")
        raw_indices = scope.get("scene_indices")
        wanted: set[int] = set()
        if isinstance(raw_indices, (list, tuple, set)) and raw_indices:
            for item in raw_indices:
                parsed = _coerce_int(item)
                if parsed is not None:
                    wanted.add(parsed)
        if not wanted:
            parsed = _coerce_int(raw_index)
            if parsed is not None:
                wanted.add(parsed)

        raw_shot_indices = scope.get("shot_indices")
        shot_wanted: set[int] = set()
        if isinstance(raw_shot_indices, (list, tuple, set)) and raw_shot_indices:
            for item in raw_shot_indices:
                parsed = _coerce_int(item)
                if parsed is not None:
                    shot_wanted.add(parsed)
        if not shot_wanted:
            parsed = _coerce_int(scope.get("shot_index"))
            if parsed is not None:
                shot_wanted.add(parsed)
        shot_pairs: set[tuple[int, int]] = set()
        for pair in scope.get("shot_pairs") or []:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                scene_index = _coerce_int(pair[0])
                shot_index = _coerce_int(pair[1])
                if scene_index is not None and shot_index is not None:
                    shot_pairs.add((scene_index, shot_index))
        start_ms = _coerce_int(scope.get("start_ms"))
        end_ms = _coerce_int(scope.get("end_ms"))

        def shot_matches(scene: Scene, shot: Any) -> bool:
            if shot_pairs or shot_wanted:
                allowed = (scene.index, shot.index) in shot_pairs or shot.index in shot_wanted
                if not allowed:
                    return False
            if start_ms is not None and shot.end_ms <= start_ms:
                return False
            if end_ms is not None and shot.start_ms >= end_ms:
                return False
            return True

        if wanted:
            selected_scenes = [scene for scene in scenes if scene.index in wanted]
            if not selected_scenes:
                raise ValueError(
                    f"scene_index {sorted(wanted)} was not produced by scene detection"
                )
        else:
            selected_scenes = list(scenes)

        filtered: list[Scene] = []
        has_scope_filters = bool(shot_pairs or shot_wanted) or (
            start_ms is not None or end_ms is not None
        )
        for scene in selected_scenes:
            shots = [shot for shot in scene.shots if shot_matches(scene, shot)]
            if scene.shots and not shots and has_scope_filters:
                continue
            if not scene.shots and has_scope_filters:
                if start_ms is not None and scene.end_ms <= start_ms:
                    continue
                if end_ms is not None and scene.start_ms >= end_ms:
                    continue
            filtered.append(scene.model_copy(update={"shots": shots}))
        if not filtered:
            raise ValueError("scope did not match any scenes or shots")
        return filtered

    def _insert_segment(
        self,
        *,
        segment_id: str,
        tenant_id: str,
        video_id: str,
        task_id: str,
        parent_segment_id: str | None,
        segment_type: str,
        sequence: int,
        start_ms: int,
        end_ms: int,
        text: str = "",
        summary: str = "",
        entities: list[str] | None = None,
        asr_text: str = "",
        ocr_text: str = "",
        embedding: list[float] | None = None,
        quality_score: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO segment
              (id, tenant_id, video_id, task_id, parent_segment_id, segment_type,
               sequence, start_ms, end_ms, text, summary, entities_json, asr_text,
               ocr_text, embedding_json, quality_score, status, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)
            """,
            (
                segment_id,
                tenant_id,
                video_id,
                task_id,
                parent_segment_id,
                segment_type,
                sequence,
                start_ms,
                end_ms,
                text,
                summary,
                _json_dumps(entities or []),
                asr_text,
                ocr_text,
                _json_dumps(embedding or []),
                float(quality_score),
                _json_dumps(metadata or {}),
                iso_now(),
            ),
        )

    def _update_scene_segment(
        self,
        *,
        segment_id: str,
        text: str,
        summary: str,
        entities: list[str],
        asr_text: str,
        ocr_text: str,
        embedding: list[float],
        quality_score: float,
        metadata: dict[str, Any],
    ) -> None:
        self.db.execute(
            """
            UPDATE segment
               SET text = ?, summary = ?, entities_json = ?, asr_text = ?,
                   ocr_text = ?, embedding_json = ?, quality_score = ?, metadata_json = ?
             WHERE id = ?
            """,
            (
                text,
                summary,
                _json_dumps(entities),
                asr_text,
                ocr_text,
                _json_dumps(embedding),
                float(quality_score),
                _json_dumps(metadata),
                segment_id,
            ),
        )

    def _update_segment_metadata(
        self, segment_id: str, metadata: dict[str, Any]
    ) -> None:
        self.db.execute(
            "UPDATE segment SET metadata_json = ? WHERE id = ?",
            (_json_dumps(metadata), segment_id),
        )

    def _insert_artifact(
        self,
        *,
        artifact_id: str,
        tenant_id: str,
        task_id: str,
        video_id: str,
        segment_id: str,
        artifact_type: str,
        uri: str,
        sha256: str,
        size_bytes: int,
        metadata: dict[str, Any],
    ) -> None:
        self.db.execute(
            """
            INSERT INTO artifact
              (id, tenant_id, task_id, video_id, segment_id, artifact_type, uri,
               sha256, size_bytes, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                tenant_id,
                task_id,
                video_id,
                segment_id,
                artifact_type,
                uri,
                sha256,
                int(size_bytes),
                _json_dumps(metadata),
                iso_now(),
            ),
        )

    def _write_segment_lineage(
        self,
        *,
        tenant_id: str,
        segment_id: str,
        video_id: str,
        task_id: str,
        metadata: dict[str, Any],
    ) -> None:
        self._ensure_lineage(
            tenant_id=tenant_id,
            child_type="segment",
            child_id=segment_id,
            parent_type="video",
            parent_id=video_id,
            relation="derived_from",
            depth=1,
            metadata=metadata,
        )
        self._ensure_lineage(
            tenant_id=tenant_id,
            child_type="segment",
            child_id=segment_id,
            parent_type="task",
            parent_id=task_id,
            relation="produced_by",
            depth=1,
            metadata=metadata,
        )

    def _ensure_lineage(
        self,
        *,
        tenant_id: str,
        child_type: str,
        child_id: str,
        parent_type: str,
        parent_id: str,
        relation: str,
        depth: int,
        metadata: dict[str, Any],
    ) -> str:
        existing = self.db.fetchone(
            """
            SELECT id FROM lineage
             WHERE tenant_id = ? AND child_type = ? AND child_id = ?
               AND parent_type = ? AND parent_id = ? AND relation = ?
             LIMIT 1
            """,
            (tenant_id, child_type, child_id, parent_type, parent_id, relation),
        )
        if existing:
            return str(existing["id"])
        lineage_id = new_id("lin")
        self.db.execute(
            """
            INSERT INTO lineage
              (id, tenant_id, child_type, child_id, parent_type, parent_id,
               relation, depth, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lineage_id,
                tenant_id,
                child_type,
                child_id,
                parent_type,
                parent_id,
                relation,
                int(depth),
                _json_dumps(metadata),
                iso_now(),
            ),
        )
        return lineage_id

    def _upsert_decomposition(
        self, task_id: str, video_id: str, metadata: dict[str, Any]
    ) -> None:
        self.db.execute(
            """
            INSERT INTO video_decomposition (task_id, video_id, meta_json)
            VALUES (?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                video_id = excluded.video_id,
                meta_json = excluded.meta_json
            """,
            (task_id, video_id, _json_dumps(metadata)),
        )

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------
    def _audit(
        self,
        action: str,
        *,
        tenant_id: str,
        user_id: str,
        trace_id: str,
        resource_id: str,
        status: str = "ok",
        detail: dict[str, Any] | None = None,
    ) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                action,
                tenant_id=tenant_id,
                user_id=user_id,
                trace_id=trace_id,
                resource_type="task",
                resource_id=resource_id,
                status=status,
                detail=detail or {},
            )
        except Exception:
            # Audit is important but must not turn a successful decomposition
            # into a failed one if the audit sink is temporarily unavailable.
            return


__all__ = [
    "MemoryServiceLike",
    "PIPELINE_VERSION",
    "VideoPipeline",
]
