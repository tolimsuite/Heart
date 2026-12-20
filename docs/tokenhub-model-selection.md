# 腾讯 TokenHub 171 模型全量目录

数据来源：thcli 1.0.4（腾讯 TokenHub CLI），2026-12-20 执行

```text
thcli models list --limit 100 --offset 0 --json
thcli models list --limit 100 --offset 100 --json
thcli +gen apis --json
thcli +gen apis <api> --json
```

两页共 171 个模型（TotalCount=171，ModelId 无重复），分属 22 个模型厂商（CLI 的 Brand 字段）。按厂商拆分到 22 个文件 `configs/models/registry.tokenhub.<vendor>.json`；原 `registry.tencent.json` 及所有其他非 TokenHub 模型注册表已移除，当前模型目录只有 TokenHub 的 171 个模型。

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

状态映射：TokenHub `online` / `pre-offline` → `active`（156 个），TokenHub `discontinued` → `disabled`（15 个，仍保留完整定义和参数便于查询）。原非 TokenHub 模型已全部移除。

每个条目从 CLI 写入：ModelId、DisplayName、Brand 对应的 `vendor`、类型/tag 推导的 `modality`/`task`，以及 ModelSpec 的上下文/最大输入/最大输出/TPM/QPM/Concurrency、ModelChargingInfo 的完整分档价格（条件、价格、单位，已英文化）、tokenhub_tags 对应的 features、状态、发布/下线时间、免费额度和 API 文档链接。`price.charging` 保留所有计费档；`rate_limit` 来自 ModelSpec。

能力定义：171 个模型全部有 `capability_definitions` 和 `parameters`（无中文）。其中 **71 个模型**有 `thcli +gen apis` 的 **42 个真实生成接口**，共生成 205 条定义；每条定义使用 CLI 返回的接口 Path（去掉 /v1 前缀存入 `apiSuffix`）、接口文档以及完整参数 Flag/类型/必填/选项/说明。覆盖率=71 的具体原因是 `+gen` 只覆盖图片/视频/3D/语音生成接口；其余 **100 个**（文本、向量、多模态与未列入 +gen 的生成模型）按 ModelType/Tags 生成通用参数模板。

TokenHub 的 `base_url` 默认使用官方地址 `https://tokenhub.tencentmaas.com/v1`，可以自行替换成其它 TokenHub 地址。

文档：模型列表 https://cloud.tencent.com/document/product/1823/130051 ；价格 https://cloud.tencent.com/document/product/1823/130055 ；API 说明 https://cloud.tencent.com/document/product/1823/130078 。
