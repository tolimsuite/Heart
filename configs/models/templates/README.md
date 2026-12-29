# 白名单模型 registry 模板

本目录提供 TokenHub 白名单自定义模型的可复制 `registry` 模板与新增步骤。

- 模板：`registry.tokenhub.custom-model.template.json`
- 校验脚本：`scripts/validate_model_registry.py`（仓库根目录运行）
- 证据链约定：`docs/models/custom-model-evidence-20261228.md`

模板中的 `{{...}}` 是占位符，示例参数值只表示结构，不是任何真实模型的已证实口径。模板不能直接加载，也不是生效配置。

## 模板为什么不会被加载

加载器 `app.infrastructure.providers.model_registry.resolve_model_registry_paths` 仅对 `configs/models` 目录做一次非递归 glob：`registry*.json`。模板位于 `configs/models/templates/` 子目录，因此不会被扫描。不要把模板本身复制或重命名为 `configs/models` 根目录下的 `registry*.json` 后不修改占位符。

## 新增白名单模型步骤

1. 复制模板：把 `configs/models/templates/registry.tokenhub.custom-model.template.json` 复制到 `configs/models/registry.tokenhub.<name>.json`（仍在 `configs/models` 根目录，文件名必须以 `registry` 开头并以 `.json` 结尾）。
2. 修改编码与路由：替换 `{{VENDOR}}`、`{{MODEL_NAME}}`、`{{DISPLAY_NAME}}`、`{{REGION}}`、`{{WHITELIST_GROUP}}`。`model_name` 必须全局唯一且符合命名格式，`route_key` 必须等于 `tencent:<model_name>`，`whitelist_model_ids` 必须与 `whitelist: true` 的模型 `model_name` 双向一致。
3. 填入 TokenHub 回执：替换 `{{TOKENHUB_ENDPOINT_ID}}`、`{{TOKENHUB_ENDPOINT_NAME}}`、`{{TOKENHUB_MODEL_ID}}`、`{{ENDPOINT_STATUS}}`、`{{MODEL_STATUS}}`、`{{SERVICE_TYPE}}`、`{{CHARGE_TYPE}}`、`{{CREATED_TIME}}`、`{{UPDATED_TIME}}`、`{{TOKENHUB_API_ENDPOINT}}`、`{{INPUT_PRICE}}`、`{{OUTPUT_PRICE}}`、`{{RPM}}`、`{{QPM}}`、`{{TPM}}`、`{{AUTO_ADJUST_QUOTA}}`。价格与限额填数字时去掉引号，且必须与回执 `TokenPricing`、`RPM`、`QPM` 一致；回执没有 RPM/QPM 时（例如 HappyWan）删除回执和 `rate_limit` 中对应字段，不要编造，校验脚本会给出 WARN。`tokenhub_whitelist.ApiEndpoint` 与 binding 的 `capability.apiEndpoint` 必须一致（当前白名单模型使用 `https://tokenhub.tencentmaas.com/v1/chat/completions`）。
4. 核对协议与参数：模板中的 `protocol: openai-compatible-text` 是当前白名单模型沿用的阻塞项，`kind: vision-video` 配合它会被校验脚本输出 WARN，等待 N14-CM-02 的官方 vision-video 文档；不要把 WARN 当成已证实。`parameters` 中 8 个示例参数（prompt、duration、resolution、ratio、first_frame、last_frame、generate_audio、watermark）只是字段结构示例，不代表新模型的真实口径；只填写有官方文档或内部书面确认的参数范围、默认值、选项，未证实时保持 `evidenceStatus: DECLARED` 且 `sourceUrls: []`。
5. 证据字段：`sourceUrls` 只填可公开访问且明确对应本模型/这些参数的真实 http(s) 文档 URL，不得套用其他模型文档；没有就保持 `[]`（校验会 WARN，提示补 CM-03 证据）。可选字段 `evidenceRecordIds` 用于按 CM-03 约定引用内部确认记录，格式为 `docs/models/<证据文档>.md#<标题标识>`，文档中必须有对应的 Markdown 标题；没有真实书面确认时保持 `[]`。当前四个 custom-model 均为 `DECLARED`，没有已签发的确认记录。
6. 跑离线校验：在 Heart 仓库根目录执行

       .venv\Scripts\python.exe scripts\validate_model_registry.py
       .venv\Scripts\python.exe scripts\validate_model_registry.py --json

   退出码 0 表示没有 FAIL（WARN 仍须逐条审阅），1 表示存在 FAIL。校验纯离线：不连网、不连数据库、不读密钥、不改文件。
7. 重新加载 Heart 后核对：由服务负责人按运维流程重新加载 Heart（本步骤不由校验脚本执行）；然后只读检查 `GET /api/v1/models/registry` 返回 `degraded: false`、新模型及能力/参数可见，并核对 RightHand `/user/model/list` 中该模型参数面板与 registry 一致。若任一文件解析或语义校验失败，加载器会静默回退 builtin 并置 `degraded: true`，因此上线前必须先确保校验 0 FAIL。

## 校验覆盖摘要

校验脚本按加载器相同规则扫描 `configs/models/registry*.json` 全量文件，先复用 `app.domain.models.model_registry` 的 Pydantic 模型做结构校验，再检查模型编码/route key 全局唯一、白名单双向一致与回执字段、默认能力/绑定唯一性与协议集合、harness_product、参数类型/required/choices/默认值/数值范围、binding 参数引用、计费与 RPM/QPM 一致性、evidenceStatus 与 sourceUrls/确认记录标识。输出逐条 finding 并汇总 errors/warnings；FAIL 与 WARN 严格区分。
