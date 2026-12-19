# 腾讯 TokenHub 默认选型

选型日期：2026-12-19。价格来自腾讯云 TokenHub 官方文档「模型价格」（最近更新 2026-12-18）与「模型列表」。

- 模型列表：https://cloud.tencent.com/document/product/1823/130051
- 模型价格：https://cloud.tencent.com/document/product/1823/130055
- API 说明：https://cloud.tencent.com/document/product/1823/130078

统一走广州地域 TokenHub：`https://tokenhub.tencentmaas.com/v1`，鉴权使用 `TENCENT_API_KEY`。

## 选型表

| 能力 | TokenHub 模型（route_key） | 官方价格（人民币） | 替代的原活跃路由 |
| --- | --- | --- | --- |
| 通用文本 / 图片理解 | `tencent:hy4-flash` | 输入 0.5 / 输出 2 元/百万 tokens；缓存命中 0.02；1M 上下文，最大输入 960k，最大输出 64k | deepseek-flash、doubao-seed-1-6 及普通文本生成 |
| 多模态理解（含视频） | `tencent:minimax-m3` | ≤512k：输入 2.1 / 输出 8.4 元/百万 tokens；>512k：4.2 / 16.8 | glm-5.3-flash 等多模态路由 |
| 图片生成 | `tencent:seedream-image-v5.0-flash` | 0.12 元/张；支持 1K/1.5K/2K、最多 10 张参考图 | Seedream、MiniMax Image、Hy Image |
| 视频生成 | `tencent:minimax-video-h3-lite` | 480p 0.16 元/秒，768p 0.26 元/秒 | MiniMax H3、Kling、Wan/HappyWan 等视频路由 |
| 文本向量 | `tencent:kinfra-text-embedding-0.6b` | 0.5 元/百万 tokens；1024 维，32k 上下文 | qwen3.7-text-embedding-flash |
| 多模态向量 | `tencent:kinfra-vl-embedding-2b` | 文本 0.5 / 图片 0.7 / 视频 1.5 元/百万 tokens；2048 维，32k 上下文 | qwen3-vl-embedding |
| 语音合成 TTS | `tencent:minimax-speech-2.8-turbo` | 2 元/万字符 | qwen-audio-3.1-tts-flash |
| 语音识别 ASR | `tencent:hy-asr-3.0` | 0.00022 元/秒 | wand-asr-v1 |
| 音乐生成 | `tencent:mureka-music-v9` | 歌词生曲 / 纯音乐 0.33 元/首；提示词生曲 2 元/首 | Mureka、MiniMax Music 等音频模板 |

选择口径：同类能力优先 TokenHub 官方目录中最便宜的通用模型；视频优先按 480p 对比单位秒价，图片按单张价格对比。价格以官方文档快照为准，正式结算以腾讯云账单为准。

## 生效范围

以上模型写入 `configs/models/registry.tencent.json`，均使用 `provider: tencent`、`vendor: tencent`；优先级为 450–500，高于被替代的旧路由，因此默认质量路由、成本路由会先选到 TokenHub。

旧的非 TokenHub 活跃路由设为 `status: disabled` 作为回滚备份，保留两份能力无法等价替代的例外：

- 5 个 Seedance 视频路由：TokenHub 官方模型列表没有 Seedance；其详细 `capability_definitions` 保留并继续 `active`。
- `qwen:qwen3.7-text-rerank`：TokenHub 模型列表没有独立 rerank 模型，继续保留。

音频模板 `mureka` / `elevenlabs` / `seed` / `seed-ark` / `sonilo` 的 disabled 能力定义仍保留作兼容查阅；如需启用音频能力定义，应基于对应 TokenHub 模型的新协议重做，不能直接复用原供应商 protocol binding。

## 注意事项

- 本轮只切换模型选择和基础能力约束，不复制任何旧厂商的 `capability_definitions` 到 TokenHub 路由。RightHand 如需以这些新路由保存可用模型，还需按 TokenHub 协议补齐对应的 `capability_definitions`。
- `hy4-flash`、`minimax-m3` 等模型的价格是后付费目录价；DeepSeek 峰谷价、Hy4 限时折扣等以官方页面说明为准。
