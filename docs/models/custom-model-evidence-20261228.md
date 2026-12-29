# N14-CM-03 自定义白名单模型参数证据链（2026-12-28）

- 仓库与基线：Heart，分支 feat/model-registry-management，HEAD 3133dec。
- 范围：configs/models/registry.tokenhub.custom-model.json 中 whitelist=true 的 4 个模型、每个模型 1 个 capability_definition（video_generation）的 8 个参数。
- 目标：逐模型、逐参数建立可追溯证据；拿不到允许的证据就保持 DECLARED，不编造来源、不套用其他模型文档、不改参数或 binding。
- 结论摘要：TokenHub 内嵌回执可支持 4 个模型/端点的存在性、状态、计费与端点记录；没有任何参数范围/默认值/选项/控件得到允许证据。32 个参数定义全部标注“未证实”，四个 capability_definition 的 evidenceStatus 保持 DECLARED，模型级与 capability 级 sourceUrls 均保持 []。
- 本次不修改 registry、binding、protocol、apiSuffix、RightHand 源码或数据库；CM-01 为 PENDING_CONFIRMATION，CM-02 维持 BLOCKED_EXTERNAL。
- 文档记录时间：2026-12-28 14:11:16 +08:00（Asia/Shanghai，下同）。

## 1. 证据来源与判定标准

1. TokenHub 控制台回执：仅指 configs/models/registry.tokenhub.custom-model.json 内嵌的 tokenhub_whitelist 字段（仓库中保存的控制台回执副本，本次未联网或连接控制台重查）。
2. 腾讯云 TokenHub 官方文档：必须是可公开访问、且明确对应这些 custom-model 编码或这些模型参数的 URL；其他模型的文档不得套用。本次 2026-12-28 尝试联网检索官方文档时工具未返回可用结果，未取得可引用的模型专属官方文档 URL；因此不填任何 URL。
3. 内部负责人书面确认：必须由明确负责人给出，含答复原文、时间、依据类型与覆盖的模型/参数范围；目前没有已签发记录（见第 6 节确认记录标识约定）。
4. 判定：只有“参数口径”和“协议/binding”均有可核验证据时，capability 的 evidenceStatus 才可从 DECLARED 升级为 VERIFIED。当前协议为 openai-compatible-text、binding capability.kind 为 vision-video，官方 vision-video 文档缺失（N14-CM-02 BLOCKED_EXTERNAL），且参数没有任何允许证据，故不升级。
5. 已知 evidenceStatus 取值保持现有集合：DECLARED、VERIFIED、LEGACY_MIGRATED（前两者见现有配置，LEGACY_MIGRATED 见 scripts/migrate_right_hand_model_catalog.py）；不新增枚举值。app/domain/models/model_registry.py 中 evidence_status 为普通 str，validator 只校验该集合；消费方/测试兼容性不因本次文档变化。

## 2. TokenHub 白名单回执摘要

回执公共字段（四个模型均相同）：Status=ACTIVE；ModelStatus=online；ServiceType=VISION；ChargeType=TOKEN；PaymentEnabled=true；EndpointType=DEFAULT；RequestSource=GW；SmartRoutingEnabled=false；NightDiscountEnabled=false；TokenPricing.InputPrice="0.5"、OutputPrice="1.0"；ApiEndpoint=`https://tokenhub.tencentmaas.com/v1/chat/completions`；FreeTrialAvailable=false；FreeTrialClaimed=false；AvailableActions=["DisablePostPaid"]。

| 模型 | tokenhub_whitelist_group | EndpointId / ModelId | CreatedTime | UpdatedTime | RPM / QPM |
| --- | --- | --- | --- | --- | --- |
| custom-model-happywan | happywan | custom-model-happywan / custom-model-happywan | 2026-12-15T17:08:07.165+08:00 | 2026-12-15T17:08:12.11+08:00 | 缺 RPM/QPM |
| custom-model-happywan-prime | happywan | custom-model-happywan-prime / custom-model-happywan-prime | 2026-12-15T17:07:56.596+08:00 | 2026-12-15T17:08:00.126+08:00 | 缺 RPM/QPM |
| custom-model-wan-v3.0 | wan | custom-model-wan-v3.0 / custom-model-wan-v3.0 | 2026-12-14T19:44:53.223+08:00 | 2026-12-14T19:44:58.045+08:00 | RPM=100000；QPM=100000 |
| custom-model-wan-v3.0-prime | wan | custom-model-wan-v3.0-prime / custom-model-wan-v3.0-prime | 2026-12-14T19:44:43.454+08:00 | 2026-12-14T19:44:47.029+08:00 | RPM=100000；QPM=100000 |

- 存在性：四个模型均有 tokenhub_whitelist，EndpointId 与 ModelId 均为各自的模型编码，状态 ACTIVE/online；白名单组 happywan 覆盖两个 HappyWan 模型，wan 覆盖两个 Wan 模型。
- 计费：四个回执的 ChargeType 均为 TOKEN，TokenPricing InputPrice=0.5、OutputPrice=1.0，价格单位由 price 块声明为 CNY / million tokens；registry 的 price.input=0.5、price.output=1.0 与回执一致，price.charging 的 Input/Output 价格也与回执一致。
- 端点：四个回执的 ApiEndpoint 均为 `https://tokenhub.tencentmaas.com/v1/chat/completions`，与各自 binding 的 capability.apiEndpoint 一致。该事实只证明回执记录的端点字段一致，不证明 openai-compatible-text 是 vision-video 的正确协议（CM-02）。
- 限额：Wan 3.0 与 Wan 3.0 Prime 的回执包含 RPM=100000、QPM=100000（另有 TPM=0、AutoAdjustQuota=1），且 rate_limit.requests_per_minute=100000、queries_per_minute=100000 与之一致；HappyWan 与 HappyWan Prime 的回执没有 RPM/QPM（也没有 TPM/AutoAdjustQuota），对应 rate_limit 仅有 source="tokenhub_endpoint_get"，因此限额未证实，校验器为两个 HappyWan 模型分别输出 RPM、QPM 缺失 WARN（F-05），不是 error。
- 回执不能证明什么：回执没有 duration、resolution、ratio、required、widget、choices、defaultValue、minimum、maximum、generate_audio、watermark 等参数字段或参数 schema；不能从 ServiceType=VISION、端点路径或定价推导任何参数口径。
- 来源位置：configs/models/registry.tokenhub.custom-model.json 的 models[0..3].tokenhub_whitelist（约 L191-L217、L398-L424、L614-L644、L834-L864；模型级 sourceUrls 均为 []）。

## 3. 4 模型 × 8 参数证据状态表

表中“当前定义”来自 registry 的声明，不是已证实结论。“来源”指该声明的存放位置；没有允许的外部或内部确认来源可填，因此不写任何 URL。

### 3.1 custom-model-happywan（HappyWan）

capability_definition：code=video_generation，label=Video generation，generateMode=text_to_video，enabled=true，defaultCapability=true，evidenceStatus=DECLARED，sourceUrls=[]；模型级 sourceUrls=[]。

| 参数名 | 当前定义 | 依据 | 来源 | 结论 |
| --- | --- | --- | --- | --- |
| prompt | label=Prompt；type=string；required=true；widget=textarea | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[0]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| duration | label=Duration (seconds)；type=integer；required=false；widget=缺省；defaultValue=5；minimum=1；maximum=45；unit=second | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；1~45 秒是否有依据由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[1]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| resolution | label=Resolution；type=string；required=false；widget=缺省；choices=[480p, 720p, 1080p]；defaultValue=480p | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[2]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| ratio | label=Aspect ratio；type=string；required=false；widget=缺省；choices=[16:9, 9:16, 1:1, 4:3]；defaultValue=16:9 | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[3]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| first_frame | label=First frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[4]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| last_frame | label=Last frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[5]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| generate_audio | label=Generate audio；type=boolean；required=false；widget=缺省；defaultValue=true | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[6]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| watermark | label=Watermark；type=boolean；required=false；widget=缺省；defaultValue=false | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[0].capability_definitions[0].parameters[7]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |

### 3.2 custom-model-happywan-prime（HappyWan Prime）

capability_definition：code=video_generation，label=Video generation，generateMode=text_to_video，enabled=true，defaultCapability=true，evidenceStatus=DECLARED，sourceUrls=[]；模型级 sourceUrls=[]。

| 参数名 | 当前定义 | 依据 | 来源 | 结论 |
| --- | --- | --- | --- | --- |
| prompt | label=Prompt；type=string；required=true；widget=textarea | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[0]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| duration | label=Duration (seconds)；type=integer；required=false；widget=缺省；defaultValue=5；minimum=1；maximum=45；unit=second | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；1~45 秒是否有依据由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[1]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| resolution | label=Resolution；type=string；required=false；widget=缺省；choices=[480p, 720p, 1080p]；defaultValue=480p | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[2]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| ratio | label=Aspect ratio；type=string；required=false；widget=缺省；choices=[16:9, 9:16, 1:1, 4:3]；defaultValue=16:9 | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[3]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| first_frame | label=First frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[4]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| last_frame | label=Last frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[5]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| generate_audio | label=Generate audio；type=boolean；required=false；widget=缺省；defaultValue=true | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[6]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| watermark | label=Watermark；type=boolean；required=false；widget=缺省；defaultValue=false | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[1].capability_definitions[0].parameters[7]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |

### 3.3 custom-model-wan-v3.0（Wan 3.0）

capability_definition：code=video_generation，label=Video generation，generateMode=text_to_video，enabled=true，defaultCapability=true，evidenceStatus=DECLARED，sourceUrls=[]；模型级 sourceUrls=[]。

| 参数名 | 当前定义 | 依据 | 来源 | 结论 |
| --- | --- | --- | --- | --- |
| prompt | label=Prompt；type=string；required=true；widget=textarea | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[0]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| duration | label=Duration (seconds)；type=integer；required=false；widget=缺省；defaultValue=5；minimum=2；maximum=30；unit=second | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；H1 另有 15 秒说法，直接冲突（CM-01 待确认） | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[1]（registry 声明，不是证据） | 未证实；与 H1 15 秒冲突，CM-01 待答复，保持 DECLARED |
| resolution | label=Resolution；type=string；required=false；widget=缺省；choices=[480p, 720p, 1080p]；defaultValue=480p | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[2]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| ratio | label=Aspect ratio；type=string；required=false；widget=缺省；choices=[16:9, 4:3, 1:1, 3:4, 9:16, adaptive]；defaultValue=16:9 | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[3]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| first_frame | label=First frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[4]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| last_frame | label=Last frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[5]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| generate_audio | label=Generate audio；type=boolean；required=false；widget=缺省；defaultValue=true | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[6]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| watermark | label=Watermark；type=boolean；required=false；widget=缺省；defaultValue=false | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[2].capability_definitions[0].parameters[7]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |

### 3.4 custom-model-wan-v3.0-prime（Wan 3.0 Prime）

capability_definition：code=video_generation，label=Video generation，generateMode=text_to_video，enabled=true，defaultCapability=true，evidenceStatus=DECLARED，sourceUrls=[]；模型级 sourceUrls=[]。

| 参数名 | 当前定义 | 依据 | 来源 | 结论 |
| --- | --- | --- | --- | --- |
| prompt | label=Prompt；type=string；required=true；widget=textarea | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[0]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| duration | label=Duration (seconds)；type=integer；required=false；widget=缺省；defaultValue=5；minimum=2；maximum=30；unit=second | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；H1 另有 15 秒说法，直接冲突（CM-01 待确认） | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[1]（registry 声明，不是证据） | 未证实；与 H1 15 秒冲突，CM-01 待答复，保持 DECLARED |
| resolution | label=Resolution；type=string；required=false；widget=缺省；choices=[480p, 720p, 1080p]；defaultValue=480p | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[2]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| ratio | label=Aspect ratio；type=string；required=false；widget=缺省；choices=[16:9, 4:3, 1:1, 3:4, 9:16, adaptive]；defaultValue=16:9 | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[3]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| first_frame | label=First frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[4]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| last_frame | label=Last frame image URL；type=string；required=false；widget=image | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认 | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[5]（registry 声明，不是证据） | 未证实；保持 DECLARED |
| generate_audio | label=Generate audio；type=boolean；required=false；widget=缺省；defaultValue=true | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[6]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |
| watermark | label=Watermark；type=boolean；required=false；widget=缺省；defaultValue=false | TokenHub 回执不含参数定义；无本模型专属官方文档 URL；无内部负责人书面确认；参数口径提供方由 CM-01 第 3 问待确认 | registry.tokenhub.custom-model.json → models[3].capability_definitions[0].parameters[7]（registry 声明，不是证据） | 未证实；CM-01 待答复，保持 DECLARED |

说明：模型级 capabilities 汇总字段（如 max_duration_ms、min_duration_ms、resolutions、aspect_ratios、supports_audio、supports_first_last_frame 等）同样只是 registry 声明，没有独立证据；本次未修改它们。

## 4. CM-01 答复原文与时间

- 状态：PENDING_CONFIRMATION。
- 发出时间：2026-12-28 13:54:12 +08:00（实际发出；交付目录 evidence/cm01-confirmation-message.md 有原文与更正记录，早先 13:42:55 只是准备阶段采样）。
- 收到明确答复时间：截至本文件记录时间 2026-12-28 14:11:16 +08:00 未收到。
- 用户/产品答复原文：暂无（未收到明确答复）。

已发出的确认消息原文：

> 【N14-CM-01 业务确认｜Wan 3.0 时长与 H1 对应关系】
> 现状：Heart registry 中 custom-model-wan-v3.0 与 custom-model-wan-v3.0-prime 的 duration 为 2~30 秒（默认 5），RightHand 侧模型简介也写“支持最高 30 秒”；但此前纪要（H1）提到的是 15 秒，两者不一致。
> 请确认：
> 1. Wan 3.0 / Wan 3.0 Prime 的官方时长范围到底是 15 秒还是 30 秒？最小值（当前 2）和默认值（当前 5）是否也要调整？
> 2. 纪要里的 H1 对应哪个模型编码：custom-model-wan-v3.0、custom-model-wan-v3.0-prime，还是其他模型？
> 3. 顺带确认 HappyWan / HappyWan Prime 的 1~45 秒是否有依据；四个 custom 模型的参数口径（分辨率、比例选项、生成音频默认 true、水印默认 false）由谁提供，能否引用为“内部确认记录”？
> 答复请注明依据类型（官方文档链接 / TokenHub 控制台回执 / 内部负责人书面确认）。

收到答复后只记录答复原文与建议改法；实际同步修改 Heart 参数及 RightHand 简介/测试需另开提示词，在 AID-04 验收后执行，除非用户明确要求本会话同步。

## 5. evidenceStatus 决策、升级条件与责任

- 当前决策：四个模型均保持 DECLARED（不是 VERIFIED，也不新造取值）；模型级与 capability 级 sourceUrls 均保持 []。
- 不升级的原因：8 个参数范围/默认/选项/控件没有任何允许证据；协议 openai-compatible-text 与 kind=vision-video 的官方 vision-video 文档缺失，CM-02 BLOCKED_EXTERNAL；TokenHub 回执只证明端点存在、状态、计费与端点字段，不证明参数或协议。
- 升级条件（全部满足才可升级）：
  1. CM-02 解除：取得官方 TokenHub vision-video 协议文档或权威书面确认，能核验 binding 的 protocol、apiSuffix、端点及能力语义；在此之前不改 binding/protocol/apiSuffix。
  2. 每个模型的 8 个参数逐个有依据：范围、默认值、选项、必填性、控件口径由该 custom-model 专属官方文档 URL 或已签发内部书面确认支持；不得用其他模型的官方文档代替。
  3. sourceUrls 只填写可公开访问且确实对应本模型/这些参数的真实 http(s) URL；若只有内部确认，则按第 6 节添加已登记的确认记录标识；没有就继续 []。
  4. Heart 模型治理复核人重新运行校验脚本与相关测试，确认无 FAIL、更新本证据文档（记录答复原文与时间），再修改 registry 的 evidenceStatus/sourceUrls。
- 责任角色：业务/产品负责人（对 CM-01 涉及的问题给出书面答复，说明依据类型与参数口径提供方）；TokenHub 平台/接口负责人（提供官方文档与控制台回执，确认 vision-video 协议）；Heart 模型治理负责人（本组，负责证据复核、文档与 registry 变更及回归验证）。当前未收到任何责任人书面确认。
- 兼容性：不新造枚举值；model_registry.py 的 evidence_status 仍为普通 str；校验脚本认可的已知集合为 DECLARED、VERIFIED、LEGACY_MIGRATED。若未来确需新值，必须先论证并测试所有消费方兼容性，不能仅改校验器。

## 6. 内部确认记录标识约定（供校验器 G-03 使用）

- capability_definition 可选扩展字段 `evidenceRecordIds`：字符串列表，每项格式为 `docs/models/<文件名>.md#<标题标识>`，例如 `docs/models/custom-model-evidence-20261228.md#IC-20261228-01`。
- 校验器规则 G-03：引用的 Markdown 文件必须位于仓库 docs/models 下且存在，文档中必须有包含该标题标识的 Markdown 标题；路径不能越界，占位符或空字符串无效。G-02：VERIFIED 必须至少有一个有效公开 sourceUrl 或至少一个通过 G-03 的 evidenceRecordIds 项。
- 只有取得真实内部负责人书面确认后才可登记：在证据文档（如本文件）新增带标识的标题，记录确认人角色、确认时间、依据类型、适用模型/参数范围及答复原文，再在相应 capability 写入标识。当前未签发任何标识，四个模型均不使用 evidenceRecordIds。
- sourceUrls 仍只接受真实 http(s) URL，不把内部确认标识塞进 sourceUrls。该可选字段由 Pydantic 模型中已有的 extra="allow" 保留，不新增枚举值、不改变现有 API 形状。

## 7. 待确认问题与不一致项

1. Wan 3.0 / Wan 3.0 Prime 官方时长范围是 15 秒还是 30 秒？当前 registry 为 2~30 秒、默认 5、最小值 2；最小值/默认值是否调整？CM-01 Q1 待答复。
2. H1 的 15 秒对应哪个模型编码（custom-model-wan-v3.0、custom-model-wan-v3.0-prime 或其他）？CM-01 Q2 待答复。
3. HappyWan / HappyWan Prime 的 1~45 秒依据是什么？四个 custom 模型的参数口径（分辨率、比例选项、生成音频默认 true、水印默认 false，以及首尾帧/必填/控件等）由谁提供，能否引用为内部负责人书面确认？CM-01 Q3 待答复。
4. 不一致项：任务基线记录的 RightHand right_hand_ai_model.remark（custom-model-wan-v3.0）为“Wan 3.0 视频模型，支持最高 30 秒、多种画幅与音频生成。”，与 registry 当前 30 秒一致，但与 H1 的 15 秒说法冲突；RightHand 用户端审计 .right-hand-local/model-parameter-audit-20261228.md 第 68 行把 Wan 3.0 / Prime 列为默认 5、2~30 秒，第 50 行把 HappyWan / Prime 列为默认 5、1~45 秒，与 registry 当前声明一致。审计文档是用户端显示投影，不是独立证据。未按任何一方的口头说法修改参数/简介；等待 CM-01 书面答复。
5. HappyWan / HappyWan Prime 的 TokenHub 回执缺 RPM/QPM（rate_limit 仅 source），Wan 两模型有 RPM=QPM=100000；需 TokenHub 负责人确认 HappyWan 是否真的没有配额回执或应补拉回执。校验器 F-05 WARN，不按 0 或猜测值填补。
6. N14-CM-02 BLOCKED_EXTERNAL：kind=vision-video 与当前 protocol=openai-compatible-text、apiSuffix=/chat/completions 的官方协议依据缺失；本任务未修改任何 binding/protocol/apiSuffix，校验器 C-06 对四个白名单模型输出 WARN。
7. 官方文档可核验性：四个 custom-model-* 为白名单模型，本次未取得公开、专属且对应参数的官方文档 URL；需 TokenHub 平台/接口负责人确认是否有官方文档。若只能取得内部书面确认，应提供负责人、时间、依据类型与明确覆盖的参数范围。
8. 用户端审计与简介属于派生展示：即使审计当前与 registry 一致，也不能反过来把 registry 声明当作 VERIFIED 的证据；仍需上述第 1~3 项证据。

## 8. 本次未做事项

- 未修改 configs/models/registry.tokenhub.custom-model.json 的任何参数值、范围、默认值、选项、sourceUrls、evidenceStatus 或 binding/protocol/apiSuffix。
- 未修改 RightHand 源码、数据库或模型简介；未重启 8000/8001/3100/8080 等服务；未调用付费模型、未触发生成任务。
- 未在 registry 中新增枚举值或新增生效模型。
