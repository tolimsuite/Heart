# 变更提案：V7-1 真实 AI 节点适配器与 Mock 契约

> 状态：已完成（2026-12-18）。第六项：先把真实适配器接口做好，凭据后续手动配置；当前不接真实 Key。

## 审计结论

已有 Doubao/Seedance Provider 适配器、LLM/VLM/Semantic Judge 适配器已有 HTTP/OpenAI 客户端和 mock 测试；视频拆解中的 `visual_caption`、`summarize_entity`、`embedding` 的真实节点仍是 placeholder（配置真实 backend 也直接 degraded 回退）。

## 本次实现

- 新增 `app/infrastructure/media/doubao_ai.py`：DoubaoVisionCaptionAI、DoubaoSummaryAI、DoubaoEmbeddingAI，复用 `DOUBAO_API_KEY`/`DOUBAO_BASE_URL`，显式选择时调用 OpenAI-compatible `/chat/completions` 与 `/embeddings`。
- 支持三组手动模型设置：`DOUBAO_VISION_MODEL`、`DOUBAO_SUMMARY_MODEL`、`DOUBAO_EMBEDDING_MODEL`（默认留空=未配置）。
- media_factory 将 caption=doubao_vision、summary=llm、embedding=doubao 接到新适配器；默认 mock 不变。
- 失败（缺 key/模型/图片/HTTP 错误/非 JSON/空向量）经既有 `_FallbackAdapter` 回退 mock 并标 degraded/degradation_reason，不伪造成功；key 不进入结果/metadata/日志。
- 测试用 httpx.MockTransport：验证请求路径/鉴权头/model/messages/base64 图片/摘要 JSON/embedding 向量与 vector_store upsert；验证缺失凭据/500 回退原因。

## 不在本次范围

- 没有真实 API Key，未调用真实外部服务，不宣称真实效果验收。
- OCR/ASR/多模态理解等其他占位节点暂未全部接入；后续可按同一模式扩展。
- aid-studio 仍是规划占位，不改、不接线。

