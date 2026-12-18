# Tasks: V7-1 真实 AI 节点适配器

> 状态：已完成（2026-12-18）。没有真实 Key，未做真实外部调用验收。

- [x] 审计现有 Provider/Judge/Embedding 与媒体节点：Provider/Judge 已有真实适配器与 mock 测试；补齐 caption/summary/embedding placeholder
- [x] 新增 Doubao caption/summary/embedding 适配器（OpenAI-compatible HTTP）
- [x] Settings + .env.example 三组手动模型配置，key 使用现有 DOUBAO_API_KEY
- [x] media_factory 选择逻辑；默认 mock 不变
- [x] httpx MockTransport 契约测试：请求/响应/降级/密钥不回显/factory
- [x] README、架构、v1-contracts、engineering-standards、验收记录、OpenSpec 主规格
- [x] 默认全量 pytest / PG 全量 / demo 回归

