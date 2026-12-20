# 腾讯 TokenHub 新增模型

2026-12-19 从腾讯云 TokenHub 官方[模型列表](https://cloud.tencent.com/document/product/1823/130051)与[模型价格](https://cloud.tencent.com/document/product/1823/130055)（官方页面更新日期 2026-12-18）中，按同类最低价选出的模型已追加到 `configs/models/registry.tencent.json`。

除按反馈删除的 `doubao-seed-1-6` 与 `doubao-seed-audio-1-5-261128` 外，原有 DeepSeek、Qwen、MiniMax、Kling、GLM、Volcengine、Tencent 等模型全部保留，原活跃路由继续 active，没有被替换或停用。

| 能力 | 新增 TokenHub 模型（route_key） | 官方参考价 |
| --- | --- | --- |
| 通用文本 / 图片理解 | `tencent:hy4-flash` | 输入 0.5 / 输出 2 元/百万 tokens，缓存命中 0.02 |
| 多模态理解（含视频） | `tencent:minimax-m3` | ≤512k：输入 2.1 / 输出 8.4 元/百万 tokens |
| 图片生成 | `tencent:seedream-image-v5.0-flash` | 0.12 元/张，1K/1.5K/2K，最多 10 张参考图 |
| 视频生成 | `tencent:minimax-video-h3-lite` | 480p 0.16 元/秒，768p 0.26 元/秒 |
| 文本向量 | `tencent:kinfra-text-embedding-0.6b` | 0.5 元/百万 tokens，1024 维，32k 上下文 |
| 多模态向量 | `tencent:kinfra-vl-embedding-2b` | 文本 0.5 / 图片 0.7 / 视频 1.5 元/百万 tokens，2048 维 |
| 语音合成 TTS | `tencent:minimax-speech-2.8-turbo` | 2 元/万字符 |
| 语音识别 ASR | `tencent:hy-asr-3.0` | 0.00022 元/秒 |
| 音乐生成 | `tencent:mureka-music-v9` | 歌词生曲 / 纯音乐 0.33 元/首；提示词生曲 2 元/首 |

这些新增条目的 `provider` / `vendor` 为 `tencent`，标记为 active，优先级 450–500；`upstream` 默认使用官方地址 `https://tokenhub.tencentmaas.com/v1` 与 `TENCENT_API_KEY`，`base_url` 可自行替换为其它 TokenHub 地址。

全部 active 模型（包括这 9 条 TokenHub 路由）现已补齐英文 `capability_definitions` 与参数定义。原从 RightHand `model/audio` 搬来的参数中的中文标签和说明也已统一翻译为英文。