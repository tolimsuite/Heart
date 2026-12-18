# video-decompose 规格增量（V7-1）

## ADDED Requirements

### Requirement: 可选真实 AI 节点必须可手工配置并具备 mock 契约回退

当 `MEMORY_GATEWAY_CAPTION_BACKEND=doubao_vision` 且设置 `DOUBAO_API_KEY`、`DOUBAO_VISION_MODEL` 时（summary 对应 `MEMORY_GATEWAY_SUMMARY_BACKEND=llm` 与 `DOUBAO_SUMMARY_MODEL`，embedding 对应 `MEMORY_GATEWAY_EMBEDDING_BACKEND=doubao` 与 `DOUBAO_EMBEDDING_MODEL`），并且 task engine 为 queue/durable 时，video pipeline 的对应节点 MUST 通过 OpenAI-compatible `/chat/completions` 或 `/embeddings` 使用真实服务；默认 mock 配置 MUST 保持原行为。

#### Scenario: mock 契约请求与结果
- GIVEN 用 httpx.MockTransport 配置 Doubao 适配器对应模型和 key
- WHEN 执行 caption/summary/embedding 节点
- THEN 请求包含 Bearer 鉴权、预期模型与 messages/base64 图片/input；输出为对应 schema（caption/摘要 JSON/向量并 upsert）；backend/requested_backend/degraded 标记正确

### Requirement: 缺配置或上游失败必须显式降级且不泄露密钥

缺少 API Key、模型名、图片材料或上游 HTTP 错误、JSON 解析失败时，适配器 MUST 回退到既有 Mock 输出并标 degraded=true、degradation_reason 包含缺失/错误原因；不得把 Key 放入输出、metrics 或 audit；不得伪造 backend 真实成功。

#### Scenario: 降级与密钥边界
- GIVEN 无 `DOUBAO_API_KEY` 或上游返回 500
- WHEN 调用适配器
- THEN backend=mock、degraded=true、reason 为 missing_credentials 或 doubao_http_status:500；输出与 metadata 不包含 key；默认 local 全量测试与 demo 不变

