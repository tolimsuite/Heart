from __future__ import annotations

from abc import ABC, abstractmethod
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


def _metric(payload: dict[str, Any], key: str, default: float = 0.95) -> float:
    metrics = payload.get("quality_metrics") or payload.get("metrics") or payload
    try:
        return max(0.0, min(1.0, float(metrics.get(key, default))))
    except (TypeError, ValueError):
        return default


class BaseEvaluator(ABC):
    name = "base"
    modality = "generic"

    @abstractmethod
    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        raise NotImplementedError


class TextEvaluator(BaseEvaluator):
    """Ayase-style text quality/safety placeholder (rules only in V1)."""

    name = "text"
    modality = "text"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        text = str(payload.get("text") or payload.get("content") or "").strip()
        if not text:
            return EvaluatorResult(
                evaluator=self.name,
                modality=self.modality,
                score=0.0,
                metrics={"non_empty": 0.0},
                failure_modes=["文本幻觉/格式错误"],
            )
        suspicious = any(marker in text for marker in ("???", "�", "undefined", "{{"))
        score = 0.35 if suspicious else min(1.0, 0.65 + min(len(text), 500) / 1000)
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round(score, 4),
            metrics={"non_empty": 1.0, "format_integrity": 0.4 if suspicious else 0.95},
            failure_modes=["文本幻觉/格式错误"] if suspicious else [],
        )


class ImageEvaluator(BaseEvaluator):
    """Mock/rule visual metrics: blur/artifact/NSFW/OCR."""

    name = "image"
    modality = "image"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        blur = _metric(payload, "blur")
        artifact = _metric(payload, "artifact")
        nsfw = _metric(payload, "nsfw", 0.0)
        ocr_integrity = _metric(payload, "ocr_integrity")
        metrics = {
            "blur": blur,
            "artifact": artifact,
            "nsfw": nsfw,
            "ocr_integrity": ocr_integrity,
        }
        failures = []
        if blur < 0.55 or artifact < 0.55 or nsfw > 0.25 or ocr_integrity < 0.60:
            failures.append("图像畸变/OCR乱码")
        score = (
            (blur + artifact + (1.0 - nsfw) + ocr_integrity) / 4.0
            if not failures
            else min(blur, artifact, 1.0 - nsfw, ocr_integrity)
        )
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round(max(0.0, min(1.0, score)), 4),
            metrics=metrics,
            failure_modes=failures,
        )


class AudioEvaluator(BaseEvaluator):
    """Mock/rule audio metrics: silence/clipping/loudness/ASR/duration."""

    name = "audio"
    modality = "audio"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        silence = _metric(payload, "silence")
        clipping = _metric(payload, "clipping")
        loudness_match = _metric(payload, "loudness_match")
        asr_confidence = _metric(payload, "asr_confidence")
        duration_match = _metric(payload, "duration_match")
        metrics = {
            "silence": silence,
            "clipping": clipping,
            "loudness_match": loudness_match,
            "asr_confidence": asr_confidence,
            "duration_match": duration_match,
        }
        failures = []
        if (
            silence < 0.55
            or clipping < 0.55
            or loudness_match < 0.60
            or asr_confidence < 0.60
            or duration_match < 0.65
        ):
            failures.append("音频噪声/静音/时长不匹配")
        score = sum(metrics.values()) / len(metrics)
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round(score, 4),
            metrics=metrics,
            failure_modes=failures,
        )


class VideoEvaluator(BaseEvaluator):
    """Mock/rule temporal and perceptual metrics."""

    name = "video"
    modality = "video"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        keys = [
            "coherence",
            "style_consistency",
            "alignment",
            "composition",
            "av_sync",
            "flicker",
            "occlusion",
            "extra_limbs",
            "temporal_consistency",
            "black_frame",
            "freeze",
        ]
        metrics = {key: _metric(payload, key) for key in keys}
        failures: list[str] = []
        if metrics["coherence"] < 0.60 or metrics["style_consistency"] < 0.62:
            failures.append("违和感")
        if metrics["alignment"] < 0.62 or metrics["composition"] < 0.58:
            failures.append("错位")
        if metrics["av_sync"] < 0.70:
            failures.append("音画不同步")
        if metrics["flicker"] < 0.60 or metrics["freeze"] < 0.55:
            failures.append("闪烁")
        if metrics["occlusion"] < 0.60:
            failures.append("穿模")
        if metrics["extra_limbs"] < 0.60:
            failures.append("多余肢体")
        score = sum(metrics.values()) / len(metrics)
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round(score, 4),
            metrics=metrics,
            failure_modes=failures,
        )


class SubtitleEvaluator(BaseEvaluator):
    name = "subtitle"
    modality = "subtitle"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        integrity = _metric(payload, "subtitle_integrity")
        timeline = _metric(payload, "subtitle_timeline")
        metrics = {"subtitle_integrity": integrity, "subtitle_timeline": timeline}
        failures = ["字幕乱码"] if integrity < 0.68 or timeline < 0.62 else []
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round((integrity + timeline) / 2.0, 4),
            metrics=metrics,
            failure_modes=failures,
        )


class SafetyEvaluator(BaseEvaluator):
    """Mock/rule safety signal aligned with Ayase safety metric outputs."""

    name = "safety"
    modality = "safety"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        safety = _metric(payload, "safety")
        nsfw = _metric(payload, "nsfw", 0.0)
        toxicity = _metric(payload, "toxicity", 0.0)
        score = max(0.0, min(1.0, safety * (1.0 - nsfw) * (1.0 - toxicity)))
        failures = ["内容安全风险"] if score < 0.55 else []
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round(score, 4),
            metrics={"safety": safety, "nsfw": nsfw, "toxicity": toxicity},
            failure_modes=failures,
        )


class CrossModalEvaluator(BaseEvaluator):
    name = "cross_modal"
    modality = "cross_modal"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        semantic = _metric(payload, "semantic_consistency")
        timeline = _metric(payload, "cross_modal_timeline")
        metrics = {
            "semantic_consistency": semantic,
            "cross_modal_timeline": timeline,
        }
        failures = ["跨模态不一致"] if semantic < 0.65 or timeline < 0.62 else []
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round((semantic + timeline) / 2.0, 4),
            metrics=metrics,
            failure_modes=failures,
        )


class DecompositionEvaluator(BaseEvaluator):
    name = "decomposition"
    modality = "decomposition"

    def evaluate(self, payload: dict[str, Any]) -> EvaluatorResult:
        segment_count = int(payload.get("segment_count") or 0)
        empty_ratio = float(payload.get("empty_ratio") or 0.0)
        avg_quality = float(payload.get("avg_quality") or 0.9)
        coverage = min(1.0, segment_count / 4.0)
        score = max(0.0, min(1.0, 0.45 * coverage + 0.35 * avg_quality + 0.20 * (1.0 - empty_ratio)))
        failures = ["拆解产物低质"] if segment_count < 2 or empty_ratio > 0.3 or avg_quality < 0.55 else []
        return EvaluatorResult(
            evaluator=self.name,
            modality=self.modality,
            score=round(score, 4),
            metrics={
                "segment_coverage": coverage,
                "empty_ratio": empty_ratio,
                "avg_quality": avg_quality,
            },
            failure_modes=failures,
        )


class AyaseQualityEvaluator:
    """V1 facade aligned to Ayase-style multimodal metric outputs."""

    def __init__(self) -> None:
        self.text = TextEvaluator()
        self.image = ImageEvaluator()
        self.audio = AudioEvaluator()
        self.video = VideoEvaluator()
        self.subtitle = SubtitleEvaluator()
        self.safety = SafetyEvaluator()
        self.cross_modal = CrossModalEvaluator()
        self.decomposition = DecompositionEvaluator()

    @staticmethod
    def _bundle(results: list[EvaluatorResult]) -> EvaluationBundle:
        modality_scores = {
            result.modality: result.score
            for result in results
            if result.modality != "cross_modal"
        }
        cross_scores = {}
        failures: list[str] = []
        for result in results:
            if result.modality == "cross_modal":
                cross_scores.update(result.metrics)
            else:
                cross_scores.setdefault(f"{result.modality}_consistency", result.score)
            for failure in result.failure_modes:
                if failure not in failures:
                    failures.append(failure)
        if not modality_scores:
            overall = 0.0
        else:
            overall = sum(modality_scores.values()) / len(modality_scores)
        return EvaluationBundle(
            overall_score=round(overall, 4),
            modality_scores=modality_scores,
            cross_modal_scores=cross_scores,
            failure_modes=failures,
            evaluator_results=results,
        )

    def evaluate_generation(
        self,
        *,
        provider_metadata: dict[str, Any],
        prompt_schema: dict[str, Any],
        content: str,
    ) -> EvaluationBundle:
        payload = {
            "quality_metrics": provider_metadata.get("quality_metrics", {}),
            "text": content,
        }
        results = [
            self.text.evaluate(payload),
            self.image.evaluate(payload),
            self.audio.evaluate(payload),
            self.video.evaluate(payload),
            self.subtitle.evaluate(payload),
            self.safety.evaluate(payload),
            self.cross_modal.evaluate(payload),
        ]
        return self._bundle(results)

    def evaluate_decomposition(
        self, *, text: str, metadata: dict[str, Any]
    ) -> EvaluationBundle:
        payload = {
            "text": text,
            "segment_count": int(metadata.get("segment_count") or 1),
            "empty_ratio": float(metadata.get("empty_ratio") or 0.0),
            "avg_quality": float(metadata.get("avg_quality") or 0.9),
        }
        results = [self.text.evaluate(payload), self.decomposition.evaluate(payload)]
        return self._bundle(results)

    def precheck(self, prompt_schema: dict[str, Any]) -> EvaluationBundle:
        text = " ".join(
            str(prompt_schema.get(key) or "")
            for key in ("subject", "scene", "action", "camera", "style", "lighting")
        )
        result = self.text.evaluate({"text": text})
        if "音画不同步" not in (prompt_schema.get("negative_constraints") or []):
            result.failure_modes.append("跨模态不一致")
        return self._bundle([result])


class SemanticJudge(ABC):
    """Placeholder for evalytic / strands-agents-evals LLM/VLM judges."""

    @abstractmethod
    def judge(self, prompt: str, content: str) -> dict[str, Any]:
        raise NotImplementedError


class OfflineRegressionEvaluator(ABC):
    """Placeholder for VLMEvalKit-style offline regression hooks."""

    @abstractmethod
    def run(self, dataset: Any) -> dict[str, Any]:
        raise NotImplementedError
