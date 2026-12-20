# 腾讯 TokenHub 175 模型目录（171 公开 + 4 白名单）

数据来源：thcli 1.0.4（腾讯 TokenHub CLI），2026-12-20 执行

```text
thcli models list --limit 100 --offset 0 --json
thcli models list --limit 100 --offset 100 --json
thcli +gen apis --json
thcli +gen apis <api> --json
```

两页共 171 个公开模型（TotalCount=171，ModelId 无重复），分属 22 个模型厂商（CLI 的 Brand 字段）。按厂商拆分到 22 个文件 `configs/models/registry.tokenhub.<vendor>.json`；另加账号白名单的 4 个模型（`configs/models/registry.tokenhub.custom-model.json`），当前模型目录共 175 个 TokenHub 模型。原 `registry.tencent.json` 及所有其他非 TokenHub 模型注册表已移除。

| 厂商（Brand） | file slug | 模型数 |
| --- | --- | ---: |
| 混元 | hunyuan | 42 |
| MiniMax | minimax | 22 |
| 可灵 | kling | 17 |
| WAND | wand | 16 |
| Tripo | tripo | 12 |
| DeepSeek | deepseek | 11 |
| Vidu | vidu | 8 |
| 月之暗面 | moonshot | 7 |
| 智谱 AI | zhipu | 5 |
| PixVerse | pixverse | 5 |
| kinfra | kinfra | 4 |
| 天籁 | tenlai | 3 |
| Miora | miora | 3 |
| Seedream | seedream | 3 |
| 阶跃星辰 | stepfun | 2 |
| Mureka | mureka | 2 |
| HiDream | hidream | 2 |
| Hi3D | hi3d | 2 |
| Xiaomi MIMO | xiaomi-mimo | 2 |
| Index | index | 1 |
| Rodin | rodin | 1 |
| 优图 | youtu | 1 |

状态映射：TokenHub `online` / `pre-offline` → `active`（公开模型 156 个），TokenHub `discontinued` → `disabled`（15 个，仍保留完整定义和参数便于查询）。4 个白名单模型均为 active；当前共 160 active / 15 disabled。

## 白名单模型

`thcli models list` 的 171 条公开模型不含以下 4 个账号白名单模型；`thcli endpoint list/get` 可查到它们的 `custom-model-*` 默认推理服务。它们存放在独立文件 `configs/models/registry.tokenhub.custom-model.json`（顶层 `whitelist: true` 与 `whitelist_model_ids`），未混入 22 个公开厂商文件。

| ModelId | whitelist group | 创建时间 | Token pricing (input / output) |
| --- | --- | --- | --- |
| custom-model-wan-v3.0-prime | wan | 2026-12-14 19:44:43 +08:00 | 0.5 / 1.0 CNY per million tokens |
| custom-model-wan-v3.0 | wan | 2026-12-14 19:44:53 +08:00 | 0.5 / 1.0 CNY per million tokens |
| custom-model-happywan-prime | happywan | 2026-12-15 17:07:56 +08:00 | 0.5 / 1.0 CNY per million tokens |
| custom-model-happywan | happywan | 2026-12-15 17:08:07 +08:00 | 0.5 / 1.0 CNY per million tokens |

白名单条目：provider=`tencent`、vendor=`qwen`、modality=`video`、task=`video_generation`、availability=`on_demand`、status=`active`、harness_product=`tokenhub.video`、priority=0；`upstream.base_url=https://tokenhub.tencentmaas.com/v1`、`api_key_env=TENCENT_API_KEY`。`thcli endpoint get` 显示 `ApiEndpoint=https://tokenhub.tencentmaas.com/v1/chat/completions`、ServiceType=`VISION`、ChargeType=`TOKEN`、ModelStatus=`online`、PaymentEnabled=true；Wan 两个服务另有 RPM/QPM=100000，HappyWan 未返回 RPM/QPM。完整 endpoint 详情保存在条目的 `tokenhub_whitelist` 字段，`tokenhub_whitelist_group` 标记 `wan` / `happywan`。
能力定义沿用此前 Wan/HappyWan 视频参数（prompt、duration、resolution、ratio、first_frame、last_frame、generate_audio、watermark），binding 指向 TokenHub 的 `/chat/completions`（protocol=`openai-compatible-text`、apiVersion=`v1`）。

每个条目从 CLI 写入：ModelId、DisplayName、Brand 对应的 `vendor`、类型/tag 推导的 `modality`/`task`，以及 ModelSpec 的上下文/最大输入/最大输出/TPM/QPM/Concurrency、ModelChargingInfo 的完整分档价格（条件、价格、单位，已英文化）、tokenhub_tags 对应的 features、状态、发布/下线时间、免费额度和 API 文档链接。`price.charging` 保留所有计费档；`rate_limit` 来自 ModelSpec。

能力定义：175 个模型全部有 `capability_definitions` 和 `parameters`（无中文），共 209 条定义。公开的 171 个模型中有 **71 个模型**有 `thcli +gen apis` 的 **42 个真实生成接口**，生成 205 条定义；每条定义使用 CLI 返回的接口 Path（去掉 /v1 前缀存入 `apiSuffix`）、接口文档以及完整参数 Flag/类型/必填/选项/说明。覆盖率=71 的原因是 `+gen` 只覆盖图片/视频/3D/语音生成接口；其余 **100 个**公开模型按 ModelType/Tags 生成通用参数模板。白名单的 4 个模型各 1 条定义。

TokenHub 的 `base_url` 默认使用官方地址 `https://tokenhub.tencentmaas.com/v1`，可以自行替换成其它 TokenHub 地址。

文档：模型列表 https://cloud.tencent.com/document/product/1823/130051 ；价格 https://cloud.tencent.com/document/product/1823/130055 ；API 说明 https://cloud.tencent.com/document/product/1823/130078 。
