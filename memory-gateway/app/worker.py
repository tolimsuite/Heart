from __future__ import annotations

from app.container import build_container
from app.config.settings import get_settings
from app.infrastructure.tasks.durable_queue_engine import DurableQueueTaskEngine
from app.infrastructure.tasks.queue_engine import QueueTaskEngine


def main() -> None:
    settings = get_settings()
    mode = settings.task_engine.casefold().strip()
    if mode not in {"queue", "durable"}:
        print(
            "MEMORY_GATEWAY_TASK_ENGINE is not queue or durable; "
            "synchronous mode has no separate worker."
        )
        return
    container = build_container(settings)
    engine = container.task_engine
    if isinstance(engine, DurableQueueTaskEngine):
        print("memory-gateway worker started (durable database queue)")
        engine.run_forever()
        return
    if not isinstance(engine, QueueTaskEngine):
        print("task engine is not queue-capable")
        return
    print("memory-gateway worker started (in-process queue fallback)")
    engine.run_forever()


if __name__ == "__main__":
    main()
