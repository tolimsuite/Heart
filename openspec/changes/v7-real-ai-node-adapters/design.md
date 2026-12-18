# 设计：V7-1 真实 AI 节点适配器

- `_DoubaoAIAdapter` 继承 `_FallbackAdapter`；可注入 httpx client（仅测试）；正常构造自动建 Client、用完关闭。超时用 `provider_timeout_ms`。
- 凭据来自 Settings 的 `doubao_api_key`；base URL fallback 到 public default；model 必须由 `DOUBAO_*_MODEL` 显式提供，缺失即 `_DependencyUnavailable` 被现有 fallback 捕获。
- Vision caption：只接受 http(s) 图片 URL 或本地路径/local://对象；本地图片 base64 data URL，≤20MB；要求 JSON caption 或纯文本 caption；默认 confidence 0.8（模型给值时 0..1 约束）。
- LLM summary：把 description/caption/asr/ocr 作为 JSON 输入，要求严格 JSON summary/entities/keywords/quality_score/title；字段缺失可容错，summary 为空或非 JSON 则 fallback。
- Embedding：POST /embeddings，校验 data[0].embedding；用真实向量 upsert vector_store（embedding_id/text_hash/metadata 与 Mock 同形）并返回 dimensions/vector_preview。向量维度应与既有 VectorStore 配置一致（后续部署文档说明）。
- 依赖边界：新模块 infra 不 import application，只通过 `self.output_schema` 构造输出并读取 fallback.vector_store；domain.ids new_id/sha256_text 可复用。
- 密钥边界：Key 只在 Authorization header 使用，不出现在异常消息、输出/audit；未新增任意 key 写入 API/DB 的入口，后续通过 env/Secret Manager 手工设置。

