# -*- coding: utf-8 -*-
"""BSAI Magi-2 两段式提示词编译器 · ComfyUI 节点

三个节点：
  BSAI_Magi2_TwoStagePrompt  —— 一次生成：简报(+参考图) → caption JSON → 两段提示词
  BSAI_Magi2_PromptPair      —— 已有/手改好的 caption JSON → 两段提示词（不调模型，可复现）
  BSAI_Magi2_PromptCheck     —— caption JSON 自检报表

引擎复用 BSAI 全家桶的 BSAI_QwenModelLoader 输出（BSAI_QWEN_MODEL 对象），
llama.cpp 本地 GGUF / Strata / Qwen4 / Nemotron 等后端都可直接喂进来。
"""

import base64
import json
import os
import sys
import time

import folder_paths

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None

from . import magi2_prompt_core as core

_HELPERS = {"mod": None, "tried": False}

PREVIEW_STYLES = ["[Core concept] 分块（084 模板）", "单段自然语言"]


# ---------------------------------------------------------------------------
# 引擎适配
# ---------------------------------------------------------------------------
def _load_helpers():
    """复用 ComfyUI 里已经加载的那份 BSAI_QwenNodes。

    自己再 import 一份会拿到另一套模块全局，`_BSAI_QwenStorage` 单例也就不是
    加载器用的那个，unload 会静默清空 —— 表现为出完提示词显存不降。

    只在名字对得上的模块里探测，且每步都兜异常：有些插件的 ModuleType
    自定义了 __getattr__ 会抛 ImportError（如 seedvr2 的 _C_flashattention），
    而 hasattr 只吞 AttributeError，扫全量 sys.modules 会被它炸掉。
    """
    if _HELPERS["tried"]:
        return _HELPERS["mod"]
    _HELPERS["tried"] = True
    cand = []
    for name, mod in list(sys.modules.items()):
        if mod is None or ("BSAI_QwenNodes" not in name and "BSAI_ComfyUI_Nodes" not in name):
            continue
        try:
            ok = hasattr(mod, "_bsai_release_llm_after_inference") and hasattr(mod, "_BSAI_QwenStorage")
        except Exception:
            ok = False
        if ok:
            cand.append((name, mod))
    if cand:
        cand.sort(key=lambda kv: 0 if "BSAI_QwenNodes" in kv[0] else 1)
        _HELPERS["mod"] = cand[0][1]
        print("[Magi2Prompt] 已挂接 %s 的收尾助手（同一 storage 单例）" % cand[0][0])
        return _HELPERS["mod"]
    print("[Magi2Prompt] 未找到已加载的 BSAI_QwenNodes，auto_unload 仅做 gc + empty_cache")
    return None


def _call_llm(llm, messages, params):
    import inspect
    kwargs = dict(params or {})
    kwargs["messages"] = messages
    try:
        sig = inspect.signature(llm.create_chat_completion)
        has_var = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    except Exception:
        has_var = True
    if not has_var:
        kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
    return llm.create_chat_completion(**kwargs)


def _llm_text(out):
    try:
        msg = out["choices"][0]["message"]
    except Exception:
        return str(out)
    text = msg.get("content") or ""
    if not text:
        text = msg.get("reasoning_content") or ""
    return text


def _release_llm(llm):
    mod = _HELPERS["mod"]
    if mod is not None:
        try:
            mod._bsai_release_llm_after_inference()
            return True
        except Exception as e:
            print("[Magi2Prompt] 复用 BSAI 收尾助手失败: %s" % e)
    for attr in ("close", "unload"):
        f = getattr(llm, attr, None)
        if callable(f):
            try:
                f()
            except Exception:
                pass
    try:
        import gc
        gc.collect()
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass
    return True


def _is_http_backend(llm):
    return hasattr(llm, "_mgr") or hasattr(llm, "engine")


def _image_to_item(img, tag="img"):
    """IMAGE tensor -> OpenAI vision 内容块（本地 file://，HTTP 后端再转 data URI）。"""
    if img is None or Image is None:
        return None
    tmp_dir = os.path.join(folder_paths.get_temp_directory(), "bsai_magi2_prompt")
    os.makedirs(tmp_dir, exist_ok=True)
    path = os.path.join(tmp_dir, "magi2_%s_%d.jpg" % (tag, int(time.time() * 1000)))
    try:
        if hasattr(img, "cpu"):
            if img.dim() == 4:
                img = img[0]
            arr = (img.cpu().numpy() * 255).astype("uint8")
        else:
            arr = img
        if arr.shape[-1] == 4:
            arr = arr[:, :, :3]
        im = Image.fromarray(arr)
        w, h = im.size
        if max(w, h) > 1536:
            k = 1536.0 / max(w, h)
            im = im.resize((int(w * k), int(h * k)), Image.Resampling.LANCZOS)
        im.save(path, quality=95)
        return {"type": "image_url", "image_url": {"url": "file://" + path.replace("\\", "/")}}
    except Exception as e:
        print("[Magi2Prompt] 参考图转存失败，已忽略: %s" % e)
        return None


def _to_data_uri(item):
    url = item["image_url"]["url"]
    if not url.startswith("file://"):
        return item
    local = url[7:]
    if local.startswith("/") and len(local) > 3 and local[2] == ":":
        local = local[1:]
    with open(local, "rb") as f:
        b = base64.b64encode(f.read()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b}}


def _resolve_out_dir(output_dir, tag):
    base = (output_dir or "").strip()
    if not base:
        base = os.path.join(folder_paths.get_output_directory(), "MAGI2_两段式提示词")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(base, "%s_%s" % (stamp, core.slugify(tag)))
    os.makedirs(path, exist_ok=True)
    return path


def _write_files(out_dir, preview, refiner, caption_json, report):
    paths = {}
    for name, content in (("preview_prompt.txt", preview),
                          ("refiner_prompt.txt", refiner),
                          ("caption.json", caption_json),
                          ("report.txt", report)):
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content or "")
        paths[name] = p
    return paths


# ---------------------------------------------------------------------------
# 节点 1：一次生成（LLM）
# ---------------------------------------------------------------------------
class BSAI_Magi2_TwoStagePrompt:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "qwen_model": ("BSAI_QWEN_MODEL", {"tooltip": "接 BSAI_QwenModelLoader 的输出；本节点只用它的推理能力"}),
                "brief": ("STRING", {
                    "multiline": True,
                    "default": "雨夜霓虹街，一个女人撑透明伞在湿街面走过，镜头跟着她的脚，最后停在招牌前的呼吸。",
                    "tooltip": "中文简述即可：主体、场景、要发生什么、情绪落点。多打几句比一句准。",
                }),
                "mode": (["I2V 图生视频（官方 i2v 八键）", "T2V 文生视频（官方 t2v 两层）"], {"default": "I2V 图生视频（官方 i2v 八键）"}),
                "strength": (core.STRENGTH_NAMES, {"default": "Medium 中补（推荐）"}),
                "category": (core.CATEGORY_NAMES, {"default": "自动判定"}),
                "duration": ("FLOAT", {"default": 10.0, "min": 1.0, "max": 30.0, "step": 0.1}),
                "preview_style": (PREVIEW_STYLES, {"default": PREVIEW_STYLES[0]}),
                "preview_max_chars": ("INT", {"default": 1400, "min": 300, "max": 4000, "step": 50}),
                "max_tokens": ("INT", {"default": 12288, "min": 1024, "max": 65536, "step": 256}),
                "temperature": ("FLOAT", {"default": 0.55, "min": 0.0, "max": 1.5, "step": 0.05}),
                "seed": ("INT", {"default": 0, "min": 0, "max": 0xffffffffffffffff}),
                "auto_unload": ("BOOLEAN", {"default": True, "tooltip": "出完提示词立刻释放 LLM 显存，给后面的 Magi-2 让位"}),
                "save_files": ("BOOLEAN", {"default": True, "tooltip": "把两段提示词 + caption.json 落盘备查"}),
                "output_dir": ("STRING", {"default": "", "tooltip": "留空 = ComfyUI/output/MAGI2_两段式提示词/"}),
                "tag": ("STRING", {"default": "shot", "tooltip": "落盘文件夹名后缀，建议写镜头号"}),
            },
            "optional": {
                "image_1": ("IMAGE", {"tooltip": "I2V：首帧参考图（可多张，第 1 张为主体）"}),
                "image_2": ("IMAGE",),
                "image_3": ("IMAGE",),
                "extra_constraints": ("STRING", {"multiline": True, "default": "",
                                                 "tooltip": "硬约束：台词原文、道具不可变项、禁止出现的元素等"}),
                "fix_attempts": ("INT", {"default": 1, "min": 0, "max": 3,
                                         "tooltip": "JSON 不合法/自检不过时，自动带着错误清单重试的次数"}),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("preview_prompt", "refiner_prompt", "caption_json", "report")
    FUNCTION = "run"
    CATEGORY = "BSAI/Magi2"
    OUTPUT_NODE = False

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def run(self, qwen_model, brief, mode, strength, category, duration, preview_style,
            preview_max_chars, max_tokens, temperature, seed, auto_unload, save_files,
            output_dir, tag, image_1=None, image_2=None, image_3=None,
            extra_constraints="", fix_attempts=1):

        if not hasattr(qwen_model, "create_chat_completion"):
            raise TypeError("qwen_model 不是 BSAI 引擎对象，请把 BSAI_QwenModelLoader 的 model 输出接进来。")

        _load_helpers()
        n_img = 0
        media = []
        for idx, img in enumerate([image_1, image_2, image_3], 1):
            item = _image_to_item(img, "i%d" % idx)
            if item:
                media.append(item)
                n_img += 1

        sys_prompt = core.system_prompt(mode)
        user_text = core.build_user_message(brief, mode, strength, category, duration,
                                            extra_constraints, n_img)
        content = [{"type": "text", "text": user_text}] + media
        if _is_http_backend(qwen_model):
            content = [_to_data_uri(x) if x.get("type") == "image_url" else x for x in content]

        messages = [{"role": "system", "content": sys_prompt},
                    {"role": "user", "content": content}]
        params = {
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "top_p": 0.9,
            "top_k": 20,
            "repeat_penalty": 1.05,
            "presence_penalty": 0.0,
            "frequency_penalty": 0.0,
            "seed": int(seed) if int(seed) >= 0 else None,
            "stream": False,
        }

        raw = ""
        caption, caption_json = None, ""
        errs, warns = ["尚未解析"], []
        attempts = 1 + max(0, int(fix_attempts))
        try:
            for attempt in range(attempts):
                if attempt == 0:
                    msgs = messages
                else:
                    msgs = messages + [
                        {"role": "assistant", "content": raw[:4000]},
                        {"role": "user", "content": "上面的 JSON 不合规。问题清单：\n- %s\n"
                                                    "请只输出修正后的完整 JSON 对象，不要解释。"
                                                    % "\n- ".join(errs + warns)},
                    ]
                out = _call_llm(qwen_model, msgs, params)
                raw = _llm_text(out)
                try:
                    caption, caption_json = core.extract_json(raw)
                    errs, warns = core.validate(caption, mode, float(duration))
                except Exception as e:
                    errs, warns = [str(e)], []
                    caption = None
                    continue
                if not errs:
                    break
        finally:
            if auto_unload:
                try:
                    _release_llm(qwen_model)
                except Exception:
                    pass

        if caption is None:
            raise RuntimeError("模型没有产出可用 JSON（已重试 %d 次）。原始输出尾部：\n%s"
                               % (attempts - 1, (raw or "")[-800:]))

        preview, refiner = core.render_pair(caption, mode, preview_style, int(preview_max_chars))
        caption_json = json.dumps(caption, ensure_ascii=False, indent=2)

        report_lines = [
            "Magi-2 两段式提示词 · %s" % ("T2V" if core.is_t2v(mode) else "I2V"),
            "补全强度=%s | 类别=%s | 时长=%.1fs | 参考图=%d 张" % (strength, category, float(duration), n_img),
            "Preview %d 字 / Refiner %d 字" % (len(preview), len(refiner)),
            "自检 ERROR=%d WARN=%d" % (len(errs), len(warns)),
        ]
        if errs:
            report_lines += ["ERROR: " + e for e in errs]
        if warns:
            report_lines += ["WARN: " + w for w in warns]
        report = "\n".join(report_lines)
        print("[Magi2Prompt] " + report.replace("\n", " | "))

        if save_files:
            try:
                out_dir = _resolve_out_dir(output_dir, "%s_%s" % (tag, core.is_t2v(mode) and "t2v" or "i2v"))
                paths = _write_files(out_dir, preview, refiner, caption_json, report)
                print("[Magi2Prompt] 已落盘: %s" % out_dir)
                report += "\n落盘: %s" % out_dir
                for k, v in paths.items():
                    print("[Magi2Prompt]   %s" % v)
            except Exception as e:
                report += "\n落盘失败: %s" % e

        return (preview, refiner, caption_json, report)


# ---------------------------------------------------------------------------
# 节点 2：手改 JSON 再渲染（不调模型）
# ---------------------------------------------------------------------------
class BSAI_Magi2_PromptPair:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "caption_json": ("STRING", {"multiline": True, "default": "{}",
                                            "tooltip": "直接贴 caption JSON（官方 i2v 八键 / t2v 两层），不跑模型也能出两段提示词"}),
                "mode": (["I2V 图生视频（官方 i2v 八键）", "T2V 文生视频（官方 t2v 两层）"],
                         {"default": "I2V 图生视频（官方 i2v 八键）"}),
                "preview_style": (PREVIEW_STYLES, {"default": PREVIEW_STYLES[0]}),
                "preview_max_chars": ("INT", {"default": 1400, "min": 300, "max": 4000, "step": 50}),
                "save_files": ("BOOLEAN", {"default": True}),
                "output_dir": ("STRING", {"default": ""}),
                "tag": ("STRING", {"default": "shot_manual"}),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("preview_prompt", "refiner_prompt", "caption_json", "report")
    FUNCTION = "run"
    CATEGORY = "BSAI/Magi2"
    OUTPUT_NODE = False

    def run(self, caption_json, mode, preview_style, preview_max_chars, save_files, output_dir, tag):
        caption, _ = core.extract_json(caption_json)
        errs, warns = core.validate(caption, mode)
        preview, refiner = core.render_pair(caption, mode, preview_style, int(preview_max_chars))
        pretty = json.dumps(caption, ensure_ascii=False, indent=2)
        report = "\n".join(
            ["Magi-2 两段式提示词（手改 JSON 重渲染）",
             "Preview %d 字 / Refiner %d 字" % (len(preview), len(refiner)),
             "自检 ERROR=%d WARN=%d" % (len(errs), len(warns))]
            + ["ERROR: " + e for e in errs]
            + ["WARN: " + w for w in warns]
        )
        if save_files:
            try:
                out_dir = _resolve_out_dir(output_dir, tag or "shot_manual")
                _write_files(out_dir, preview, refiner, pretty, report)
                report += "\n落盘: %s" % out_dir
            except Exception as e:
                report += "\n落盘失败: %s" % e
        return (preview, refiner, pretty, report)


# ---------------------------------------------------------------------------
# 节点 3：自检
# ---------------------------------------------------------------------------
class BSAI_Magi2_PromptCheck:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "caption_json": ("STRING", {"multiline": True, "default": "{}"}),
                "mode": (["I2V 图生视频（官方 i2v 八键）", "T2V 文生视频（官方 t2v 两层）"],
                         {"default": "I2V 图生视频（官方 i2v 八键）"}),
                "duration": ("FLOAT", {"default": 10.0, "min": 1.0, "max": 30.0, "step": 0.1}),
            },
        }

    RETURN_TYPES = ("BOOLEAN", "STRING")
    RETURN_NAMES = ("ok", "report")
    FUNCTION = "run"
    CATEGORY = "BSAI/Magi2"

    def run(self, caption_json, mode, duration):
        try:
            caption, _ = core.extract_json(caption_json)
        except Exception as e:
            return (False, "JSON 解析失败: %s" % e)
        errs, warns = core.validate(caption, mode, float(duration))
        preview, refiner = core.render_pair(caption, mode)
        lines = ["ERROR=%d WARN=%d" % (len(errs), len(warns)),
                 "Preview %d 字 / Refiner %d 字" % (len(preview), len(refiner))]
        lines += ["ERROR: " + e for e in errs] + ["WARN: " + w for w in warns]
        return (not errs, "\n".join(lines))


NODE_CLASS_MAPPINGS = {
    "BSAI_Magi2_TwoStagePrompt": BSAI_Magi2_TwoStagePrompt,
    "BSAI_Magi2_PromptPair": BSAI_Magi2_PromptPair,
    "BSAI_Magi2_PromptCheck": BSAI_Magi2_PromptCheck,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BSAI_Magi2_TwoStagePrompt": "BSAI Magi2 两段式提示词编译器（一键 · 走LLM）",
    "BSAI_Magi2_PromptPair": "BSAI Magi2 两段式提示词渲染（手改JSON · 不调模型）",
    "BSAI_Magi2_PromptCheck": "BSAI Magi2 两段式提示词自检",
}
