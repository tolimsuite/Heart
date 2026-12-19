from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EvaluatorResult(BaseModel):
    evaluator: str
    modality: str
    score: float
    metrics: dict[str, float] = Field(default_factory=dict)
    failure_modes: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class EvaluationBundle(BaseModel):
    overall_score: float
    modality_scores: dict[str, float] = Field(default_factory=dict)
    cross_modal_scores: dict[str, float] = Field(default_factory=dict)
    failure_modes: list[str] = Field(default_factory=list)
    evaluator_results: list[EvaluatorResult] = Field(default_factory=list)


class QualityResult(BaseModel):
    quality_score: float = Field(ge=0, le=1)
    overall_score: float | None = Field(default=None, ge=0, le=1)
    modality_scores: dict[str, float] = Field(default_factory=dict)
    cross_modal_scores: dict[str, float] = Field(default_factory=dict)
    failure_modes: list[str] = Field(default_factory=list)
    decision: str
    retry_action: str
    human_review_required: bool = False
    details: dict[str, Any] = Field(default_factory=dict)

    def model_post_init(self, __context: Any) -> None:
        if self.overall_score is None:
            self.overall_score = self.quality_score
