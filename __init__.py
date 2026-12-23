# -*- coding: utf-8 -*-
"""BSAI-ComfyUI-Magi2-Prompt

把 Magi-2 官方两段式分镜提示词规范（i2v 八键 / t2v 两层）做成一个 ComfyUI 节点：
一次运行 = 简报(+参考图) → 结构化 caption JSON → Preview / Refiner 两段提示词，
并直接接进 BSAI_Magi2_Preview / BSAI_Magi2_Refiner 的两个 prompt 输入框。
"""

from .nodes import NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]
