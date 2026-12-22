"""Optional media adapters.

This module intentionally depends only on domain boundaries and duck-typed
fallback nodes. The composition root injects the concrete Mock nodes, keeping
the infrastructure layer independent of application imports.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
from io import BytesIO
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import unquote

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


class PyAvSceneScanner(_FallbackAdapter):
    """Local hard-cut scene detection using PyAV frame differences."""

    requested_backend = "pyav"
    dependency_modules = ("av", "numpy", "PIL")
    requires_queue = False
    min_scene_ms = 200

    def _video_path(self, uri: str | None) -> Path | None:
        if not uri:
            return None
        if uri.startswith("local://"):
            if self.settings is None:
                return None
            root = Path(self.settings.object_dir).resolve()
            target = (root / unquote(uri[len("local://") :]).lstrip("/")).resolve()
            if target != root and root not in target.parents:
                return None
            return target if target.is_file() else None
        path = Path(uri)
        return path if path.is_file() else None

    def _run_real(self, payload: Any) -> Any:
        try:
            import av
            import numpy as np
            from PIL import Image
        except ImportError as exc:
            raise _DependencyUnavailable(f"missing_dependency:{getattr(exc, 'name', 'media')}") from exc
        path = self._video_path(getattr(payload, "uri", None))
        if path is None:
            raise _DependencyUnavailable("local_media_file_not_found")
        threshold = max(
            0.01,
            min(
                1.0,
                float(getattr(self.settings, "scene_cut_threshold", 0.25) if self.settings is not None else 0.25),
            ),
        )
        cut_times: list[int] = []
        previous = None
        last_cut_ms = -self.min_scene_ms
        frame_count = 0
        last_ts_ms = 0
        with av.open(str(path)) as container:
            stream = next((item for item in container.streams if item.type == "video"), None)
            if stream is None:
                raise _DependencyUnavailable("no_video_stream")
            fps = float(stream.average_rate or 25.0)
            for index, frame in enumerate(container.decode(stream)):
                timestamp = float(frame.time) if frame.time is not None else index / fps
                ts_ms = max(0, round(timestamp * 1000))
                last_ts_ms = ts_ms
                frame_count += 1
                image = frame.to_image().convert("L").resize((32, 32), Image.Resampling.BILINEAR)
                current = np.asarray(image, dtype=np.float32)
                if previous is not None:
                    difference = float(np.mean(np.abs(current - previous))) / 255.0
                    if difference >= threshold and ts_ms - last_cut_ms >= self.min_scene_ms and ts_ms > 0:
                        cut_times.append(ts_ms)
                        last_cut_ms = ts_ms
                previous = current
            container_duration = (
                round(float(container.duration) / float(av.time_base) * 1000)
                if container.duration
                else 0
            )
        if frame_count == 0:
            raise _DependencyUnavailable("no_decodable_frames")
        duration_ms = max(container_duration, last_ts_ms + round(1000 / max(1.0, float(fps or 25.0))))
        boundaries = [0, *[cut for cut in cut_times if 0 < cut < duration_ms], duration_ms]
        scenes = []
        for index, (start_ms, end_ms) in enumerate(zip(boundaries, boundaries[1:]), start=1):
            if end_ms <= start_ms:
                continue
            midpoint = start_ms + (end_ms - start_ms) // 2
            scenes.append(
                {
                    "index": index,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "shots": [
                        {
                            "index": 1,
                            "start_ms": start_ms,
                            "end_ms": max(start_ms + 1, midpoint),
                            "description": f"场景{index}镜头1：自动切分片段",
                        },
                        {
                            "index": 2,
                            "start_ms": max(start_ms + 1, midpoint),
                            "end_ms": end_ms,
                            "description": f"场景{index}镜头2：自动切分片段",
                        },
                    ],
                }
            )
        if not scenes:
            raise _DependencyUnavailable("no_scenes_detected")
        return self.output_schema.model_validate(
            {
                "video_id": payload.video_id,
                "duration_ms": duration_ms,
                "scene_count": len(scenes),
                "scenes": scenes,
            }
        )


class TransNetV2Scanner(_FallbackAdapter):
    requested_backend = "transnetv2"
    dependency_modules = ("transnetv2",)

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("transnetv2"):
            raise _DependencyUnavailable("missing_dependency:transnetv2")
        raise _DependencyUnavailable("transnetv2_adapter_placeholder")


class HeuristicKeyframeExtractor(_FallbackAdapter):
    """Extract real JPEG frames at shot midpoints with PyAV + Pillow."""

    requested_backend = "heuristic"
    requires_queue = False

    def _video_path(self, uri: str | None) -> Path | None:
        if not uri:
            return None
        if uri.startswith("local://"):
            if self.settings is None:
                return None
            root = Path(self.settings.object_dir).resolve()
            target = (root / unquote(uri[len("local://") :]).lstrip("/")).resolve()
            if target != root and root not in target.parents:
                return None
            return target if target.is_file() else None
        path = Path(uri)
        return path if path.is_file() else None

    @staticmethod
    def _safe_part(value: Any) -> str:
        clean = re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or ""))
        return clean[:80] or "value"

    def _run_real(self, payload: Any) -> Any:
        if not _has_module("av"):
            raise _DependencyUnavailable("missing_dependency:av")
        try:
            import av
            from PIL import Image
        except ImportError as exc:
            raise _DependencyUnavailable(f"missing_dependency:{getattr(exc, 'name', 'media')}") from exc
        path = self._video_path(getattr(payload, "video_uri", None))
        if path is None:
            raise _DependencyUnavailable("local_media_file_not_found")
        shots = list(self.fallback._iter_shots(payload))
        if not shots:
            return self.fallback.output_schema(video_id=payload.video_id, artifacts=[])
        with av.open(str(path)) as container:
            stream = next((item for item in container.streams if item.type == "video"), None)
            if stream is None:
                raise _DependencyUnavailable("no_video_stream")
            fps = float(stream.average_rate or 25.0)
            times: list[int] = []
            for index, frame in enumerate(container.decode(stream)):
                timestamp = float(frame.time) if frame.time is not None else index / fps
                times.append(max(0, round(timestamp * 1000)))
        if not times:
            raise _DependencyUnavailable("no_decodable_frames")
        targets: dict[int, int] = {}
        for scene_index, shot in shots:
            midpoint = (int(shot.start_ms) + int(shot.end_ms)) // 2
            targets[scene_index, shot.index] = min(
                range(len(times)), key=lambda index: abs(times[index] - midpoint)
            )
        wanted = set(targets.values())
        frames: dict[int, Any] = {}
        with av.open(str(path)) as container:
            for index, frame in enumerate(container.decode(video=0)):
                if index not in wanted:
                    continue
                image = frame.to_image().convert("RGB")
                buffer = BytesIO()
                image.save(buffer, format="JPEG", quality=82)
                frames[index] = (buffer.getvalue(), image.size)
        if len(frames) != len(wanted):
            raise _DependencyUnavailable("frame_decode_incomplete")
        artifacts = []
        run_part = self._safe_part(payload.run_id or payload.task_id or "run")
        video_part = self._safe_part(payload.video_id or "video")
        for scene_index, shot in shots:
            frame_index = targets[scene_index, shot.index]
            if frame_index not in frames:
                raise _DependencyUnavailable("frame_decode_incomplete")
            data, (width, height) = frames[frame_index]
            key = (
                f"videos/{video_part}/runs/{run_part}/keyframes/"
                f"scene-{scene_index:02d}-shot-{shot.index:02d}.jpg"
            )
            uri = self.fallback.object_store.put_bytes(key, data, "image/jpeg")
            digest = hashlib.sha256(data).hexdigest()
            artifacts.append(
                self.fallback.output_schema.model_fields["artifacts"].annotation.__args__[0](
                    uri=uri,
                    sha256=digest,
                    size_bytes=len(data),
                    content_type="image/jpeg",
                    metadata={
                        "kind": "extracted_frame",
                        "video_id": payload.video_id,
                        "task_id": payload.task_id,
                        "run_id": payload.run_id,
                        "scene_index": scene_index,
                        "shot_index": shot.index,
                        "start_ms": shot.start_ms,
                        "end_ms": shot.end_ms,
                        "description": shot.description,
                        "timestamp_ms": times[frame_index],
                        "frame_index": frame_index,
                        "width": width,
                        "height": height,
                        "decoder": "pyav",
                    },
                )
            )
        return self.fallback.output_schema(video_id=payload.video_id, artifacts=artifacts)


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


class OpenAICompatibleOCRAdapter(_FallbackAdapter):
    """Send the selected real keyframe image to an OpenAI-compatible VLM for OCR."""

    requested_backend = "openai_compatible"
    dependency_modules = ("httpx",)
    requires_queue = False

    def __init__(self, fallback: Any, settings: Settings | None = None, *, client: Any | None = None) -> None:
        super().__init__(fallback, settings)
        self._client = client

    def _run_real(self, payload: Any) -> Any:
        if self.settings is None:
            raise _DependencyUnavailable("missing_config:ocr")
        base_url = str(getattr(self.settings, "ocr_base_url", None) or "").strip()
        api_key = str(getattr(self.settings, "ocr_api_key", None) or "").strip()
        model = str(getattr(self.settings, "ocr_model", None) or "").strip()
        if not base_url or not api_key or not model:
            raise _DependencyUnavailable("missing_credentials:ocr")
        if not getattr(payload, "image_uri", None):
            raise _DependencyUnavailable("ocr_image_uri_missing")
        from app.infrastructure.quality.media_inputs import prepare_media_inputs

        items, diagnostics = prepare_media_inputs(
            [payload.image_uri], self.settings, max_video_frames=1
        )
        if not items:
            reason = diagnostics[0].get("reason") if diagnostics else "ocr_image_unavailable"
            raise _DependencyUnavailable(f"ocr_image_unavailable:{reason}")
        import json
        import httpx
        from contextlib import nullcontext
        from app.core.observability.tracing import outgoing_trace_headers

        instruction = (
            "Read all visible on-screen text/subtitles in the image exactly. "
            "Return only JSON: {\"text\": \"joined text\", \"blocks\": [\"line1\", ...], "
            "\"confidence\": number between 0 and 1}."
        )
        body = {
            "model": model,
            "temperature": 0,
            "max_tokens": 2048,
            "messages": [
                {"role": "system", "content": "You are a strict OCR engine. Never invent text that is not visible."},
                {"role": "user", "content": [
                    {"type": "text", "text": instruction},
                    {"type": "image_url", "image_url": {"url": items[0]}},
                ]},
            ],
        }
        url = base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        headers.update(outgoing_trace_headers())
        timeout = max(0.1, float(getattr(self.settings, "ocr_timeout_ms", 30000)) / 1000.0)
        context = nullcontext(self._client) if self._client is not None else httpx.Client(timeout=timeout, follow_redirects=False)
        try:
            with context as client:
                response = client.post(url, headers=headers, json=body)
        except Exception as exc:
            raise _DependencyUnavailable(f"ocr_request_failed:{type(exc).__name__}") from exc
        if int(getattr(response, "status_code", 0) or 0) >= 400:
            raise _DependencyUnavailable(f"ocr_http_status:{int(response.status_code)}")
        try:
            data = response.json()
            content = str(data["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            raise _DependencyUnavailable("ocr_response_invalid") from exc
        if content.startswith("```"):
            content = content.strip("`").strip()
            if content.casefold().startswith("json"):
                content = content[4:].lstrip()
        try:
            parsed = json.loads(content)
        except Exception:
            parsed = {"text": content, "blocks": [line.strip() for line in content.splitlines() if line.strip()], "confidence": 0.6}
        if not isinstance(parsed, dict):
            raise _DependencyUnavailable("ocr_response_invalid")
        text = str(parsed.get("text") or "").strip()
        blocks = parsed.get("blocks") if isinstance(parsed.get("blocks"), list) else []
        blocks = [str(item).strip() for item in blocks if str(item).strip()]
        if not text and blocks:
            text = "\n".join(blocks)
        if not text:
            raise _DependencyUnavailable("ocr_empty_result")
        try:
            confidence = max(0.0, min(1.0, float(parsed.get("confidence", 0.9))))
        except (TypeError, ValueError):
            confidence = 0.9
        return self.fallback.output_schema(ocr_text=text, blocks=blocks or [text], confidence=confidence)


class OpenAICompatibleASRAdapter(_FallbackAdapter):
    """Upload local audio/video to a standard OpenAI-compatible transcriptions API."""

    requested_backend = "openai_compatible"
    dependency_modules = ("httpx",)
    requires_queue = False
    max_upload_bytes = 25 * 1024 * 1024

    def __init__(self, fallback: Any, settings: Settings | None = None, *, client: Any | None = None) -> None:
        super().__init__(fallback, settings)
        self._client = client

    def _upload_path(self, uri: str | None) -> Path | None:
        if not uri:
            return None
        if uri.startswith("local://"):
            if self.settings is None:
                return None
            root = Path(self.settings.object_dir).resolve()
            target = (root / unquote(uri[len("local://") :]).lstrip("/")).resolve()
            if target != root and root not in target.parents:
                return None
            return target if target.is_file() else None
        path = Path(uri)
        return path if path.is_file() else None

    def _run_real(self, payload: Any) -> Any:
        if self.settings is None:
            raise _DependencyUnavailable("missing_config:asr")
        base_url = str(getattr(self.settings, "asr_base_url", None) or "").strip()
        api_key = str(getattr(self.settings, "asr_api_key", None) or "").strip()
        model = str(getattr(self.settings, "asr_model", None) or "").strip()
        if not base_url or not api_key or not model:
            raise _DependencyUnavailable("missing_credentials:asr")
        path = self._upload_path(getattr(payload, "audio_uri", None))
        if path is None:
            raise _DependencyUnavailable("asr_audio_file_not_found")
        if path.stat().st_size > self.max_upload_bytes:
            raise _DependencyUnavailable("asr_audio_too_large")
        if path.stat().st_size == 0:
            raise _DependencyUnavailable("asr_audio_empty")
        import math
        import mimetypes
        import httpx
        from contextlib import nullcontext
        from app.core.observability.tracing import outgoing_trace_headers

        url = base_url.rstrip("/")
        if not url.endswith("/audio/transcriptions"):
            url += "/audio/transcriptions"
        headers = {"Authorization": f"Bearer {api_key}"}
        headers.update(outgoing_trace_headers())
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        timeout = max(0.1, float(getattr(self.settings, "asr_timeout_ms", 60000)) / 1000.0)
        context = nullcontext(self._client) if self._client is not None else httpx.Client(timeout=timeout, follow_redirects=False)
        try:
            with context as client:
                response = client.post(
                    url,
                    headers=headers,
                    data={"model": model, "response_format": "json"},
                    files={"file": (path.name, path.read_bytes(), mime)},
                )
        except Exception as exc:
            raise _DependencyUnavailable(f"asr_request_failed:{type(exc).__name__}") from exc
        if int(getattr(response, "status_code", 0) or 0) >= 400:
            raise _DependencyUnavailable(f"asr_http_status:{int(response.status_code)}")
        try:
            data = response.json()
            if not isinstance(data, dict) or not any(key in data for key in ("text", "transcript")):
                raise ValueError("missing transcript")
        except Exception as exc:
            raise _DependencyUnavailable("asr_response_invalid") from exc
        text = str(data.get("text", data.get("transcript", "")) or "").strip()
        confidence: float | None = None
        raw_confidence = data.get("confidence")
        if raw_confidence is not None:
            try:
                confidence = float(raw_confidence)
            except (TypeError, ValueError):
                confidence = None
        if confidence is None and isinstance(data.get("segments"), list):
            logprobs = []
            for segment in data["segments"]:
                if isinstance(segment, dict) and isinstance(segment.get("avg_logprob"), (int, float)):
                    logprobs.append(float(segment["avg_logprob"]))
            if logprobs:
                confidence = math.exp(min(0.0, sum(logprobs) / len(logprobs)))
        confidence = 0.0 if confidence is None else max(0.0, min(1.0, confidence))
        language = str(data.get("language") or "und").strip() or "und"
        return self.fallback.output_schema(
            asr_text=text, language=language, confidence=round(confidence, 6)
        )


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


class OpenAICompatibleCaptionAdapter(_FallbackAdapter):
    """Caption a real keyframe image with an OpenAI-compatible multimodal model."""

    requested_backend = "openai_compatible"
    dependency_modules = ("httpx",)
    requires_queue = False

    def __init__(self, fallback: Any, settings: Settings | None = None, *, client: Any | None = None) -> None:
        super().__init__(fallback, settings)
        self._client = client

    def _run_real(self, payload: Any) -> Any:
        if self.settings is None:
            raise _DependencyUnavailable("missing_config:caption")
        base_url = str(getattr(self.settings, "media_ai_base_url", None) or "").strip()
        api_key = str(getattr(self.settings, "media_ai_api_key", None) or "").strip()
        model = str(getattr(self.settings, "media_caption_model", None) or "").strip()
        if not base_url or not api_key or not model:
            raise _DependencyUnavailable("missing_credentials:caption")
        if not getattr(payload, "image_uri", None):
            raise _DependencyUnavailable("caption_image_uri_missing")
        from app.infrastructure.quality.media_inputs import prepare_media_inputs
        items, diagnostics = prepare_media_inputs([payload.image_uri], self.settings, max_video_frames=1)
        if not items:
            reason = diagnostics[0].get("reason") if diagnostics else "caption_image_unavailable"
            raise _DependencyUnavailable(f"caption_image_unavailable:{reason}")
        import json
        import httpx
        from contextlib import nullcontext
        from app.core.observability.tracing import outgoing_trace_headers

        body = {
            "model": model,
            "temperature": 0,
            "max_tokens": 1024,
            "messages": [
                {"role": "system", "content": "You are a precise visual captioner. Describe only what is visible; do not invent identities or events."},
                {"role": "user", "content": [
                    {"type": "text", "text": "Caption this keyframe for video retrieval. Return only JSON {\"caption\": string, \"confidence\": 0..1}."},
                    {"type": "image_url", "image_url": {"url": items[0]}},
                ]},
            ],
        }
        url = base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        headers.update(outgoing_trace_headers())
        timeout = max(0.1, float(getattr(self.settings, "media_ai_timeout_ms", 30000)) / 1000.0)
        context = nullcontext(self._client) if self._client is not None else httpx.Client(timeout=timeout, follow_redirects=False)
        try:
            with context as client:
                response = client.post(url, headers=headers, json=body)
        except Exception as exc:
            raise _DependencyUnavailable(f"caption_request_failed:{type(exc).__name__}") from exc
        if int(getattr(response, "status_code", 0) or 0) >= 400:
            raise _DependencyUnavailable(f"caption_http_status:{int(response.status_code)}")
        try:
            content = str(response.json()["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            raise _DependencyUnavailable("caption_response_invalid") from exc
        parsed = None
        candidate = content
        if candidate.startswith("```"):
            candidate = candidate.strip("`").strip()
            if candidate.casefold().startswith("json"):
                candidate = candidate[4:].lstrip()
        try:
            loaded = json.loads(candidate)
            if isinstance(loaded, dict):
                parsed = loaded
        except Exception:
            parsed = None
        if parsed is not None:
            caption = str(parsed.get("caption") or parsed.get("text") or "").strip()
            raw_confidence = parsed.get("confidence", 0.8)
        else:
            caption = candidate.strip()
            raw_confidence = 0.8
        if not caption:
            raise _DependencyUnavailable("caption_empty_result")
        try:
            confidence = max(0.0, min(1.0, float(raw_confidence)))
        except (TypeError, ValueError):
            confidence = 0.8
        return self.fallback.output_schema(caption=caption, confidence=confidence)


class OpenAICompatibleSummarizer(_FallbackAdapter):
    """Merge shot description, ASR and OCR through a real chat model."""

    requested_backend = "openai_compatible"
    dependency_modules = ("httpx",)
    requires_queue = False

    def __init__(self, fallback: Any, settings: Settings | None = None, *, client: Any | None = None) -> None:
        super().__init__(fallback, settings)
        self._client = client

    def _run_real(self, payload: Any) -> Any:
        if self.settings is None:
            raise _DependencyUnavailable("missing_config:summary")
        base_url = str(getattr(self.settings, "media_ai_base_url", None) or "").strip()
        api_key = str(getattr(self.settings, "media_ai_api_key", None) or "").strip()
        model = str(getattr(self.settings, "media_summary_model", None) or "").strip()
        if not base_url or not api_key or not model:
            raise _DependencyUnavailable("missing_credentials:summary")
        evidence = "\n".join(
            f"{label}: {str(value or '').strip()}"
            for label, value in (
                ("description", getattr(payload, "description", "")),
                ("caption", getattr(payload, "caption", "")),
                ("asr", getattr(payload, "asr_text", "")),
                ("ocr", getattr(payload, "ocr_text", "")),
            )
            if str(value or "").strip()
        )
        if not evidence:
            raise _DependencyUnavailable("summary_no_input")
        import json
        import httpx
        from contextlib import nullcontext
        from app.core.observability.tracing import outgoing_trace_headers

        body = {
            "model": model,
            "temperature": 0,
            "max_tokens": 1024,
            "messages": [
                {"role": "system", "content": "Summarize only from the provided evidence. Return only JSON with summary, entities, keywords, title, quality_score fields."},
                {"role": "user", "content": "Shot evidence:\n" + evidence[:12000] + "\nReturn a concise searchable summary grounded in this evidence."},
            ],
        }
        url = base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        headers.update(outgoing_trace_headers())
        timeout = max(0.1, float(getattr(self.settings, "media_ai_timeout_ms", 30000)) / 1000.0)
        context = nullcontext(self._client) if self._client is not None else httpx.Client(timeout=timeout, follow_redirects=False)
        try:
            with context as client:
                response = client.post(url, headers=headers, json=body)
        except Exception as exc:
            raise _DependencyUnavailable(f"summary_request_failed:{type(exc).__name__}") from exc
        if int(getattr(response, "status_code", 0) or 0) >= 400:
            raise _DependencyUnavailable(f"summary_http_status:{int(response.status_code)}")
        try:
            content = str(response.json()["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            raise _DependencyUnavailable("summary_response_invalid") from exc
        candidate = content
        if candidate.startswith("```"):
            candidate = candidate.strip("`").strip()
            if candidate.casefold().startswith("json"):
                candidate = candidate[4:].lstrip()
        parsed = None
        try:
            loaded = json.loads(candidate)
            if isinstance(loaded, dict):
                parsed = loaded
        except Exception:
            parsed = None
        if parsed is None:
            summary = candidate.strip()
            entities: list[str] = []
            keywords: list[str] = []
            title = ""
            raw_quality = 0.5
        else:
            summary = str(parsed.get("summary") or "").strip()
            entities = [str(item).strip() for item in parsed.get("entities", []) if str(item).strip()] if isinstance(parsed.get("entities"), list) else []
            keywords = [str(item).strip() for item in parsed.get("keywords", []) if str(item).strip()] if isinstance(parsed.get("keywords"), list) else []
            title = str(parsed.get("title") or "").strip()
            raw_quality = parsed.get("quality_score", 0.5)
        if not summary:
            raise _DependencyUnavailable("summary_empty_result")
        try:
            quality = max(0.0, min(1.0, float(raw_quality)))
        except (TypeError, ValueError):
            quality = 0.5
        return self.fallback.output_schema(
            summary=summary, entities=entities, keywords=keywords,
            quality_score=quality, title=title,
        )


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
