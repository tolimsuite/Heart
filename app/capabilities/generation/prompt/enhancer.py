from __future__ import annotations

from app.capabilities.generation.prompt.parser import PromptSchema


class PromptEnhancer:
    """Adds executable visual and motion detail without resubmitting raw text."""

    _NOTES: tuple[str, ...] = (
        "补全主体、场景与动作的可执行描述",
        "补充镜头运动、构图与焦点细节",
        "统一视觉风格与光影层次",
    )

    def enhance(self, schema: PromptSchema) -> PromptSchema:
        enhanced = schema.model_copy(deep=True)

        if not enhanced.subject.strip() or enhanced.subject == "画面核心主体":
            enhanced.subject = "画面核心主体，外观特征清晰可辨"

        if not enhanced.scene.strip() or enhanced.scene == "具有空间层次的连续场景":
            enhanced.scene = "具有前景、中景和背景层次的连续场景"

        if not enhanced.action.strip() or enhanced.action == "自然连贯的肢体动作":
            enhanced.action = "主体以清晰可读的姿态完成核心动作，起势、过程和收势自然连贯"
        elif "动作过程完整" not in enhanced.action:
            enhanced.action = (
                f"{enhanced.action.rstrip('。.')}，动作过程完整，关键姿态清晰可辨"
            )

        if not enhanced.camera.strip() or enhanced.camera == "中景平视固定镜头":
            enhanced.camera = (
                "35mm 电影镜头，中景平视，缓慢推进，主体始终位于视觉重心"
            )
        elif "构图稳定" not in enhanced.camera:
            enhanced.camera = (
                f"{enhanced.camera.rstrip('。.')}，构图稳定，焦点持续跟随主体"
            )

        if not enhanced.style.strip() or enhanced.style == "电影感写实风格":
            enhanced.style = "电影感写实风格，材质细节丰富，色彩体系统一"
        elif "色彩统一" not in enhanced.style:
            enhanced.style = f"{enhanced.style.rstrip('。.')}，材质与色彩体系统一"

        if not enhanced.lighting.strip() or enhanced.lighting == "自然柔和布光":
            enhanced.lighting = (
                "自然柔和的侧逆光，主体轮廓清晰，环境光层次自然"
            )
        elif "光影层次" not in enhanced.lighting:
            enhanced.lighting = (
                f"{enhanced.lighting.rstrip('。.')}，光影层次清晰，主体轮廓可辨"
            )

        enhanced.enhanced = True
        for note in self._NOTES:
            if note not in enhanced.enhancement_notes:
                enhanced.enhancement_notes.append(note)
        return enhanced
