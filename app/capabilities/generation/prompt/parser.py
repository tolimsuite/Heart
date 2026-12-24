from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


REQUIRED_NEGATIVE_CONSTRAINTS: list[str] = [
    "违和感",
    "错位",
    "音画不同步",
    "穿模",
    "闪烁",
    "多余肢体",
    "字幕乱码",
]

DEFAULT_DURATION_MS = 5000
DEFAULT_ASPECT_RATIO = "16:9"


class PromptSchema(BaseModel):
    """Structured, provider-agnostic prompt representation."""

    model_config = ConfigDict(extra="allow")

    subject: str
    scene: str
    action: str
    camera: str
    style: str
    lighting: str
    duration_ms: int
    aspect_ratio: str
    audio: dict[str, Any] = Field(default_factory=dict)
    subtitles: dict[str, Any] = Field(default_factory=dict)
    references: list[Any] = Field(default_factory=list)
    negative_constraints: list[str] = Field(default_factory=list)
    raw_prompt: str = ""
    memory_refs: list[dict[str, Any]] = Field(default_factory=list)
    enhanced: bool = False
    enhancement_notes: list[str] = Field(default_factory=list)


_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！!？?\n]+")

_DURATION_RE = re.compile(
    r"(?<![\d:])(\d+(?:\.\d+)?)\s*"
    r"(milliseconds?|millisecond|msecs?|msec|ms|毫秒|seconds?|secs?|sec|秒钟|秒|s)"
    r"(?!\w)",
    re.IGNORECASE,
)

_ASPECT_RATIO_RE = re.compile(
    r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\s*[:：]\s*(\d{1,2}(?:\.\d+)?)(?![\d.])"
)

_LABELS: dict[str, tuple[str, ...]] = {
    "subject": ("subject", "主体", "主角", "人物", "角色"),
    "scene": ("scene", "场景", "背景", "地点", "环境"),
    "action": ("action", "动作", "行为", "动态"),
    "camera": ("camera", "shot", "镜头", "运镜", "机位"),
    "style": ("style", "visual style", "风格", "画风", "视觉风格"),
    "lighting": ("lighting", "light", "光影", "灯光", "光线", "照明"),
}

_CAMERA_TERMS: tuple[str, ...] = (
    "low-angle tracking shot",
    "over-the-shoulder shot",
    "third-person view",
    "first-person view",
    "medium close-up",
    "close-up shot",
    "close-up",
    "wide shot",
    "full shot",
    "wide-angle shot",
    "aerial shot",
    "drone shot",
    "tracking shot",
    "dolly shot",
    "handheld shot",
    "medium shot",
    "long shot",
    "low-angle",
    "high-angle",
    "slow motion",
    "time-lapse",
    "zoom in",
    "zoom out",
    "POV",
    "低角度跟拍",
    "高角度俯拍",
    "第一人称视角",
    "第三人称视角",
    "无人机航拍",
    "过肩镜头",
    "环绕镜头",
    "跟随镜头",
    "升降镜头",
    "固定镜头",
    "慢动作",
    "延时摄影",
    "手持镜头",
    "斯坦尼康",
    "低角度",
    "高角度",
    "特写",
    "近景",
    "中景",
    "远景",
    "广角",
    "长焦",
    "微距",
    "航拍",
    "俯拍",
    "仰拍",
    "跟拍",
    "推镜",
    "拉镜",
    "摇镜",
    "移镜",
)

_STYLE_TERMS: tuple[str, ...] = (
    "cinematic realism",
    "cinematic style",
    "cinematic",
    "photorealistic",
    "cyberpunk",
    "science fiction",
    "hand-drawn animation",
    "stop motion",
    "claymation",
    "watercolor",
    "oil painting",
    "pixel art",
    "anime",
    "cartoon",
    "documentary",
    "film noir",
    "surrealist",
    "minimalist",
    "赛博朋克",
    "电影感",
    "写实",
    "超写实",
    "科幻",
    "国潮",
    "水墨",
    "油画",
    "水彩",
    "卡通",
    "动漫",
    "像素",
    "定格动画",
    "黏土动画",
    "纪录片",
    "黑色电影",
    "超现实",
    "极简",
    "复古",
    "未来主义",
    "胶片",
    "黑白",
)

_LIGHTING_TERMS: tuple[str, ...] = (
    "golden hour",
    "blue hour",
    "natural light",
    "soft box light",
    "rim light",
    "backlight",
    "side light",
    "top light",
    "neon light",
    "moonlight",
    "sunlight",
    "candlelight",
    "warm light",
    "cool light",
    "natural lighting",
    "cinematic lighting",
    "霓虹灯光",
    "霓虹光",
    "自然光",
    "柔光",
    "硬光",
    "逆光",
    "侧逆光",
    "侧光",
    "顶光",
    "轮廓光",
    "月光",
    "日光",
    "阳光",
    "烛光",
    "暖光",
    "冷光",
    "冷蓝光",
    "暖黄光",
    "黄昏光",
    "蓝色时刻",
    "金色时刻",
    "棚拍光",
    "布光",
)

_ACTION_TERMS: tuple[str, ...] = (
    "slowly turns around",
    "runs forward",
    "walks toward the camera",
    "walks slowly",
    "looks up",
    "looks back",
    "reaches out",
    "waves hand",
    "turns head",
    "open the door",
    "closes the door",
    "picks up",
    "puts down",
    "缓慢转身",
    "快速奔跑",
    "向前奔跑",
    "朝镜头走来",
    "缓慢行走",
    "轻轻挥手",
    "抬头仰望",
    "回头凝视",
    "伸出手",
    "转过身",
    "拿起",
    "放下",
    "打开",
    "关上",
    "奔跑",
    "行走",
    "走路",
    "跳跃",
    "飞行",
    "飞翔",
    "站立",
    "坐在",
    "躺在",
    "跳舞",
    "转头",
    "微笑",
    "说话",
    "挥手",
    "拥抱",
    "驾驶",
    "游泳",
    "攀爬",
    "战斗",
    "凝视",
    "举起",
    "落下",
    "穿过",
    "走进",
    "离开",
    "running",
    "runs",
    "walking",
    "walks",
    "standing",
    "stands",
    "sitting",
    "sits",
    "flying",
    "flies",
    "jumping",
    "jumps",
    "dancing",
    "dances",
    "turning",
    "turns",
    "waving",
    "waves",
    "looking",
    "looks",
    "reaching",
    "reaches",
    "holding",
    "holds",
    "swimming",
    "swims",
    "climbing",
    "climbs",
    "fighting",
    "fights",
)

_SCENE_KEYWORDS: tuple[str, ...] = (
    "cyberpunk city",
    "neon-lit street",
    "rainy street",
    "moon surface",
    "mars surface",
    "red desert",
    "deep space",
    "underwater",
    "forest",
    "desert",
    "beach",
    "mountain",
    "cafe",
    "office",
    "bedroom",
    "stage",
    "ruins",
    "mars",
    "moon",
    "月球背面",
    "月球表面",
    "赛博朋克城市",
    "霓虹街道",
    "雨夜街道",
    "雨夜",
    "太空",
    "宇宙",
    "水下",
    "海底",
    "森林",
    "沙漠",
    "海边",
    "海滩",
    "雪山",
    "山脉",
    "咖啡馆",
    "办公室",
    "卧室",
    "舞台",
    "废墟",
    "城市",
    "街道",
    "室内",
    "室外",
)

_AUDIO_POSITIVE_TERMS: tuple[str, ...] = (
    "audio",
    "sound",
    "soundtrack",
    "music",
    "sfx",
    "ambience",
    "voiceover",
    "voice-over",
    "dialogue",
    "narration",
    "rain sound",
    "wind sound",
    "配乐",
    "音乐",
    "音效",
    "声音",
    "环境声",
    "旁白",
    "对白",
    "人声",
    "雨声",
    "风声",
    "海浪声",
    "鸟鸣",
    "脚步",
)

_AUDIO_NEGATIVE_TERMS: tuple[str, ...] = (
    "no audio",
    "without audio",
    "muted",
    "silent",
    "sound off",
    "无音频",
    "没有音频",
    "无声音",
    "静音",
    "无声",
    "关闭音频",
    "关闭声音",
)

_SUBTITLE_NEGATIVE_TERMS: tuple[str, ...] = (
    "no subtitles",
    "without subtitles",
    "no captions",
    "without captions",
    "subtitles off",
    "captions off",
    "无字幕",
    "没有字幕",
    "关闭字幕",
    "不显示字幕",
)

_SUBTITLE_POSITIVE_TERMS: tuple[str, ...] = (
    "subtitles",
    "subtitle",
    "captions",
    "caption",
    "字幕",
    "captioning",
)

_NEGATIVE_MARKERS_RE = re.compile(
    r"(?:negative constraints?|avoid|without|do not|don't|不要|避免|禁止|排除|不得)"
    r"\s*[:：]?\s*",
    re.IGNORECASE,
)


class PromptParser:
    """Deterministic rule parser for Chinese and English natural-language prompts."""

    def parse(self, raw_prompt: str, overrides: dict[str, Any] | None = None) -> PromptSchema:
        if not isinstance(raw_prompt, str):
            raise TypeError("raw_prompt must be a string")
        overrides = overrides or {}
        if not isinstance(overrides, dict):
            raise TypeError("overrides must be a dict or None")

        text = raw_prompt.strip()
        clauses = self._clauses(text)

        subject = self._extract_labeled(text, "subject") or self._extract_subject(
            text, clauses
        )
        scene = self._extract_labeled(text, "scene") or self._extract_scene(text)
        action = self._extract_labeled(text, "action") or self._find_phrase(
            text, _ACTION_TERMS
        )
        camera = self._extract_labeled(text, "camera") or self._find_phrase(
            text, _CAMERA_TERMS
        )
        style = self._extract_labeled(text, "style") or self._find_phrase(
            text, _STYLE_TERMS
        )
        lighting = self._extract_labeled(text, "lighting") or self._find_phrase(
            text, _LIGHTING_TERMS
        )

        duration_ms = self._extract_duration(text)
        aspect_ratio = self._extract_aspect_ratio(text)
        audio = self._extract_audio(text)
        subtitles = self._extract_subtitles(text)
        references = self._extract_references(text)
        negative_constraints = self._extract_negative_constraints(text)

        if "duration_ms" in overrides and overrides["duration_ms"] is not None:
            duration_ms = self._coerce_duration_ms(overrides["duration_ms"])
        if "aspect_ratio" in overrides and overrides["aspect_ratio"] is not None:
            aspect_ratio = self._normalize_aspect_ratio(str(overrides["aspect_ratio"]))
        if "audio" in overrides and overrides["audio"] is not None:
            if not isinstance(overrides["audio"], dict):
                raise ValueError("overrides.audio must be a dict")
            audio.update(overrides["audio"])
        if "subtitles" in overrides and overrides["subtitles"] is not None:
            if not isinstance(overrides["subtitles"], dict):
                raise ValueError("overrides.subtitles must be a dict")
            subtitles.update(overrides["subtitles"])
        if "references" in overrides and overrides["references"] is not None:
            if not isinstance(overrides["references"], list):
                raise ValueError("overrides.references must be a list")
            references = list(overrides["references"])
        if "negative_constraints" in overrides and overrides["negative_constraints"]:
            extra_constraints = overrides["negative_constraints"]
            if not isinstance(extra_constraints, list):
                raise ValueError("overrides.negative_constraints must be a list")
            negative_constraints = self._merge_unique(
                negative_constraints,
                [str(item) for item in extra_constraints],
            )

        schema_extras: dict[str, Any] = {}
        requested_resolution = overrides.get("resolution")
        if requested_resolution is not None and str(requested_resolution).strip():
            schema_extras["resolution"] = str(requested_resolution).strip()

        return PromptSchema(
            subject=subject or "画面核心主体",
            scene=scene or "具有空间层次的连续场景",
            action=action or "自然连贯的肢体动作",
            camera=camera or "中景平视固定镜头",
            style=style or "电影感写实风格",
            lighting=lighting or "自然柔和布光",
            duration_ms=duration_ms,
            aspect_ratio=aspect_ratio,
            audio=audio,
            subtitles=subtitles,
            references=references,
            negative_constraints=negative_constraints,
            raw_prompt=raw_prompt,
            memory_refs=[],
            enhanced=False,
            enhancement_notes=[],
            **schema_extras,
        )

    @staticmethod
    def _clauses(text: str) -> list[str]:
        return [part.strip() for part in _CLAUSE_SPLIT_RE.split(text) if part.strip()]

    @staticmethod
    def _extract_labeled(text: str, field_name: str) -> str:
        labels = _LABELS[field_name]
        label_pattern = "|".join(re.escape(label) for label in labels)
        match = re.search(
            rf"(?:^|[，,。；;\n])\s*(?:{label_pattern})\s*[:：=]\s*"
            r"([^，,。；;\n]+)",
            text,
            re.IGNORECASE,
        )
        if not match:
            match = re.search(
                rf"(?:{label_pattern})\s*[:：=]\s*([^，,。；;\n]+)",
                text,
                re.IGNORECASE,
            )
        if not match:
            return ""
        return match.group(1).strip().strip("\"'“”")

    @staticmethod
    def _find_phrase(text: str, terms: tuple[str, ...]) -> str:
        lowered = text.casefold()
        for term in sorted(terms, key=len, reverse=True):
            index = lowered.find(term.casefold())
            if index >= 0:
                return text[index : index + len(term)].strip()
        return ""

    def _extract_subject(self, text: str, clauses: list[str]) -> str:
        subject_prefix_re = re.compile(
            r"(?:主角(?:是|为)?|主体(?:是|为)?|画面(?:中|里)?(?:的|有|是)?)"
            r"\s*([^，,。；;]+)",
            re.IGNORECASE,
        )
        quantifier_re = re.compile(
            r"((?:一个|一只|一位|一名|一群|一头|一匹|一辆|一艘|一架|一座|一片|"
            r"一双|一对|一位|一抹|一束)[^，,。；;]+)",
            re.IGNORECASE,
        )
        english_subject_re = re.compile(
            r"^(?:a|an|the)\s+([^,.;]+)", re.IGNORECASE
        )

        for clause in clauses:
            match = subject_prefix_re.search(clause)
            if match:
                candidate = self._trim_subject(match.group(1))
                if candidate:
                    return candidate

            match = quantifier_re.search(clause)
            if match:
                candidate = self._trim_subject(match.group(1))
                if candidate:
                    return candidate

            match = english_subject_re.search(clause)
            if match:
                candidate = self._trim_subject(
                    f"{clause.split()[0]} {match.group(1)}"
                )
                if candidate:
                    return candidate

        for clause in clauses:
            if self._find_phrase(clause, _CAMERA_TERMS) == clause:
                continue
            if self._find_phrase(clause, _STYLE_TERMS) == clause:
                continue
            if self._find_phrase(clause, _LIGHTING_TERMS) == clause:
                continue
            candidate = self._trim_subject(clause)
            if candidate:
                return candidate
        return ""

    @staticmethod
    def _trim_subject(candidate: str) -> str:
        candidate = candidate.strip().strip("\"'“”")
        candidate = re.sub(
            r"^(?:有|是|为|画面中(?:的)?|画面里(?:的)?|镜头前(?:的)?)\s*",
            "",
            candidate,
        ).strip()
        candidate = re.split(r"(?<!正)在", candidate, maxsplit=1)[0].strip()
        candidate = re.split(
            r"\s+(?:is|are|was|were|walks?|runs?|stands?|sits?|flies?|jumps?|"
            r"dances?|turns?|waves?|looks?|reaches?|holds?|swims?|climbs?|"
            r"fights?|walking|running|standing|sitting|flying|jumping|dancing|"
            r"turning|waving|looking|reaching|holding|swimming|climbing|fighting)\b",
            candidate,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        for verb in _ACTION_TERMS:
            if not re.search(r"[\u4e00-\u9fff]", verb):
                continue
            index = candidate.find(verb)
            if index >= 4 and not candidate[:index].rstrip().endswith("的"):
                candidate = candidate[:index].strip()
                break
        candidate = candidate.rstrip("，,。；; ")
        if candidate in {"一个", "一只", "一位", "一名", "一群", "the", "a", "an"}:
            return ""
        return candidate[:120].strip()

    def _extract_scene(self, text: str) -> str:
        chinese_scene_re = re.compile(
            r"(?:在|于)([^，,。；;]{1,100}?)"
            r"(?=正在|沿着|穿过|走进|离开|奔跑|行走|走路|走|跑|飞|站立|坐在|"
            r"躺在|跳跃|跳舞|攀爬|战斗|凝视|回头|，|,|。|；|;|$)"
        )
        match = chinese_scene_re.search(text)
        if match:
            scene = match.group(1).strip(" 的")
            if scene:
                return scene

        keyword_scene = self._find_phrase(text, _SCENE_KEYWORDS)
        if keyword_scene:
            return keyword_scene

        english_scene_re = re.compile(
            r"\b(?:in|on|at|across|through|inside|near|under|above|over)\s+"
            r"(?:a|an|the)?\s*([^,.;]+?)"
            r"(?=\s+(?:at|during|while|with|walking|running|standing|sitting|"
            r"flying|jumping|dancing|looking|holding|walks?|runs?|stands?|sits?)\b"
            r"|[,.;]|$)",
            re.IGNORECASE,
        )
        match = english_scene_re.search(text)
        if match:
            scene = match.group(1).strip()
            if scene:
                return scene

        return ""

    @staticmethod
    def _extract_duration(text: str) -> int:
        match = _DURATION_RE.search(text)
        if not match:
            return DEFAULT_DURATION_MS
        return PromptParser._duration_match_to_ms(match.group(1), match.group(2))

    @staticmethod
    def _duration_match_to_ms(value: str, unit: str) -> int:
        amount = float(value)
        normalized_unit = unit.casefold()
        if normalized_unit in {
            "s",
            "sec",
            "secs",
            "second",
            "seconds",
            "秒",
            "秒钟",
        }:
            amount *= 1000
        return int(round(amount))

    @classmethod
    def _coerce_duration_ms(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("duration_ms must be a number, not a boolean")
        if isinstance(value, (int, float)):
            return int(round(value))
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("duration_ms must not be blank")
            match = _DURATION_RE.search(stripped)
            if match:
                return cls._duration_match_to_ms(match.group(1), match.group(2))
            try:
                return int(round(float(stripped)))
            except ValueError as exc:
                raise ValueError("duration_ms must be numeric") from exc
        raise ValueError("duration_ms must be a number or numeric string")

    @staticmethod
    def _normalize_aspect_ratio(value: str) -> str:
        normalized = value.strip().replace("：", ":").replace(" ", "")
        match = re.fullmatch(r"(\d{1,2}(?:\.\d+)?)[xX](\d{1,2}(?:\.\d+)?)", normalized)
        if match:
            normalized = f"{match.group(1)}:{match.group(2)}"
        return normalized

    @classmethod
    def _extract_aspect_ratio(cls, text: str) -> str:
        match = _ASPECT_RATIO_RE.search(text)
        if match:
            return f"{match.group(1)}:{match.group(2)}"

        lowered = text.casefold()
        if any(term in lowered for term in ("竖屏", "竖版", "vertical", "portrait")):
            return "9:16"
        if any(term in lowered for term in ("方形", "square")):
            return "1:1"
        if any(term in lowered for term in ("横屏", "横版", "landscape")):
            return "16:9"
        return DEFAULT_ASPECT_RATIO

    @staticmethod
    def _extract_audio(text: str) -> dict[str, Any]:
        lowered = text.casefold()
        clauses = PromptParser._clauses(text)
        relevant_clauses = [
            clause
            for clause in clauses
            if any(term in clause.casefold() for term in _AUDIO_POSITIVE_TERMS)
        ]
        description = "；".join(relevant_clauses)[:500]
        negative = any(term in lowered for term in _AUDIO_NEGATIVE_TERMS)
        positive = bool(relevant_clauses)

        voiceover = any(
            term in lowered
            for term in ("旁白", "voiceover", "voice-over", "narration")
        )
        dialogue = any(term in lowered for term in ("对白", "dialogue", "conversation"))
        music = any(
            term in lowered for term in ("音乐", "配乐", "bgm", "music", "soundtrack")
        )

        sfx: list[str] = []
        for sound_term in (
            "雨声",
            "风声",
            "海浪声",
            "鸟鸣",
            "脚步",
            "rain sound",
            "wind sound",
            "waves",
            "birds",
            "footsteps",
        ):
            if sound_term.casefold() in lowered:
                sfx.append(sound_term)

        enabled = positive and not negative
        if not enabled:
            mode = "none"
        elif dialogue:
            mode = "dialogue"
        elif voiceover:
            mode = "voiceover"
        elif music:
            mode = "music"
        else:
            mode = "ambient"

        return {
            "enabled": enabled,
            "mode": mode,
            "description": description,
            "music": description if music else "",
            "sfx": sfx,
            "voiceover": voiceover,
            "dialogue": dialogue,
        }

    @staticmethod
    def _extract_subtitles(text: str) -> dict[str, Any]:
        lowered = text.casefold()
        clauses = PromptParser._clauses(text)
        negative = any(term in lowered for term in _SUBTITLE_NEGATIVE_TERMS)
        relevant = [
            clause
            for clause in clauses
            if any(term in clause.casefold() for term in _SUBTITLE_POSITIVE_TERMS)
            and not any(
                marker in clause.casefold()
                for marker in ("不要", "避免", "禁止", "no ", "without ")
            )
        ]
        enabled = bool(relevant) and not negative

        language = "zh-CN"
        if any(term in lowered for term in ("中英双语", "双语", "bilingual")):
            language = "zh-en"
        elif any(term in lowered for term in ("英文", "english")):
            language = "en"
        elif any(term in lowered for term in ("日文", "japanese")):
            language = "ja"
        elif any(term in lowered for term in ("中文", "chinese", "mandarin")):
            language = "zh-CN"

        subtitle_text = ""
        quoted_match = re.search(r"(?:字幕|captions?|subtitles?)\s*[:：]\s*[“\"](.+?)[”\"]", text)
        if quoted_match:
            subtitle_text = quoted_match.group(1).strip()

        return {
            "enabled": enabled,
            "language": language,
            "mode": "burned-in" if enabled else "off",
            "text": subtitle_text,
        }

    @staticmethod
    def _extract_references(text: str) -> list[Any]:
        references: list[Any] = []
        for match in re.finditer(r"https?://[^\s，,。；;]+", text):
            references.append(
                {
                    "type": "reference",
                    "uri": match.group(0),
                    "source": "user_input",
                }
            )
        labeled_match = re.search(
            r"(?:参考图|参考视频|参考素材|references?)\s*[:：]\s*([^。\n]+)",
            text,
            re.IGNORECASE,
        )
        if labeled_match:
            values = [
                item.strip()
                for item in re.split(r"[，,；;、]", labeled_match.group(1))
                if item.strip()
            ]
            for value in values:
                references.append({"type": "reference_description", "value": value})
        return references

    @classmethod
    def _extract_negative_constraints(cls, text: str) -> list[str]:
        found: list[str] = []
        for match in _NEGATIVE_MARKERS_RE.finditer(text):
            remainder = text[match.end() :]
            segment = re.split(r"[。\n；;]", remainder, maxsplit=1)[0]
            for item in re.split(r"[，,、]| and ", segment):
                cleaned = item.strip(" 的和与及。.;；:：")
                if not cleaned:
                    continue
                if len(cleaned) > 80:
                    cleaned = cleaned[:80].rstrip()
                found.append(cleaned)
        return cls._merge_unique(REQUIRED_NEGATIVE_CONSTRAINTS, found)

    @staticmethod
    def _merge_unique(*groups: list[str]) -> list[str]:
        merged: list[str] = []
        seen: set[str] = set()
        for group in groups:
            for item in group:
                text = str(item).strip()
                if not text:
                    continue
                key = re.sub(r"\s+", " ", text).casefold()
                if key in seen:
                    continue
                seen.add(key)
                merged.append(text)
        return merged
