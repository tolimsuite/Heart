"""V4-3 AIGC watermark/provenance sidecar service."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

from app.domain.ids import iso_now, new_id, sha256_text


class AigcWatermarkService:
    def __init__(self, db: Any, settings: Any, *, audit: Any | None = None, metrics: Any | None = None) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics

    @property
    def enabled(self) -> bool:
        return bool(
            getattr(self.settings, "compliance_enabled", True)
            and getattr(self.settings, "aigc_watermark_enabled", False)
        )

    @property
    def mode(self) -> str:
        value = str(getattr(self.settings, "aigc_watermark_mode", "metadata") or "metadata").strip().casefold()
        return value if value in {"metadata", "visible", "both"} else "metadata"

    def _content_hash(self, response: Mapping[str, Any], task_id: str) -> str:
        content = response.get("content")
        if content is None:
            content = response.get("text")
        result = response.get("result")
        if content is None and isinstance(result, Mapping):
            content = result.get("content")
            if content is None:
                content = result.get("artifact_uri")
        if content is None:
            content = json.dumps(
                {
                    "task_id": task_id,
                    "status": response.get("status"),
                    "quality": response.get("quality_result"),
                },
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
        return sha256_text(str(content))

    def _resolve_local_artifact(self, uri: str) -> Path | None:
        raw = str(uri or "").strip()
        if not raw:
            return None
        if raw.startswith("local://"):
            root = Path(getattr(self.settings, "object_dir", ".")).resolve()
            candidate = (root / raw[len("local://"):]).resolve()
            if candidate == root or root not in candidate.parents:
                return None
            return candidate if candidate.is_file() else None
        path = Path(raw)
        if not path.is_absolute():
            root = Path(getattr(self.settings, "object_dir", ".")).resolve()
            path = (root / path).resolve()
            if path == root or root not in path.parents:
                return None
        return path if path.is_file() else None

    def _download_remote_media(
        self, url: str, stem: str, *, kind: str = "image"
    ) -> Path:
        from app.capabilities.governance.compliance.url_guard import UrlGuard

        verdict = UrlGuard(self.settings).validate(url)
        if not verdict.get("allowed"):
            raise ValueError(f"url_not_allowed:{verdict.get('reason')}")
        parts = urlsplit(url)
        host = parts.hostname or ""
        resolved = list(verdict.get("resolved_ips") or [])
        netloc = parts.netloc
        host_header = host
        extensions: dict[str, str] = {}
        try:
            literal = bool(host) and host.replace(".", "").isdigit()
        except Exception:
            literal = False
        if resolved and not literal:
            ip = resolved[0]
            ip_host = f"[{ip}]" if ":" in ip else ip
            port = parts.port
            netloc = ip_host + (f":{port}" if port else "")
            default_port = 443 if parts.scheme == "https" else 80
            host_header = host if port in (None, default_port) else f"{host}:{port}"
            if parts.scheme == "https":
                extensions["sni_hostname"] = host
        target = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
        import httpx

        timeout = max(1.0, float(getattr(self.settings, "provider_timeout_ms", 30_000)) / 1000.0)
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            request = client.build_request(
                "GET", target, headers={"Host": host_header}, extensions=extensions or None
            )
            response = client.send(request, follow_redirects=False)
            if response.status_code != 200:
                raise ValueError(f"remote_http_status:{response.status_code}")
            content_type = str(response.headers.get("content-type") or "").lower()
            if not content_type.startswith(f"{kind}/"):
                raise ValueError(f"remote_not_{kind}")
            content = response.content
            max_bytes = 10 * 1024 * 1024 if kind == "image" else 100 * 1024 * 1024
            if len(content) > max_bytes:
                raise ValueError(f"remote_{kind}_too_large")
        root = Path(getattr(self.settings, "object_dir", ".")).resolve() / "watermarked"
        root.mkdir(parents=True, exist_ok=True)
        safe_stem = re.sub(r"[^A-Za-z0-9_.-]", "_", stem)[:80] or "artifact"
        suffix = ".png" if kind == "image" else ".mp4"
        path = (root / f"{safe_stem}{suffix}").resolve()
        if root not in path.parents:
            raise ValueError("invalid_watermark_target")
        path.write_bytes(content)
        return path

    def _watermark_image(
        self, uri: str, label: str, *, task_id: str | None = None
    ) -> dict[str, Any] | None:
        remote = str(uri or "").strip().startswith(("http://", "https://"))
        path = self._resolve_local_artifact(uri)
        if path is None and remote:
            try:
                path = self._download_remote_media(uri, task_id or "artifact", kind="image")
            except Exception as exc:
                return {
                    "text": label,
                    "applied": False,
                    "placement": "image_bottom_right",
                    "media_type": "image",
                    "reason": f"remote_image_fetch_failed:{type(exc).__name__}:{str(exc)[:120]}",
                }
        if path is None:
            return None
        try:
            from PIL import Image, ImageDraw, ImageFont
        except Exception:
            return {
                "text": label,
                "applied": False,
                "placement": "image_bottom_right",
                "target": str(path),
                "media_type": "image",
                "reason": "pillow_unavailable",
            }
        try:
            with Image.open(path) as source:
                image_format = source.format or "PNG"
                mode = source.mode
                image = source.convert("RGBA")
            width, height = image.size
            font_size = max(12, min(width, height) // 24)
            font = None
            for candidate in ("C:/Windows/Fonts/msyh.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
                try:
                    font = ImageFont.truetype(candidate, font_size)
                    break
                except Exception:
                    continue
            if font is None:
                font = ImageFont.load_default()
            overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            box = draw.textbbox((0, 0), label, font=font)
            text_width = max(1, box[2] - box[0])
            text_height = max(1, box[3] - box[1])
            x = max(0, width - text_width - 16)
            y = max(0, height - text_height - 16)
            draw.rectangle(
                (max(0, x - 6), max(0, y - 4), min(width, x + text_width + 6), min(height, y + text_height + 4)),
                fill=(0, 0, 0, 140),
            )
            draw.text((x, y), label, font=font, fill=(255, 255, 255, 235))
            marked = Image.alpha_composite(image, overlay)
            if remote:
                marked.convert("RGB").save(path, format="PNG")
            else:
                marked = marked.convert(mode)
                marked.save(path, format=image_format)
        except Exception as exc:
            return {
                "text": label,
                "applied": False,
                "placement": "image_bottom_right",
                "target": str(path),
                "media_type": "image",
                "reason": f"image_watermark_failed:{type(exc).__name__}",
            }
        result = {
            "text": label,
            "applied": True,
            "placement": "image_bottom_right",
            "target": str(path),
            "media_type": "image",
            "note": "visible watermark pixels written to the local image artifact",
        }
        if remote:
            try:
                relative = path.relative_to(Path(getattr(self.settings, "object_dir", ".")).resolve()).as_posix()
                result["artifact_uri"] = f"local://{relative}"
                result["source_artifact_uri"] = uri
            except ValueError:
                pass
        return result

    def _watermark_video(
        self, uri: str, label: str, *, task_id: str | None = None
    ) -> dict[str, Any] | None:
        remote = str(uri or "").strip().startswith(("http://", "https://"))
        path = self._resolve_local_artifact(uri)
        if path is None and remote:
            try:
                path = self._download_remote_media(
                    uri, task_id or "artifact", kind="video"
                )
            except Exception as exc:
                return {
                    "text": label,
                    "applied": False,
                    "placement": "video_bottom_right",
                    "media_type": "video",
                    "reason": f"remote_video_fetch_failed:{type(exc).__name__}:{str(exc)[:120]}",
                }
        if path is None:
            return None
        temp_path = path.with_name(path.stem + ".watermarked.tmp.mp4")
        try:
            import av
            import numpy as np
            from PIL import Image, ImageDraw, ImageFont

            with av.open(str(path), mode="r") as input_container:
                video_stream = input_container.streams.video[0]
                width = int(video_stream.width)
                height = int(video_stream.height)
                try:
                    rate_value = float(video_stream.average_rate) if video_stream.average_rate else 25.0
                except Exception:
                    rate_value = 25.0
                rate = max(1, int(round(rate_value)))
                font_size = max(12, min(width, height) // 24)
                font = None
                for candidate in (
                    "C:/Windows/Fonts/msyh.ttc",
                    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                ):
                    try:
                        font = ImageFont.truetype(candidate, font_size)
                        break
                    except Exception:
                        continue
                if font is None:
                    font = ImageFont.load_default()

                def _draw_label(frame_image):
                    overlay = Image.new("RGBA", frame_image.size, (0, 0, 0, 0))
                    draw = ImageDraw.Draw(overlay)
                    box = draw.textbbox((0, 0), label, font=font)
                    text_width = max(1, box[2] - box[0])
                    text_height = max(1, box[3] - box[1])
                    x = max(0, width - text_width - 16)
                    y = max(0, height - text_height - 16)
                    draw.rectangle(
                        (max(0, x - 6), max(0, y - 4), min(width, x + text_width + 6), min(height, y + text_height + 4)),
                        fill=(0, 0, 0, 140),
                    )
                    draw.text((x, y), label, font=font, fill=(255, 255, 255, 235))
                    return Image.alpha_composite(frame_image.convert("RGBA"), overlay).convert("RGB")

                with av.open(str(temp_path), mode="w") as output_container:
                    output_stream = output_container.add_stream("mpeg4", rate=rate)
                    output_stream.width = width
                    output_stream.height = height
                    output_stream.pix_fmt = "yuv420p"
                    for frame in input_container.decode(video_stream):
                        array = frame.to_ndarray(format="rgb24")
                        marked_image = _draw_label(Image.fromarray(array))
                        out_frame = av.VideoFrame.from_ndarray(
                            np.asarray(marked_image, dtype=np.uint8), format="rgb24"
                        )
                        for packet in output_stream.encode(out_frame):
                            output_container.mux(packet)
                    for packet in output_stream.encode():
                        output_container.mux(packet)
            marked_path = path
            if remote:
                marked_path = path.with_name(path.stem + ".watermarked.mp4")
            temp_path.replace(marked_path)
            path = marked_path
        except Exception as exc:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except Exception:
                pass
            return {
                "text": label,
                "applied": False,
                "placement": "video_bottom_right",
                "target": str(path),
                "media_type": "video",
                "reason": f"video_watermark_failed:{type(exc).__name__}:{str(exc)[:120]}",
            }
        result = {
            "text": label,
            "applied": True,
            "placement": "video_bottom_right",
            "target": str(path),
            "media_type": "video",
            "note": "visible watermark pixels baked into re-encoded local video frames",
        }
        if remote:
            try:
                relative = path.relative_to(Path(getattr(self.settings, "object_dir", ".")).resolve()).as_posix()
                result["artifact_uri"] = f"local://{relative}"
                result["source_artifact_uri"] = uri
            except ValueError:
                pass
        return result

    def _apply_visible_watermark(
        self, response: dict[str, Any], label: str, *, task_id: str | None = None
    ) -> dict[str, Any]:
        result = response.get("result")
        if isinstance(result, dict):
            artifact_uri = result.get("artifact_uri")
            if isinstance(artifact_uri, str) and artifact_uri:
                clean_uri = artifact_uri.split("?", 1)[0].split("#", 1)[0].casefold()
                suffix = clean_uri.rsplit("/", 1)[-1].rsplit(".", 1)[-1] if "." in clean_uri.rsplit("/", 1)[-1] else ""
                is_video = suffix in {"mp4", "mov", "avi", "mkv", "webm", "m4v"}
                media_mark = (
                    self._watermark_video(artifact_uri, label, task_id=task_id)
                    if is_video
                    else self._watermark_image(artifact_uri, label, task_id=task_id)
                )
                if media_mark is not None:
                    if media_mark.get("applied") and media_mark.get("artifact_uri"):
                        result["artifact_uri"] = media_mark["artifact_uri"]
                    return media_mark
            content = result.get("content")
            if isinstance(content, str) and content.strip():
                if label not in content:
                    separator = "\n\n" if not content.endswith("\n") else "\n"
                    result["content"] = f"{content}{separator}[{label}]"
                return {
                    "text": label,
                    "applied": True,
                    "placement": "text_footer",
                    "target": "result.content",
                    "media_type": "text",
                    "note": "visible label appended to the returned text content",
                }
        return {
            "text": label,
            "applied": False,
            "placement": "none",
            "target": None,
            "media_type": "unknown",
            "reason": "no_renderable_local_artifact_or_text",
        }

    def apply_to_response(
        self,
        *,
        tenant_id: str,
        task_id: str,
        response: dict[str, Any],
        provider: str | None = None,
        model: str | None = None,
        harness_version: str | None = None,
        memory_refs: list[Any] | None = None,
        artifact_id: str | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        mode = self.mode
        now = iso_now()
        content_hash = self._content_hash(response, task_id)
        refs: list[str] = []
        for ref in memory_refs or []:
            if isinstance(ref, Mapping):
                value = ref.get("memory_id") or ref.get("id")
            else:
                value = getattr(ref, "memory_id", None) or getattr(ref, "id", None)
            if value:
                refs.append(str(value))
        watermark = {
            "enabled": True,
            "aigc_label": "AIGC",
            "label": "AI生成",
            "mode": mode,
            "task_id": task_id,
            "tenant_id": tenant_id,
            "provider": provider,
            "model": model,
            "harness_version": harness_version,
            "generated_at": now,
            "content_hash": content_hash,
            "memory_refs": refs,
            "provenance": "heart-sidecar",
        }
        if mode in {"visible", "both"}:
            watermark["visible_watermark"] = self._apply_visible_watermark(
                response, "AI生成", task_id=task_id
            )
        provenance_id = new_id("prov")
        self.db.execute(
            """
            INSERT INTO aigc_provenance
              (id, tenant_id, task_id, artifact_id, content_hash, provider, model,
               harness_version, memory_refs_json, watermark_mode,
               watermark_json, aigc_label, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'AIGC', ?)
            """,
            (
                provenance_id,
                tenant_id,
                task_id,
                artifact_id,
                content_hash,
                provider,
                model,
                harness_version,
                json.dumps(refs, ensure_ascii=False),
                mode,
                json.dumps(watermark, ensure_ascii=False, default=str),
                now,
            ),
        )
        watermark["provenance_id"] = provenance_id
        response["aigc_watermark"] = watermark
        if artifact_id:
            response.setdefault("aigc_artifacts", []).append(
                {"artifact_id": artifact_id, "provenance_id": provenance_id}
            )
        if self.audit is not None:
            try:
                self.audit.log(
                    "aigc.watermark.applied",
                    tenant_id=tenant_id,
                    user_id="watermark-service",
                    trace_id=task_id,
                    resource_type="aigc_provenance",
                    resource_id=provenance_id,
                    status="ok",
                    detail={
                        "provenance_id": provenance_id,
                        "task_id": task_id,
                        "mode": mode,
                        "content_hash": content_hash,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("aigc.watermark.applied", mode=mode)
            except Exception:
                pass
        return watermark

    @staticmethod
    def _public(row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            watermark = json.loads(row.get("watermark_json") or "{}")
        except (TypeError, ValueError):
            watermark = {}
        try:
            refs = json.loads(row.get("memory_refs_json") or "[]")
        except (TypeError, ValueError):
            refs = []
        return {
            "provenance_id": row["id"],
            "id": row["id"],
            "tenant_id": row.get("tenant_id"),
            "task_id": row.get("task_id"),
            "artifact_id": row.get("artifact_id"),
            "content_hash": row.get("content_hash"),
            "provider": row.get("provider"),
            "model": row.get("model"),
            "harness_version": row.get("harness_version"),
            "version": row.get("harness_version"),
            "memory_refs": refs if isinstance(refs, list) else [],
            "watermark_mode": row.get("watermark_mode"),
            "aigc_label": row.get("aigc_label") or "AIGC",
            "watermark": watermark if isinstance(watermark, dict) else {},
            "created_at": row.get("created_at"),
        }

    def query(
        self,
        tenant_id: str,
        *,
        task_id: str | None = None,
        artifact_id: str | None = None,
        content_hash: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if task_id:
            conditions.append("task_id = ?")
            params.append(task_id)
        if artifact_id:
            conditions.append("artifact_id = ?")
            params.append(artifact_id)
        if content_hash:
            conditions.append("content_hash = ?")
            params.append(content_hash)
        rows = self.db.fetchall(
            "SELECT * FROM aigc_provenance WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        items = [self._public(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}


__all__ = ["AigcWatermarkService"]
