from __future__ import annotations

"""Prepare local/remote media for OpenAI-compatible VLM chat inputs.

Only local files under the configured object store (or HTTPS image URLs) are
admitted. Local videos are sampled into a bounded number of JPEG frames.
Diagnostics contain no raw URLs or bytes.
"""

import base64
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

_IMAGE_TYPES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
_VIDEO_TYPES = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_VIDEO_BYTES = 100 * 1024 * 1024


def _unavailable(reason: str, **extra: Any) -> dict[str, Any]:
    return {"available": False, "reason": reason, **extra}


def _local_target(uri: str, object_dir: Path) -> tuple[Path | None, str | None]:
    raw = uri.strip()
    if raw.startswith("local://"):
        relative = unquote(raw[len("local://") :]).lstrip("/")
        candidate = (object_dir / relative).resolve()
    elif raw.startswith("local:"):
        candidate = Path(unquote(raw[len("local:") :])).resolve()
    else:
        candidate = Path(raw).resolve()
    if candidate != object_dir and object_dir not in candidate.parents:
        return None, "path_outside_object_store"
    return candidate, None


def _load_image(path: Path) -> tuple[str | None, dict[str, Any]]:
    try:
        from PIL import Image
    except ImportError:
        return None, _unavailable("missing_dependency:pillow")
    if path.stat().st_size > _MAX_IMAGE_BYTES:
        return None, _unavailable("image_too_large")
    try:
        data = path.read_bytes()
        with Image.open(BytesIO(data)) as image:
            image_format = str(image.format or "").upper()
            image.verify()
    except Exception as exc:
        return None, _unavailable(f"invalid_image:{type(exc).__name__}")
    if image_format not in {"PNG", "JPEG", "WEBP"}:
        return None, _unavailable("unsupported_image_format")
    mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[image_format]
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}", {"available": True, "kind": "image", "media_type": "image"}


def _load_video_frames(path: Path, *, max_frames: int) -> tuple[list[str], dict[str, Any]]:
    try:
        import av
        from PIL import Image
    except ImportError as exc:
        return [], _unavailable(f"missing_dependency:{exc.name or 'media'}")
    if path.stat().st_size > _MAX_VIDEO_BYTES:
        return [], _unavailable("video_too_large")
    items: list[str] = []
    try:
        with av.open(str(path)) as container:
            if not container.streams.video:
                return [], _unavailable("no_video_stream")
            stream = container.streams.video[0]
            total = sum(1 for _ in container.decode(stream))
        if total <= 0:
            return [], _unavailable("no_decodable_frames")
        count = max(1, min(int(max_frames), total))
        if count == 1:
            selected = {0}
        else:
            selected = {round(index * (total - 1) / (count - 1)) for index in range(count)}
        with av.open(str(path)) as container:
            for index, frame in enumerate(container.decode(video=0)):
                if index not in selected:
                    continue
                array = frame.to_ndarray(format="rgb24")
                image = Image.fromarray(array).convert("RGB")
                image.thumbnail((768, 768))
                buffer = BytesIO()
                image.save(buffer, format="JPEG", quality=82)
                encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
                items.append(f"data:image/jpeg;base64,{encoded}")
    except Exception as exc:
        return [], _unavailable(f"video_decode_failed:{type(exc).__name__}")
    if not items:
        return [], _unavailable("no_sampled_frames")
    return items, {
        "available": True,
        "kind": "video_frames",
        "media_type": "video",
        "frames": len(items),
    }


def prepare_media_inputs(
    artifact_uris: list[str] | tuple[str, ...] | None,
    settings: Any,
    *,
    max_video_frames: int = 4,
) -> tuple[list[str], list[dict[str, Any]]]:
    object_dir = Path(getattr(settings, "object_dir", ".")).resolve()
    items: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in artifact_uris or []:
        uri = str(raw or "").strip()
        if not uri or uri in seen:
            continue
        seen.add(uri)
        scheme = urlsplit(uri).scheme.casefold() if "://" in uri or uri.startswith("local:") else ""
        if uri.startswith(("https://", "http://")):
            if not uri.startswith("https://"):
                diagnostics.append(_unavailable("insecure_remote_url"))
                continue
            remote_suffix = Path(urlsplit(uri).path).suffix.casefold()
            if remote_suffix in _VIDEO_TYPES:
                diagnostics.append(_unavailable("remote_video_not_downloaded"))
                continue
            items.append(uri)
            diagnostics.append({"available": True, "kind": "remote_image_url", "media_type": "image"})
            continue
        if uri.startswith("data:image/"):
            items.append(uri)
            diagnostics.append({"available": True, "kind": "inline_image", "media_type": "image"})
            continue
        if scheme == "provider" or uri.startswith("provider://"):
            diagnostics.append(_unavailable("non_media_provider_uri"))
            continue
        target, reason = _local_target(uri, object_dir)
        if target is None:
            diagnostics.append(_unavailable(reason or "invalid_local_path"))
            continue
        if not target.is_file():
            diagnostics.append(_unavailable("local_file_missing"))
            continue
        suffix = target.suffix.casefold()
        if suffix in _IMAGE_TYPES:
            data_uri, diagnostic = _load_image(target)
            diagnostics.append(diagnostic)
            if data_uri:
                items.append(data_uri)
            continue
        if suffix in _VIDEO_TYPES:
            frames, diagnostic = _load_video_frames(target, max_frames=max_video_frames)
            diagnostics.append(diagnostic)
            items.extend(frames)
            continue
        diagnostics.append(_unavailable("unsupported_media_suffix"))
    return items, diagnostics


__all__ = ["prepare_media_inputs"]
