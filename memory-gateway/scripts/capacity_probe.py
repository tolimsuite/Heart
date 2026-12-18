from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from starlette.exceptions import StarletteDeprecationWarning

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated.*",
    category=StarletteDeprecationWarning,
)

from app.config.settings import Settings  # noqa: E402
from app.domain.ids import iso_now  # noqa: E402
from app.main import create_app  # noqa: E402


def _pct(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * percentile)))
    return round(ordered[index], 3)


def _summary(samples: list[tuple[str, float, int]]) -> dict[str, Any]:
    elapsed = [ms for _, ms, _ in samples]
    ok = [ms for _, ms, code in samples if 200 <= code < 400]
    failures = [code for _, _, code in samples if not 200 <= code < 400]
    per_endpoint: dict[str, Any] = {}
    for name in sorted({name for name, _, _ in samples}):
        group = [ms for endpoint, ms, code in samples if endpoint == name and 200 <= code < 400]
        per_endpoint[name] = {
            "count": sum(1 for endpoint, _, _ in samples if endpoint == name),
            "ok_count": len(group),
            "avg_ms": round(statistics.fmean(group), 3) if group else 0.0,
            "p95_ms": _pct(group, 0.95),
        }
    total_ms = sum(elapsed)
    return {
        "total_requests": len(samples),
        "ok_count": len(ok),
        "error_count": len(failures),
        "error_codes": failures[:20],
        "throughput_rps": round(len(samples) / (total_ms / 1000), 2) if total_ms > 0 else 0.0,
        "latency_ms": {
            "p50": _pct(elapsed, 0.50),
            "p95": _pct(elapsed, 0.95),
            "p99": _pct(elapsed, 0.99),
            "max": round(max(elapsed), 3) if elapsed else 0.0,
        },
        "per_endpoint": per_endpoint,
    }


def run_probe(
    iterations: int = 10,
    warmup: int = 1,
    concurrency: int = 1,
    db_url: str | None = None,
) -> dict[str, Any]:
    """Run a single-process, mock-provider probe against the real ASGI routes."""

    concurrency = max(1, int(concurrency or 1))
    data_dir = Path(tempfile.mkdtemp(prefix="memory-gateway-capacity-"))
    settings = Settings(
        base_dir=PROJECT_ROOT,
        data_dir=data_dir,
        db_path=data_dir / "capacity.sqlite",
        object_dir=data_dir / "objects",
        vector_path=data_dir / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        db_url=db_url,
    )
    app = create_app(settings)
    samples: list[tuple[str, float, int]] = []
    with TestClient(app) as client:
        def timed(name: str, method: str, url: str, **kwargs: Any) -> int:
            start = time.perf_counter()
            response = getattr(client, method)(url, **kwargs)
            elapsed = (time.perf_counter() - start) * 1000
            samples.append((name, elapsed, response.status_code))
            return response.status_code

        for _ in range(max(0, warmup)):
            timed("health", "get", "/health")
            timed("metrics", "get", "/metrics")
        def one_iteration(i: int) -> None:
            timed(
                "generation",
                "post",
                "/api/v1/generation/tasks",
                json={
                    "raw_prompt": f"容量基线 {i}: 雨夜上海街头，主角撑伞走过霓虹灯，电影感，5秒",
                    "project_id": "capacity_probe",
                },
            )
            timed(
                "memory_write",
                "post",
                "/api/v1/memory/write",
                json={
                    "content": f"容量基线记忆 {i}: 分镜需要保持角色服装、道具状态和空间轴线一致。",
                    "project_id": "capacity_probe",
                    "source_type": "document",
                },
            )
            timed(
                "memory_search",
                "post",
                "/api/v1/memory/search",
                json={"query": f"容量基线记忆 {i} 角色服装", "top_k": 3},
            )
            timed("health", "get", "/health")

        if concurrency == 1:
            for i in range(max(0, iterations)):
                one_iteration(i)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                list(pool.map(one_iteration, range(max(0, iterations))))
        data = _summary(samples)
    return {
        "generated_at": iso_now(),
        "scenario": "single_process_mixed_mock",
        "iterations": iterations,
        "warmup": warmup,
        "concurrency": concurrency,
        "database": "postgresql" if db_url else "sqlite",
        "task_engine": "synchronous",
        "providers": "mock/local",
        "limitations": (
            "单进程 TestClient 基线，不代表多进程或真实网络/真实模型吞吐；"
            "仍使用 mock/local provider，仅覆盖 API/SQLite 或 PostgreSQL 数据路径。"
        ),
        **data,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="memory-gateway local capacity baseline probe")
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--db-url", default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    result = run_probe(
        iterations=args.iterations,
        warmup=args.warmup,
        concurrency=args.concurrency,
        db_url=args.db_url,
    )
    output = json.dumps(result, ensure_ascii=False, indent=2)
    print(output)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    return 0 if result["error_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
