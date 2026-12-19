"""Optional media adapters.

This module intentionally depends only on domain boundaries and duck-typed
fallback nodes. The composition root injects the concrete Mock nodes, keeping
the infrastructure layer independent of application imports.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, ClassVar

from app.core.config.settings import Settings


class _DependencyUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _local_path(uri: str | None) -> Path | None:
    if not uri:
        return None
    path = Path(uri)
    return path if path.is_file() else None


class _FallbackAdapter:
    """Attempt a real backend and fall back to an injected Mock node."""

    requested_backend: ClassVar[str] = "real"
    dependency_modules: ClassVar[tuple[str, ...]] = ()
    requires_queue: ClassVar[bool] = True

    def __init__(self, fallback: Any, settings: Settings | None = None) -> None:
        self.fallback = fallback
        self.settings = settings
        self.name = fallback.name
        self.input_schema = fallback.input_schema
        self.output_schema = fallback.output_schema

    def _run_real(self, payload: Any) -> Any:
        raise _DependencyUnavailable("real_adapter_not_implemented")

    def _mark(
        self,
        result: Any,
        *,
        backend: str,
        requested_backend: str,
        degraded: bool,
        reason: str | None = None,
    ) -> Any:
        update = {
            "backend": backend,
            "requested_backend": requested_backend,
            "degraded": degraded,
            "degradation_reason": reason,
        }
        if hasattr(result, "model_copy"):
            return result.model_copy(update=update)
        if isinstance(result, dict):
            return {**result, **update}
        return result

    def execute(self, payload: Any) -> Any:
        model = (
            payload
            if isinstance(payload, self.input_schema)
            else self.input_schema.model_validate(
                payload.model_dump() if hasattr(payload, "model_dump") else payload
            )
        )
        result = self.run(model)
        if isinstance(result, self.output_schema):
            return result
        return self.output_schema.model_validate(
            result.model_dump() if hasattr(result, "model_dump") else result
        )

    def run(self, payload: Any) -> Any:
        try:
            if (
                self.requires_queue
                and self.settings is not None
                and self.settings.task_engine.casefold().strip() not in {"queue", "durable"}
            ):
                raise _DependencyUnavailable("requires_queue_task_engine")
            result = self._run_real(payload)
            return self._mark(
                result,
                backend=self.requested_backend,
                requested_backend=self.requested_backend,
                degraded=False,
            )
        except Exception as exc:
            fallback = self.fallback.run(payload)
            reason = getattr(exc, "reason", f"{type(exc).__name__}: {exc}")
            return self._mark(
                fallback,
                backend="mock",
                requested_backend=self.requested_backend,
                degraded=True,
                reason=reason,
            )


class PyAvPreprocessor(_FallbackAdapter):
    requested_backend = "pyav"
    dependency_modules = ("av",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("av"):
            raise _DependencyUnavailable("missing_dependency:av")
        path = _local_path(payload.video.uri)
        if path is None:
            raise _DependencyUnavailable("local_media_file_not_found")
        import av

        base = self.fallback.run(payload)
        with av.open(str(path)) as container:
            video_stream = next(
                (stream for stream in container.streams if stream.type == "video"),
                None,
            )
            if video_stream is None:
                raise _DependencyUnavailable("no_video_stream")
            duration = (
                float(container.duration) / float(av.time_base)
                if container.duration
                else base.duration_ms / 1000.0
            )
            fps = float(video_stream.average_rate or base.fps)
            width = int(video_stream.width or base.width)
            height = int(video_stream.height or base.height)
            audio_present = any(
                stream.type == "audio" for stream in container.streams
            )
        duration_ms = max(1, round(duration * 1000))
        frame_count = max(0, round(duration * fps))
        metadata = {
            **base.metadata,
            "duration_ms": duration_ms,
            "fps": fps,
            "width": width,
            "height": height,
            "frame_count": frame_count,
            "audio_present": audio_present,
            "decoder": "pyav",
        }
        return base.model_copy(
            update={
                "duration_ms": duration_ms,
                "fps": fps,
                "width": width,
                "height": height,
                "frame_count": frame_count,
                "metadata": metadata,
            }
        )


class PySceneDetectScanner(_FallbackAdapter):
    requested_backend = "pyscenedetect"
    dependency_modules = ("scenedetect",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("scenedetect"):
            raise _DependencyUnavailable("missing_dependency:scenedetect")
        path = _local_path(payload.uri)
        if path is None:
            raise _DependencyUnavailable("local_media_file_not_found")
        from scenedetect import ContentDetector, detect

        detected = detect(str(path), ContentDetector())
        if not detected:
            raise _DependencyUnavailable("no_scenes_detected")
        base = self.fallback.run(payload)
        scene_type = type(base.scenes[0]) if base.scenes else None
        shot_type = type(base.scenes[0].shots[0]) if base.scenes and base.scenes[0].shots else None
        if scene_type is None or shot_type is None:
            raise _DependencyUnavailable("scene_schema_unavailable")
        scenes = []
        for index, (start, end) in enumerate(detected, start=1):
            start_ms = max(0, round(start.get_seconds() * 1000))
            end_ms = max(start_ms + 1, round(end.get_seconds() * 1000))
            midpoint = (start_ms + end_ms) // 2
            scenes.append(
                scene_type(
                    index=index,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    shots=[
                        shot_type(
                            index=1,
                            start_ms=start_ms,
                            end_ms=midpoint,
                            description=f"第{index}场第1镜：场景检测片段",
                        ),
                        shot_type(
                            index=2,
                            start_ms=midpoint,
                            end_ms=end_ms,
                            description=f"第{index}场第2镜：场景检测片段",
                        ),
                    ],
                )
            )
        return base.model_copy(
            update={"scene_count": len(scenes), "scenes": scenes}
        )


class TransNetV2Scanner(_FallbackAdapter):
    requested_backend = "transnetv2"
    dependency_modules = ("transnetv2",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("transnetv2"):
            raise _DependencyUnavailable("missing_dependency:transnetv2")
        raise _DependencyUnavailable("transnetv2_adapter_placeholder")


class HeuristicKeyframeExtractor(_FallbackAdapter):
    requested_backend = "heuristic"
    requires_queue = False

    def _run_real(self, payload: Any) -> Any:
        # The fallback node already performs deterministic shot-level sampling;
        # the heuristic backend intentionally reuses it without claiming a model.
        return self.fallback.run(payload)


class LearnedKeyframeExtractor(_FallbackAdapter):
    requested_backend = "learned"
    dependency_modules = ("torch",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("torch"):
            raise _DependencyUnavailable("missing_dependency:torch")
        raise _DependencyUnavailable("learned_keyframe_model_not_configured")


class PaddleOCRAdapter(_FallbackAdapter):
    requested_backend = "paddleocr"
    dependency_modules = ("paddleocr",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("paddleocr"):
            raise _DependencyUnavailable("missing_dependency:paddleocr")
        raise _DependencyUnavailable("paddleocr_model_not_configured")


class HunyuanOCRAdapter(_FallbackAdapter):
    requested_backend = "hunyuanocr"
    dependency_modules = ("hunyuanocr",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("hunyuanocr"):
            raise _DependencyUnavailable("missing_dependency:hunyuanocr")
        raise _DependencyUnavailable("hunyuanocr_adapter_placeholder")


class FasterWhisperASR(_FallbackAdapter):
    requested_backend = "faster_whisper"
    dependency_modules = ("faster_whisper",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("faster_whisper"):
            raise _DependencyUnavailable("missing_dependency:faster_whisper")
        raise _DependencyUnavailable("faster_whisper_model_not_configured")


class Qwen3ASR(_FallbackAdapter):
    requested_backend = "qwen3_asr"
    dependency_modules = ("qwen3_asr", "dashscope")

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("qwen3_asr"):
            raise _DependencyUnavailable("missing_dependency:qwen3_asr")
        raise _DependencyUnavailable("qwen3_asr_adapter_placeholder")


class DoubaoVisionCaption(_FallbackAdapter):
    requested_backend = "doubao_vision"
    dependency_modules = ("httpx",)

    def _run_real(self, payload: Any) -> Any:
        if self.settings is None or not self.settings.doubao_api_key:
            raise _DependencyUnavailable("missing_credentials:doubao_vision")
        raise _DependencyUnavailable("doubao_vision_adapter_placeholder")


class QwenVLCaption(_FallbackAdapter):
    requested_backend = "qwen_vl"
    dependency_modules = ("transformers",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("transformers"):
            raise _DependencyUnavailable("missing_dependency:transformers")
        raise _DependencyUnavailable("qwen_vl_model_not_configured")


class WeMMCaption(_FallbackAdapter):
    requested_backend = "wemm"
    dependency_modules = ("wemm",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("wemm"):
            raise _DependencyUnavailable("missing_dependency:wemm")
        raise _DependencyUnavailable("wemm_adapter_placeholder")


class LLMSummarizer(_FallbackAdapter):
    requested_backend = "llm"
    dependency_modules = ("openai", "httpx")

    def _run_real(self, payload: Any) -> Any:
        if self.settings is None or not self.settings.doubao_api_key:
            raise _DependencyUnavailable("missing_credentials:llm_summary")
        raise _DependencyUnavailable("llm_summary_adapter_placeholder")


class Qwen3VLEmbedding(_FallbackAdapter):
    requested_backend = "qwen3_vl"
    dependency_modules = ("transformers",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("transformers"):
            raise _DependencyUnavailable("missing_dependency:transformers")
        raise _DependencyUnavailable("qwen3_vl_embedding_placeholder")


class CLIPEmbedding(_FallbackAdapter):
    requested_backend = "clip"
    dependency_modules = ("transformers", "torch")

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("transformers") or not _has_module("torch"):
            raise _DependencyUnavailable("missing_dependency:clip")
        raise _DependencyUnavailable("clip_embedding_placeholder")
