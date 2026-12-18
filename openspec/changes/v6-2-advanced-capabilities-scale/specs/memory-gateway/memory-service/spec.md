# memory-service 规格增量（V6-2）

## ADDED Requirements

### Requirement: 多模态记忆检索必须支持按 modality 过滤且响应暴露安全 metadata

`POST /api/v1/memory/search` MUST 接受可选 `modality`，对 `metadata.modality` 做不区分大小写精确过滤后返回最多 top_k；MemoryRef MUST 包含其 metadata（只读展示）；未传 modality 时行为不变。

#### Scenario: 按模态筛选
- GIVEN 同一项目存在 modality=image 和 modality=text 的记忆
- WHEN 搜索请求带 `modality=image`
- THEN 只返回 image 记录；`modality=audio` 返回 0 条；无 modality 时结果不变

