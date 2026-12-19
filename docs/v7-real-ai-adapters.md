# V7-1 真实 AI 节点适配器验收记录（Mock 契约）

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 日期：2026-12-18。第六项：先做真实适配器；当前没有真实 API Key，验证采用 httpx.MockTransport 契约测试，不宣称已调用真实服务。
> 变更件：v7-real-ai-node-adapters。

## 1. 审计与新增

已有能力：Doubao/Seedance Provider（`DoubaoProviderAdapter`/`SeedanceProviderAdapter`，请求路径/重试/回退/回调）、LLM/VLM Judge、Semantic Judge 均已有真实 HTTP 适配器与 mock 测试。缺口是视频拆解节点里的 `visual_caption`、`summarize_entity`、`embedding`：选择真实 backend 仍返回 placeholder。

本轮新增 `app/infrastructure/media/doubao_ai.py`：

- `DoubaoVisionCaptionAI`：`/chat/completions` + image_url（本地文件/`local://` 对象转 base64 data URL），输出 caption/confidence。
- `DoubaoSummaryAI`：结构化摘要 JSON（summary/entities/keywords/quality_score/title），严格解析并校验非空，异常则回退。
- `DoubaoEmbeddingAI`：`/embeddings`；校验向量与 `MEMORY_GATEWAY_VECTOR_DIMENSIONS` 一致，再 upsert vector_store 并返回 dimensions/vector_preview/text_hash。
- media_factory：caption=`doubao_vision`、summary=`llm`、embedding=`doubao` 走新适配器；默认 mock 不变。

## 2. 后续手动配置真实 Key 的方式

仅在运行环境/Secret Manager 中设置（不要写入仓库、数据库、日志、请求 JSON）：

```powershell
$env:DOUBAO_API_KEY='<real key>'
$env:DOUBAO_BASE_URL='https://ark.cn-beijing.volces.com/api/v3'  # 可为兼容端点
$env:DOUBAO_VISION_MODEL='<vision model / endpoint id>'
$env:DOUBAO_SUMMARY_MODEL='<text model / endpoint id>'
$env:DOUBAO_EMBEDDING_MODEL='<embedding model / endpoint id>'
$env:MEMORY_GATEWAY_CAPTION_BACKEND='doubao_vision'
$env:MEMORY_GATEWAY_SUMMARY_BACKEND='llm'
$env:MEMORY_GATEWAY_EMBEDDING_BACKEND='doubao'
$env:MEMORY_GATEWAY_VECTOR_DIMENSIONS='<provider embedding dimension>'
$env:MEMORY_GATEWAY_TASK_ENGINE='queue'  # 或 durable；真实媒体节点要求非 synchronous
```

三组模型名必须手动提供；缺任何一项或 HTTP/解析失败时，`_FallbackAdapter` 会回退 Mock 并标记 `degraded=true/degradation_reason`。

## 3. 验证结果

| 项 | 结果 |
|---|---|
| `tests/unit/test_v7_doubao_ai_adapters.py` | **5 passed** |
| 默认全量 pytest | **298 passed, 3 skipped** |
| PG 全量 pytest | **301 passed** |
| `scripts/demo_flows.py` | exit 0 |

Mock 契约测试覆盖：

- caption 请求 `/api/v3/chat/completions`、Bearer 鉴权、model、image data URL；返回真实 caption/confidence 且 backend=doubao_vision。
- summary 请求 messages/model、JSON 响应解析 entities/keywords/quality_score/title；缺模型回退 mock 且 reason=missing_model:doubao_summary。
- embedding 请求 `/api/v3/embeddings` 的 model/input、返回向量、dimensions/vector_preview、vector_store.upsert；维度保护。
- 缺 Key 原因 `missing_credentials:doubao_vision`，上游 500 原因 `doubao_http_status:500`；回退后 backend=mock、degraded=true。
- `media_factory` 按 backend 开关选择三个新适配器。

## 4. 边界

- 未用真实 Key 做联网验收；`DOUBAO_*_MODEL` 的真实 model/endpoint id 由用户后续填入。现有 Provider/Judge 的真实 API 测试同样只到 MockTransport 契约层。
- OCR、ASR、Qwen-VL、CLIP 等其他媒体节点仍是可选占位；可按同一 `_FallbackAdapter` 模式继续扩展。
- 默认 local/mock、既有接口字段与 V5/V6 行为不变；Key 不落库、无 key 管理 API，后续通过环境变量/Secret Manager 手动注入。
- aid-studio 仍为规划占位、未接线，本次未修改。
