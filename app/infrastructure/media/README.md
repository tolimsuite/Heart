# Media Node Adapters

V1/V2-2 keeps every video-pipeline node on deterministic Mock implementations
when its optional backend is unavailable. This package contains lazy adapters
for PyAV, PySceneDetect/TransNetV2, keyframes, OCR, ASR, visual captioning,
summarization, embeddings, and proven-audit-style fingerprints.

The default configuration is `mock` for every node. A requested real backend
is attempted only inside the pipeline/worker path; missing dependencies,
credentials, models or local media samples fall back to the matching Mock node
and set `degraded=True` with `requested_backend` and `degradation_reason` on
the node output. The composition root reports degradation events to the task
and audit stream.

The public `/api/v1/*` contract is unchanged. A pipeline containing any
degraded media node returns `status=partial` while preserving its normal result
fields.
