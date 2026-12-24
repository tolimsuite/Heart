from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProviderRequest(BaseModel):
    """Provider boundary model.

    ``prompt`` is the exact vendor-bound text. The orchestration layer decides
    whether that is the verbatim user prompt (default) or an explicitly
    enabled harness expansion; internal template text stays in metadata.
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    trace_id: str
    provider: str
    model: str
    prompt: str
    params: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProviderResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    artifact_uri: str
    provider: str
    model_version: str
    metadata: dict[str, Any] = Field(default_factory=dict)
