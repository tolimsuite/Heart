from __future__ import annotations

from enum import Enum


class TaskState(str, Enum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    POLLING = "polling"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELED = "canceled"


TERMINAL_TASK_STATES = {
    TaskState.SUCCESS.value,
    "succeeded",
    TaskState.PARTIAL.value,
    TaskState.FAILED.value,
    TaskState.TIMEOUT.value,
    TaskState.CANCELED.value,
}
