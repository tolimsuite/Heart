from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

from app.core.config.settings import Settings
from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import new_id, sha256_bytes, sha256_text
from app.domain.models.dedup import VideoFingerprint
from app.domain.ports import (
    AuditPort,
    DatabasePort,
    TaskEngine,
    TaskRepositoryPort,
    VideoFingerprinter,
)
from app.capabilities.generation.orchestration.ingress import IngressGateway
from app.core.contracts import DecomposeTaskRequest, VideoCreateRequest
from app.capabilities.media.video.pipeline import VideoPipeline
from app.core.observability.logging import log_event, set_trace_id


def _queue_mode(engine: Any) -> bool:
    return str(getattr(engine, "mode", "synchronous")).strip().casefold() in {"queue", "durable"}


class VideoService:
    def __init__(
        self,
        *,
        db: DatabasePort,
        settings: Settings,
        ingress: IngressGateway,
        audit: AuditPort,
        task_repository: TaskRepositoryPort,
        task_engine: TaskEngine,
        pipeline: VideoPipeline,
        video_fingerprinter: VideoFingerprinter,
        cache: Any | None = None,
        metrics: Any | None = None,
        version_service: Any | None = None,
        url_guard: Any | None = None,
        virus_scan_service: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.ingress = ingress
        self.audit = audit
        self.tasks = task_repository
        self.engine = task_engine
        self.pipeline = pipeline
        self.fingerprinter = video_fingerprinter
        self.cache = cache
        self.metrics = metrics
        self.version_service = version_service
        self.url_guard = url_guard
        self.virus_scan_service = virus_scan_service

    def create_video(self, request: VideoCreateRequest) -> dict[str, Any]:
        context = self.ingress.begin(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            operation="video.create",
        )
        set_trace_id(context.trace_id)
        if str(request.uri).lower().startswith(("http://", "https://")):
            guard = self.url_guard
            if guard is None:
                from app.capabilities.governance.compliance.url_guard import UrlGuard

                guard = UrlGuard(self.settings)
            guard_result = guard.validate(str(request.uri), purpose="video")
            if not guard_result.get("allowed"):
                self.audit.log(
                    "compliance.url.blocked",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="video",
                    resource_id=None,
                    status="warning",
                    detail={
                        "purpose": "video",
                        "reason": guard_result.get("reason"),
                    },
                )
                if self.metrics is not None:
                    try:
                        self.metrics.incr("compliance.url.blocked", purpose="video")
                    except Exception:
                        pass
                raise ValidationError(
                    "video URL blocked by fetch guard",
                    details={"reason": guard_result.get("reason")},
                )
        if self.virus_scan_service is not None and getattr(
            self.virus_scan_service, "enabled", False
        ):
            scan_path = request.uri if Path(request.uri).is_file() else None
            scan = self.virus_scan_service.scan(
                None if scan_path else request.uri,
                filename=request.filename,
                path=scan_path,
                tenant_id=request.tenant_id,
            )
            if not scan.get("allowed"):
                self.audit.log(
                    "compliance.virus.blocked",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="video",
                    resource_id=None,
                    status="warning",
                    detail={
                        "status": scan.get("status"),
                        "reason": scan.get("reason"),
                        "backend": scan.get("backend"),
                    },
                )
                raise ValidationError(
                    "video source failed virus scan",
                    details={
                        "status": scan.get("status"),
                        "reason": scan.get("reason"),
                    },
                )
        video_id = new_id("video")
        sha256 = None
        size_bytes = request.size_bytes
        path = Path(request.uri)
        if path.is_file():
            data = path.read_bytes()
            sha256 = sha256_bytes(data)
            size_bytes = len(data)
        else:
            sha256 = sha256_text(request.uri)
            size_bytes = size_bytes or 0
        requested_fingerprinter = self.settings.video_fingerprinter.casefold()
        if requested_fingerprinter != "mock" and not _queue_mode(self.engine):
            digest = sha256_text(request.uri)
            fingerprint = VideoFingerprint(
                phash=digest[:16],
                pdq_hash=digest[:16],
                frame_count=0,
                duration_ms=int(request.metadata.get("duration_ms") or 12000),
                placeholder=True,
                backend="pending_queue",
                requested_backend=requested_fingerprinter,
                degraded=True,
                degradation_reason="requires_queue_task_engine",
            )
        elif requested_fingerprinter != "mock" and _queue_mode(self.engine):
            # Keep source creation fast; the real fingerprint is computed in
            # the queued Worker before the media pipeline starts.
            digest = sha256_text(request.uri)
            fingerprint = VideoFingerprint(
                phash=digest[:16],
                pdq_hash=digest[:16],
                frame_count=0,
                duration_ms=int(request.metadata.get("duration_ms") or 12000),
                placeholder=True,
                backend="pending_queue",
                requested_backend=requested_fingerprinter,
                degraded=True,
                degradation_reason="fingerprint_deferred_to_worker",
            )
        else:
            fingerprint = self.fingerprinter.fingerprint(
                request.uri,
                {
                    **request.metadata,
                    "size_bytes": size_bytes,
                },
            )
        duplicate_of_video_id = None
        duplicate_decision = "suspected_duplicate"
        existing_videos = self.db.fetchall(
            "SELECT id, sha256, fingerprint_json FROM video_source WHERE tenant_id = ?",
            (request.tenant_id,),
        )
        for existing in existing_videos:
            if sha256 and existing.get("sha256") == sha256:
                duplicate_of_video_id = existing["id"]
                duplicate_decision = "duplicate"
                break
            try:
                candidate = VideoFingerprint(**json.loads(existing["fingerprint_json"] or "{}"))
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if self.fingerprinter.compare(fingerprint, candidate) >= 0.90:
                duplicate_of_video_id = existing["id"]
                duplicate_decision = "duplicate"
                break
        self.db.execute(
            """
            INSERT INTO video_source
              (id, tenant_id, user_id, uri, filename, mime_type, size_bytes,
               sha256, status, metadata_json, fingerprint_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?, datetime('now'))
            """,
            (
                video_id,
                request.tenant_id,
                request.user_id,
                request.uri,
                request.filename or path.name,
                request.mime_type,
                size_bytes,
                sha256,
                json.dumps(request.metadata, ensure_ascii=False),
                json.dumps(fingerprint.model_dump(), ensure_ascii=False),
            ),
        )
        if duplicate_of_video_id:
            self.db.execute(
                """
                INSERT INTO dedup_relation
                  (id, tenant_id, source_type, source_id, candidate_type,
                   candidate_id, level, dedup_level, similarity, decision,
                   created_at, updated_at)
                VALUES (?, ?, 'video', ?, 'video', ?, 'file', 'file', ?, ?,
                        datetime('now'), datetime('now'))
                """,
                (
                    new_id("dedup"),
                    request.tenant_id,
                    video_id,
                    duplicate_of_video_id,
                    1.0,
                    duplicate_decision,
                ),
            )
            if self.metrics is not None:
                try:
                    self.metrics.record_dedup(duplicate_decision)
                except Exception:
                    pass
        self.audit.log(
            "video.created",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            trace_id=context.trace_id,
            resource_type="video",
            resource_id=video_id,
            detail={
                "uri": request.uri,
                "sha256": sha256,
                "video_fingerprint": fingerprint.model_dump(),
            },
        )
        if getattr(fingerprint, "degraded", False):
            self.audit.log(
                "media.fingerprint.degraded",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="video",
                resource_id=video_id,
                status="warning",
                detail={
                    "requested_backend": getattr(
                        fingerprint, "requested_backend", "provena_audit"
                    ),
                    "effective_backend": getattr(fingerprint, "backend", "mock"),
                    "reason": getattr(
                        fingerprint, "degradation_reason", "fingerprint_degraded"
                    ),
                },
            )
        return {
            "video_id": video_id,
            "tenant_id": request.tenant_id,
            "user_id": request.user_id,
            "uri": request.uri,
            "filename": request.filename or path.name,
            "sha256": sha256,
            "size_bytes": size_bytes,
            "video_fingerprint": fingerprint.model_dump(),
            "duplicate_of_video_id": duplicate_of_video_id,
            "status": "ready",
        }

    def _video(self, video_id: str, tenant_id: str | None = None) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM video_source WHERE id = ?", (video_id,))
        if not row:
            raise NotFoundError("video not found", details={"video_id": video_id})
        if tenant_id is not None and row.get("tenant_id") != tenant_id:
            raise NotFoundError("video not found", details={"video_id": video_id})
        row["metadata"] = json.loads(row.pop("metadata_json") or "{}")
        fingerprint = json.loads(row.pop("fingerprint_json") or "{}")
        row["video_fingerprint"] = fingerprint.get("phash")
        row["video_fingerprint_info"] = fingerprint
        return row

    def _task_lineage(
        self,
        *,
        tenant_id: str,
        child_task: dict[str, Any],
        parent_task: dict[str, Any],
        relation: str,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO lineage
              (id, tenant_id, child_type, child_id, parent_type, parent_id,
               relation, depth, metadata_json, created_at)
            VALUES (?, ?, 'task', ?, 'task', ?, ?, ?, ?, datetime('now'))
            """,
            (
                new_id("lineage"),
                tenant_id,
                child_task["id"],
                parent_task["id"],
                relation,
                child_task.get("depth", 0),
                json.dumps(
                    {
                        "pipeline_version": child_task.get("pipeline_version"),
                        "trigger_type": child_task.get("trigger_type"),
                    },
                    ensure_ascii=False,
                ),
            ),
        )

    def _run_task(
        self, task: dict[str, Any], video: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        if (
            self.settings.video_fingerprinter.casefold() != "mock"
            and _queue_mode(self.engine)
        ):
            try:
                real_fingerprint = self.fingerprinter.fingerprint(
                    video.get("uri", ""), video.get("metadata", {})
                )
                video["video_fingerprint_info"] = real_fingerprint.model_dump()
                video["video_fingerprint"] = real_fingerprint.phash
                self.db.execute(
                    "UPDATE video_source SET fingerprint_json = ? WHERE id = ?",
                    (
                        json.dumps(
                            real_fingerprint.model_dump(), ensure_ascii=False
                        ),
                        video["id"],
                    ),
                )
                if real_fingerprint.degraded:
                    self.audit.log(
                        "media.fingerprint.degraded",
                        tenant_id=video.get("tenant_id") or "unknown",
                        user_id=video.get("user_id") or "unknown",
                        trace_id=str(task.get("trace_id") or task["id"]),
                        resource_type="video",
                        resource_id=video["id"],
                        status="warning",
                        detail={
                            "requested_backend": real_fingerprint.requested_backend,
                            "effective_backend": real_fingerprint.backend,
                            "reason": real_fingerprint.degradation_reason,
                        },
                    )
            except Exception as exc:
                self.audit.log(
                    "media.fingerprint.failed",
                    tenant_id=video.get("tenant_id") or "unknown",
                    user_id=video.get("user_id") or "unknown",
                    trace_id=str(task.get("trace_id") or task["id"]),
                    resource_type="video",
                    resource_id=video["id"],
                    status="warning",
                    detail={"reason": f"{type(exc).__name__}: {exc}"},
                )
        return self.pipeline.run(task, video, options)

    @staticmethod
    def _normalize_recursive_scope(scope: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(scope, dict):
            return None
        scene_index = scope.get("scene_index")
        if scene_index is None:
            return None
        scope_type = str(scope.get("scope_type") or "scene").strip().casefold()
        if scope_type not in {"scene", "shot", "segment"}:
            scope_type = "scene"
        child_scope: dict[str, Any] = {
            "scope_type": scope_type,
            "scene_index": int(scene_index),
            "reason": str(scope.get("reason") or ""),
            "summary": str(scope.get("summary") or ""),
            "shot_count": int(scope.get("shot_count") or 0),
            "start_ms": int(scope.get("start_ms") or 0),
            "end_ms": int(scope.get("end_ms") or 0),
        }
        if scope.get("shot_index") is not None:
            try:
                child_scope["shot_index"] = int(scope["shot_index"])
            except (TypeError, ValueError):
                pass
        if scope.get("segment_id"):
            child_scope["segment_id"] = str(scope["segment_id"])
        return child_scope

    def _spawn_recursive_children(
        self,
        *,
        parent_task: dict[str, Any],
        video: dict[str, Any],
        recursive_plan: dict[str, Any] | None,
        options: dict[str, Any],
    ) -> list[str]:
        if not bool(
            getattr(self.settings, "recursive_decompose_enabled", True)
        ):
            return []
        if not recursive_plan or not recursive_plan.get("should_recurse"):
            return []
        max_depth = int(options.get("max_depth", 2))
        if parent_task["depth"] >= max_depth:
            return []
        child_ids: list[str] = []
        queue_mode = _queue_mode(self.engine)
        for raw_scope in recursive_plan.get("child_scopes", []):
            child_scope = self._normalize_recursive_scope(raw_scope)
            if child_scope is None:
                continue
            scope_type = child_scope["scope_type"]
            scene_index = child_scope["scene_index"]
            if scope_type == "scene":
                idempotency_key = f"{parent_task['id']}:scene:{scene_index}"
            elif scope_type == "shot":
                idempotency_key = (
                    f"{parent_task['id']}:shot:{scene_index}:"
                    f"{child_scope.get('shot_index')}"
                )
            else:
                idempotency_key = (
                    f"{parent_task['id']}:segment:"
                    f"{child_scope.get('segment_id') or (str(scene_index) + ':' + str(child_scope.get('shot_index')))}"
                )
            existing = self.tasks.find_idempotent(
                parent_task["tenant_id"], "video_decompose", idempotency_key
            )
            if existing:
                child_ids.append(existing["id"])
                continue
            child_task_id = new_id("task")
            child_task = self.tasks.create(
                tenant_id=parent_task["tenant_id"],
                user_id=parent_task["user_id"],
                task_type="video_decompose",
                status="queued" if queue_mode else "running",
                parent_task_id=parent_task["id"],
                depth=parent_task["depth"] + 1,
                pipeline_version=parent_task["pipeline_version"],
                scope_json=child_scope,
                trigger_type="recursive",
                idempotency_key=idempotency_key,
                video_id=video["id"],
                input_data={"scope": child_scope},
                task_id=child_task_id,
            )
            self._task_lineage(
                tenant_id=parent_task["tenant_id"],
                child_task=child_task,
                parent_task=parent_task,
                relation="recursive_child",
            )
            child_options = copy.deepcopy(options)
            child_options["scope"] = child_scope
            child_options["recursive"] = True
            child_options["max_depth"] = max_depth
            child_ids.append(child_task_id)
            if queue_mode:
                if bool(getattr(self.engine, "durable", False)):
                    self.engine.enqueue(
                        child_task_id,
                        "video_decompose",
                        {"options": child_options, "include_diff": False},
                    )
                else:
                    def _run_child(
                        task_obj: dict[str, Any] = child_task,
                        opts: dict[str, Any] = child_options,
                    ) -> dict[str, Any]:
                        try:
                            result = self._run_task(task_obj, video, opts)
                            if opts.get("recursive"):
                                sub_ids = self._spawn_recursive_children(
                                    parent_task=task_obj,
                                    video=video,
                                    recursive_plan=result.get("recursive_plan"),
                                    options=opts,
                                )
                                result["child_task_ids"] = sub_ids
                            self.tasks.update(
                                task_obj["id"],
                                status=result.get("status", "succeeded"),
                                output=result,
                                finished=True,
                            )
                            return result
                        except Exception as exc:
                            self.tasks.update(
                                task_obj["id"],
                                status="failed",
                                error=str(exc),
                                finished=True,
                            )
                            return {"status": "failed", "error": str(exc)}

                    self.engine.submit(child_task_id, _run_child)
                continue
            self.tasks.update(child_task_id, started=True)
            try:
                child_result = self._run_task(child_task, video, child_options)
                self.tasks.update(
                    child_task_id,
                    status=child_result.get("status", "succeeded"),
                    output=child_result,
                    finished=True,
                )
                child_ids.extend(
                    self._spawn_recursive_children(
                        parent_task=child_task,
                        video=video,
                        recursive_plan=child_result.get("recursive_plan"),
                        options=child_options,
                    )
                )
            except Exception as exc:
                self.tasks.update(
                    child_task_id, status="failed", error=str(exc), finished=True
                )
        return child_ids

    def run_durable_job(
        self, task: dict[str, Any], payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Rebuild and execute a queued video_decompose job after a worker (re)start."""

        payload = dict(payload or {})
        task_id = str(task.get("id") or task.get("task_id") or "")
        stored = self.tasks.get(task_id) or task
        video_id = stored.get("video_id")
        if not video_id:
            raise ValidationError("queued video_decompose task has no video_id")
        video = self._video(str(video_id), stored.get("tenant_id"))
        options = copy.deepcopy(payload.get("options") or {})
        if not options:
            input_data = stored.get("input_json") or {}
            if isinstance(input_data, dict):
                options = copy.deepcopy(input_data.get("options") or {})
                if "scope" in input_data and "scope" not in options:
                    options["scope"] = input_data["scope"]
        job_result = self._run_task(stored, video, options)
        if options.get("recursive"):
            child_ids = self._spawn_recursive_children(
                parent_task=stored,
                video=video,
                recursive_plan=job_result.get("recursive_plan"),
                options=options,
            )
            job_result["child_task_ids"] = child_ids
        include_diff = bool(payload.get("include_diff", True))
        if (
            include_diff
            and stored.get("parent_task_id")
            and self.version_service is not None
        ):
            try:
                diff = self.version_service.diff(
                    task_id,
                    str(stored["parent_task_id"]),
                    tenant_id=stored.get("tenant_id"),
                )
                job_result["diff_summary"] = diff.get("diff_summary") or diff
            except Exception:
                pass
        return job_result

    def submit_decompose(self, request: DecomposeTaskRequest) -> dict[str, Any]:
        if (
            request.trigger_type == "incremental"
            and not bool(
                getattr(self.settings, "incremental_decompose_enabled", True)
            )
        ):
            raise ValidationError(
                "incremental decomposition is disabled",
                details={"trigger_type": "incremental"},
            )
        context = self.ingress.begin(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            operation="video.decompose",
        )
        set_trace_id(context.trace_id)
        _metric_started = time.perf_counter()
        video = self._video(request.video_id, request.tenant_id)
        cache_key = (
            f"idempotency:{request.tenant_id}:video_decompose:"
            f"{request.idempotency_key}"
            if request.idempotency_key
            else None
        )
        if request.idempotency_key:
            try:
                cached_task_id = (
                    self.cache.get(cache_key)
                    if self.cache is not None and cache_key
                    else None
                )
            except Exception:
                cached_task_id = None
            if cached_task_id:
                cached_task = self.tasks.get(str(cached_task_id))
                if cached_task:
                    self.audit.log(
                        "task.idempotent_replay",
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        trace_id=context.trace_id,
                        resource_type="task",
                        resource_id=cached_task["id"],
                        detail={
                            "idempotency_key": request.idempotency_key,
                            "cache": "hit",
                        },
                    )
                    return {
                        "task_id": cached_task["id"],
                        "status": cached_task["status"],
                        "idempotent_replay": True,
                        "result": cached_task["output_json"],
                    }
            existing = self.tasks.find_idempotent(
                request.tenant_id, "video_decompose", request.idempotency_key
            )
            if existing:
                if self.cache is not None and cache_key:
                    try:
                        self.cache.set(cache_key, str(existing["id"]), 86_400)
                    except Exception:
                        pass
                self.audit.log(
                    "task.idempotent_replay",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="task",
                    resource_id=existing["id"],
                    detail={"idempotency_key": request.idempotency_key},
                )
                return {
                    "task_id": existing["id"],
                    "status": existing["status"],
                    "idempotent_replay": True,
                    "result": existing["output_json"],
                }

        parent_task = None
        if request.parent_task_id:
            parent_task = self.tasks.get(request.parent_task_id)
            if not parent_task:
                raise NotFoundError(
                    "parent task not found",
                    details={"parent_task_id": request.parent_task_id},
                )
            expected_min = parent_task["depth"] + 1
            if request.depth is not None and request.depth < expected_min:
                raise ValidationError(
                    "depth must be greater than parent depth",
                    details={"minimum_depth": expected_min},
                )

        depth = (
            request.depth
            if request.depth is not None
            else (parent_task["depth"] + 1 if parent_task else 0)
        )
        trigger_type = "rerun" if request.rerun else request.trigger_type
        if parent_task and trigger_type == "initial":
            trigger_type = "incremental"
        queue_mode = _queue_mode(self.engine)
        durable_mode = bool(getattr(self.engine, "durable", False))

        task = self.tasks.create(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            task_type="video_decompose",
            status="queued" if queue_mode else "running",
            parent_task_id=request.parent_task_id,
            depth=depth,
            pipeline_version=request.pipeline_version,
            scope_json=request.scope_json,
            trigger_type=trigger_type,
            idempotency_key=request.idempotency_key,
            video_id=video["id"],
            input_data={**request.model_dump(), "trace_id": context.trace_id},
            task_id=context.task_id,
        )
        if not queue_mode:
            self.tasks.update(task["id"], started=True)
        if self.cache is not None and cache_key:
            try:
                self.cache.set(cache_key, str(task["id"]), 86_400)
            except Exception:
                pass
        if parent_task:
            self._task_lineage(
                tenant_id=request.tenant_id,
                child_task=task,
                parent_task=parent_task,
                relation="rerun_of" if trigger_type == "rerun" else "derived_from",
            )

        options = copy.deepcopy(request.options)
        if request.scope_json:
            options["scope"] = request.scope_json

        def run_job() -> dict[str, Any]:
            job_result = self._run_task(task, video, options)
            if options.get("recursive"):
                child_ids = self._spawn_recursive_children(
                    parent_task=task,
                    video=video,
                    recursive_plan=job_result.get("recursive_plan"),
                    options=options,
                )
                job_result["child_task_ids"] = child_ids
            if request.parent_task_id and self.version_service is not None:
                try:
                    diff = self.version_service.diff(
                        task["id"],
                        request.parent_task_id,
                        tenant_id=request.tenant_id,
                    )
                    job_result["diff_summary"] = diff.get("diff_summary") or diff
                except Exception:
                    pass
            return job_result

        try:
            if queue_mode:
                if durable_mode:
                    submission = self.engine.enqueue(
                        task["id"],
                        "video_decompose",
                        {
                            "options": options,
                            "include_diff": bool(request.parent_task_id),
                        },
                    )
                else:
                    submission = self.engine.submit(task["id"], run_job)
                queued_result = {
                    **submission,
                    "task_id": task["id"],
                    "video_id": video["id"],
                    "status": "queued",
                    "counts": {},
                    "segments_preview": [],
                    "artifacts_preview": [],
                    "recursive_plan": {},
                    "pipeline_version": request.pipeline_version,
                    "depth": depth,
                    "parent_task_id": request.parent_task_id,
                    "quality_summary": {},
                    "memory_duplicates_detail": [],
                    "run_id": None,
                    "scope": request.scope_json,
                }
                self.audit.log(
                    "video.decompose.queued",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="task",
                    resource_id=task["id"],
                    detail={
                        "parent_task_id": request.parent_task_id,
                        "depth": depth,
                        "pipeline_version": request.pipeline_version,
                        "execution_mode": str(getattr(self.engine, "mode", "queue")),
                    },
                )
                if self.metrics is not None:
                    try:
                        self.metrics.record_task(
                            "video_decompose",
                            "queued",
                            (time.perf_counter() - _metric_started) * 1000,
                        )
                    except Exception:
                        pass
                return {
                    "task_id": task["id"],
                    "status": submission["status"],
                    "parent_task_id": request.parent_task_id,
                    "depth": depth,
                    "pipeline_version": request.pipeline_version,
                    "trigger_type": trigger_type,
                    "idempotent_replay": False,
                    "result": queued_result,
                }

            result = self.engine.submit(
                task["id"], run_job
            )
            self.tasks.update(
                task["id"],
                status=result.get("status", "succeeded"),
                output=result,
                finished=True,
            )
            self.audit.log(
                "video.decompose.completed",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task["id"],
                detail={
                    "parent_task_id": request.parent_task_id,
                    "depth": depth,
                    "pipeline_version": request.pipeline_version,
                    "trigger_type": trigger_type,
                    "segment_count": result.get("counts", {}).get("segments"),
                    "memory_written": result.get("counts", {}).get("memory_written"),
                    "duplicates": result.get("counts", {}).get("memory_duplicates"),
                },
            )
            if self.metrics is not None:
                try:
                    self.metrics.record_task(
                        "video_decompose",
                        str(result.get("status", "succeeded")),
                        (time.perf_counter() - _metric_started) * 1000,
                    )
                except Exception:
                    pass
            log_event(
                "task.video_decompose.completed",
                task_id=task["id"],
                status=result.get("status"),
            )
            return {
                "task_id": task["id"],
                "status": result.get("status", "succeeded"),
                "parent_task_id": request.parent_task_id,
                "depth": depth,
                "pipeline_version": request.pipeline_version,
                "trigger_type": trigger_type,
                "idempotent_replay": False,
                "result": result,
            }
        except Exception as exc:
            if self.metrics is not None:
                try:
                    self.metrics.record_task(
                        "video_decompose",
                        "failed",
                        (time.perf_counter() - _metric_started) * 1000,
                    )
                except Exception:
                    pass
            self.tasks.update(
                task["id"], status="failed", error=str(exc), finished=True
            )
            self.audit.log(
                "video.decompose.failed",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task["id"],
                status="error",
                detail={"error": str(exc)},
            )
            raise

    def list_video_segments(
        self, video_id: str, tenant_id: str | None = None
    ) -> dict[str, Any]:
        video = self._video(video_id, tenant_id)
        rows = self.db.fetchall(
            "SELECT * FROM segment WHERE video_id = ? ORDER BY sequence, created_at",
            (video_id,),
        )
        segments = []
        for row in rows:
            item = dict(row)
            item["entities"] = json.loads(item.pop("entities_json") or "[]")
            item["embedding_preview"] = json.loads(
                item.pop("embedding_json") or "[]"
            )[:8]
            item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
            artifacts = self.db.fetchall(
                "SELECT * FROM artifact WHERE segment_id = ? ORDER BY created_at",
                (row["id"],),
            )
            for artifact in artifacts:
                artifact["metadata"] = json.loads(
                    artifact.pop("metadata_json") or "{}"
                )
            item["artifacts"] = artifacts
            memories = self.db.fetchall(
                """
                SELECT m.id, m.memory_type, m.status, m.duplicate_of_memory_id,
                       m.similarity, m.importance, m.ttl_at
                FROM memory_item m
                JOIN lineage l
                  ON l.child_type = 'memory' AND l.child_id = m.id
                WHERE l.parent_type = 'segment' AND l.parent_id = ?
                ORDER BY m.created_at
                """,
                (row["id"],),
            )
            item["memory_items"] = memories
            segments.append(item)
        return {
            "video_id": video_id,
            "video": video,
            "count": len(segments),
            "segments": segments,
        }
