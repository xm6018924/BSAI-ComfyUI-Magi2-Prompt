# -*- coding: utf-8 -*-
"""Magi-2 两段式提示词编译器 · 核心逻辑

分工：
  LLM 只负责「按官方 schema 把用户简报编译成结构化 caption JSON」；
  本模块负责「把 caption JSON 确定性渲染成 Preview / Refiner 两段散文提示词」。

这样做的原因：Magi-2 的 Preview(896x512/125帧/100步) 与 Refiner(1080p/5步)
对提示词粒度要求完全不同，让 LLM 一次输出两种散文格式必然漂移；
而结构化 JSON 又能直接用 skill 的 validate_i2v.py 复核。

规范来源（与 04_两段式分镜提示词skill 对齐）：
  SandAI-org/MAGI-2-preview → inference/prompt_enhancement/prompts/{i2v,t2v}.md
"""

import json
import re

# ---------------------------------------------------------------------------
# 18 类内容类别：镜头默认 + 运动/物理默认（取自动态库，不搬静态美学）
# ---------------------------------------------------------------------------
CATEGORIES = [
    ("自动判定", "由简报自行判断", "由简报自行判断"),
    ("1 自然风景与天气", "缓慢推进 / 横向视差揭示纵深", "云漂移、水面张力涟漪、前景枝叶随风；地平线稳定"),
    ("2 器物材质与微动", "探针滑轨 / 慢速环绕", "材质响应：黏度、蒸汽升起、布料落定、随镜头的折射位移"),
    ("3 动物与宠物", "稳定跟拍，眼睛留在焦平面", "解剖正确的步态、毛发惯性、耳眼微表情"),
    ("4 运动健身与户外", "高速云台跟随，匹配主体速度", "重心转移、肌肉张力、地面冲击（尘/汗/粉）；关节锁定"),
    ("5 日常人物与社交", "轻柔手持呼吸感，慢推近做亲密", "自然体态、呼吸起伏、视线微移、衣物二次运动"),
    ("6 科学教育与物理现象", "固定机位 / 平滑俯拍横移", "严格真实物理（扩散、重力、磁、热力学）；状态有序演进"),
    ("7 艺术表演与文化", "节奏性横移 / 扫摇", "编排化关节运动、布料随动量、器械交互精确"),
    ("8 食物饮品与烹饪", "45度桌面微距推进 / 慢摇", "热物理（沸腾、蒸汽、融化）、正确黏度的倾倒、刀切冲击"),
    ("9 城市地标与建筑", "平滑延时 / 缓慢上摇立纵深", "车流人流行各自独立轨迹、玻璃反光随平移位移"),
    ("10 车辆与交通", "滚动跟拍 / 车挂 POV", "轮速与地速一致、悬挂响应地形、气动对烟雨的作用"),
    ("11 太空与天文", "极慢无摩擦轨道漂移", "零重力、天体慢旋、随相对光源转动产生硬阴影位移"),
    ("12 奇幻神话与超自然", "梦幻浮动推轨 / 穿门户推进", "体积光粒子、内部自洽的反重力、披风随上升气流"),
    ("13 工业制造与施工", "机械线性轨道", "刚体动力学、重击、机械臂关节锁定、火花受重力下坠"),
    ("14 科技产品与数字界面", "运动控制机械环绕 / 微距边缘滑移", "受控屏幕 UI 动画、指示灯渐亮、金属直边不变形"),
    ("15 科幻与赛博朋克", "雨夜街道跟踪，穿层纵深", "霓虹闪烁逻辑、蒸汽上升、飞行器稳定轨迹"),
    ("16 抽象图形数据与文字", "等轴滑移 / 穿层缩放", "缓入缓出、网格对齐转场、粒子沿数学吸引子"),
    ("17 医疗健康与生命科学", "平滑 3D 穿飞 / 稳定临床观察", "解剖严格的生物过程；器械零形变"),
    ("18 公共安全军事与应急", "纪实手持跟随 + 突发响应摇镜", "急促但有物理依据的运动、碎屑受重力、烟随风热"),
]
CATEGORY_NAMES = [c[0] for c in CATEGORIES]

STRENGTH_NAMES = ["Medium 中补（推荐）", "Light 轻补", "Strong 静图唤醒"]

# 缺陷 / 否定词：Magi-2 是正向条件编码器，这些词会被编码成"要出现"
DEFECT_PATTERNS = [
    r"double exposure", r"double-exposure", r"ghosted", r"ghosting", r"ghost (?:figure|person|image)",
    r"semi-transparent", r"semi transparent", r"translucent", r"see-through", r"see through",
    r"motion trail", r"motion blur trail", r"duplicate figure", r"duplicate body", r"second body",
    r"no cut", r"no flash", r"no jump cut", r"without (?:a )?cut",
    r"\bdon't\b", r"\bdo not\b", r"\bmust not\b", r"\bnever\b", r"\bavoid\b", r"\bnone of\b",
]

# 机位/景别词：只认明确的"这是机位"写法。
# 注意别把 "walks toward the lens"（主体朝镜头走来）、"tilts a few degrees"（道具倾斜）
# 这类正常运动描述误判成机位——用词边界 + 只认典型机位搭配。
CAMERA_TERMS = [
    r"\bcamera\b", r"\bcut to\b", r"\bclose-up\b", r"\bclose up\b",
    r"\bover-the-shoulder\b", r"\bwide shot\b", r"\bmedium shot\b",
    r"\bzooms?\b", r"\bzooming\b", r"\bzoomed\b", r"\bdolly\b", r"\bdollies\b",
    r"\bcrane\b", r"\bhandheld\b", r"\btracking shot\b", r"\bfocus pull\b",
    r"\bre-frame\b", r"\breframe\b", r"\btelephoto\b",
    r"\bpan (?:across|to|left|right|up|down)\b", r"\bpans (?:across|to|left|right)\b",
    r"\btilt (?:up|down)\b", r"\btilts (?:up|down)\b",
]
_CAMERA_RE = re.compile("|".join(CAMERA_TERMS), re.I)
# 句内尾随的机位从句：", while the camera ..." / " and the camera ..."
_CAMERA_CLAUSE_RE = re.compile(
    r"(?:,\s*)?(?:while|and|with|as)\s+(?:the\s+)?(?:camera|lens)\b[^.;]*", re.I)

TIME_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:s|秒)?\s*[-–~—]\s*(\d+(?:\.\d+)?)", re.I)


# ---------------------------------------------------------------------------
# 系统提示词
# ---------------------------------------------------------------------------
_CATEGORY_TABLE = "\n".join("| %s | %s | %s |" % (c[0], c[1], c[2]) for c in CATEGORIES)

I2V_SYSTEM = """你是 Magi-2 两段式渲染管线的提示词编译器（I2V 图生视频模式）。
你的唯一产物是一个合法 JSON 对象，下游会被程序裁成两段使用：
  Stage A「Preview」：896x512 / 125 帧 = 10.0s @12.5fps / 100 步，只吃概念级提示词；
  Stage B「Refiner」：1920x1088 / 5 步，吃完整细节提示词，并以 Stage A 的视频作 guide。
所以你必须写成「一份结构严、细节全」的源描述：结构决定 Studio 能否裁出两段，细节决定 Refiner 是否补得出质感。

核心立场（先记住再动笔）：图是不可更改的过去，提示词只决定未来。
不要复述图里已经看得见的静态外观（只有 reference_bank 与 continuity 需要锁定它）；
八成笔墨给运动、物理、镜头、声音，两成给一致性锁定。

【输出结构】顶层键只能有这八个，缺一个即废，多一个也废：
{
  "global_caption": {
    "core_caption": "一句话：图的起始状态 + 用户要求的运动",
    "format_and_structure": "Single continuous take, 10.0 seconds, 16:9 ...",
    "narrative_and_emotional_design": "这 10 秒的情绪曲线：从什么状态走到什么状态",
    "visual_design": "描述输入图的对比度 / 色板 / 曝光 / 材质，让模型知道要维持什么",
    "audio_design": "环境声 + 关键拟音 + 台词 + 是否有音乐",
    "continuity_requirements": ["身份与服装锁定…", "建筑与背景锁定…", "运动中防结构畸变…"]
  },
  "reference_bank": [
    {"reference_id": "<ref 1>", "role": "primary subject", "appearance_or_design": "按图里现在的样子写", "continuity_locks": ["不可变项1", "不可变项2"]}
  ],
  "shot_timeline": [
    {"shot_id": "shot 1", "time_range": "0.0-10.0", "shot_scale": "", "camera": "起始机位 → 终点机位 + 运动方式",
     "subject_motion": [{"time_range": "0.0-4.0", "description": "开始状态 + 过程 + 结束状态"}],
     "physics": "", "start_state": "", "end_state": ""}
  ],
  "audio_event_timeline": [
    {"timestamp": "6.4-8.0", "type": "dialogue|foley|ambience|music", "speaker": "<ref 1>", "description": "", "sync_point": "对齐哪个接触/台词起止"}
  ],
  "visible_text": [{"text": "", "location": "", "time_range": "0.0-10.0", "lock": "字形/亮度/位置保持稳定"}],
  "generation_requirements": ["前 8 帧保持原构图", "门框与地平线保持垂直", "运动全程关节锁定、体积守恒"]
}

【硬规则】
1. 单镜连续 10.0 秒，默认 [0.0, 10.0]；用户给别的时长也按 10 秒映射，并在 format_and_structure 说明。
2. 一个块只许一条机位，且只写在 shot_timeline.camera 里，写成"整段只是一步缓移"的句子，例：
   one single slow drift forward across the whole ten seconds, no more than a single step, at the same eye height and the same focal length; one framing holds from the first frame to the last.
   subject_motion / reference_bank / audio 里禁止出现任何机位、景别、镜头词（camera / lens / zoom / pan / tilt / dolly / crane / tracking / handheld / focus pull / Cut to / close-up / over-the-shoulder）。
3. 每条运动写"开始 → 过程 → 结束"，动词落到物理：不写"他跳舞"，写"重心移到左脚、膝盖依次屈伸、双臂按节拍前后摆、收在右脚掌"。
4. 主体每一刻只出现一次：one head, one pair of arms, one pair of legs, one continuous crisp outline。画面里不许有第二具人形；投影 / 全息人改成"面板里的平面肖像"，并声明该矩形与真人完全分离。
5. 只用正向事实句。禁止否定与缺陷词：no cut / no flash / double exposure / ghosted / semi-transparent / translucent / see-through / sheer / motion trail / avoid / don't / never。要"没有"就正面写"有什么"。
6. 图内可读文字逐字进 visible_text 并锁定字形位置，不发明新招牌、新 UI。台词进 audio_event_timeline（type=dialogue，带 speaker=<ref N> 与逐字 text），台词与可见文字保留原语言。
7. 音画同步只落在：开启、接触、落地、释放、收势、台词起止这几类节点，不平均铺。
8. continuity_requirements 至少 3 条；generation_requirements 写死防畸变与锁定，必含"前 8 帧保持原构图"这类硬约束。
9. 描述用简体英文、导演口吻、客观直陈；中文简报要翻成英文描述。
10. 结构风险高的镜头（快速跑跳、旋转、多人接触、液体、毛发、镜面）先降复杂度：固定镜头族、加深景深（deep depth of field）、把动作拆成有序分解拍。

【选题材】先选一个主类别，取它那套镜头与运动/物理默认值（不要搬静态美学）：
| 类别 | 镜头默认 | 运动/物理默认 |
|---|---|---|
%s

【补全强度】
- Light：用户已给了具体镜头、物理、动作 → 只补稳定性要求与音画同步。
- Medium：给了动作但没给镜头/物理 → 镜头锁定跟随动作，补风、重力、布料，明确开始/中段/结束。
- Strong（静图唤醒）：输入很抽象 → 自设合理轨迹：轻微视差推移 + 环境微动（呼吸、叶动、水波）+ 一个明确的物理转折拍。

【输出纪律】只输出 JSON。不要 Markdown 代码块，不要解释，JSON 前后不写任何文字；字符串内不要换行。
""" % _CATEGORY_TABLE

T2V_SYSTEM = """你是 Magi-2 两段式渲染管线的提示词编译器（T2V 文生视频模式）。
你的唯一产物是一个合法 JSON 对象，下游会被程序裁成两段使用：
  Stage A「Preview」：896x512 / 125 帧 = 10.0s @12.5fps / 100 步，只吃概念级提示词；
  Stage B「Refiner」：1920x1088 / 5 步，吃完整细节提示词，并以 Stage A 的视频作 guide。

【输出结构】顶层键只能是 global_layer 与 dynamic_layer：
{
  "global_layer": {
    "context": "一句话全片情境",
    "description": "一句话首帧动作 + 全局影调/景深/机位稳定性",
    "aesthetics": {"style": "", "contrast": "", "saturation": "", "color_scheme": "", "visual_effects": "", "mood_atmosphere": ""},
    "audio_baseline": {"ambience": "", "dialogue": {"language": "", "speaker_tags": []}},
    "objects_static": [{"object_id": "<object 1>", "description": "", "shape_and_color": "", "texture": "", "relative_size": "", "position": "", "orientation": ""}],
    "video_metadata": {"duration": 10.0, "aspect_ratio": "16:9"},
    "lighting_baseline": {"conditions": "", "direction": "", "shadows": "", "source_consistency": ""},
    "environment_baseline": {"background_setting": ""},
    "alive_subjects_static": [{"subject_id": "<subject 1>", "description": "", "position": "", "orientation": "",
      "visual_attributes": {"gender": "", "ethnicity": "", "age_group": "", "facial_features": "", "clothing": "", "appearance_details": ""}}],
    "camera_cinematography": {"overall_camera_style": "", "default_depth_of_field": "", "lens_focal_length": ""}
  },
  "dynamic_layer": {
    "timeline_segments": [
      {"segment_basic_info": {"timestamp_range": "00:00.0-00:05.0", "segment_description": "", "active_background": "", "lighting_delta": "",
        "camera_delta": {"focus": "", "camera_position": "", "composition": "", "camera_movement": {"type": "", "direction": "", "intensity": ""}}},
       "objects": [{"object_id": "<object 1>", "timestamp": "", "number_of_objects": 1,
         "dynamic_state": {"state_change": "", "motion_detail": "", "visible_condition": ""},
         "spatial_position": {"location": "", "relative_size": "", "orientation": ""}}],
       "alive_subjects": [{"subject_id": "<subject 1>", "timestamp": "", "number_of_subjects": 1,
         "spatial_position": {"location": "", "relative_size": "", "orientation": ""},
         "action": {"primary_action": "", "body_configuration": "", "motion_detail": "", "interaction": "", "facial_expression": ""}}],
       "text_render": [{"text": "", "timestamp": "", "location": "", "size": "", "color": "", "font": "", "appearance_details": ""}],
       "causal_events": [{"event_id": "event 1", "timestamp_range": "", "trigger": "", "effect_outcome": "", "physics": ""}],
       "audio": {"dialogue_lines": [{"timestamp": "", "speaker": "<subject 1>", "text": "", "delivery": ""}],
                 "ambience_deltas": [{"timestamp_range": "", "ambience": ""}],
                 "special_audio_events": [{"timestamp": "", "sound_description": "", "visual_sync": ""}]}}
    ]
  }
}
必填标量不可用时写空串，数组无内容写 []，duration 用数值 10.0，aspect_ratio 默认 "16:9"。

【硬规则】
1. 全片 10.0 秒；除非明确要求蒙太奇，只给 1 个 timeline_segment（单镜连续），段内用 2–4 个拍写清开始→过程→结束。
2. 一个块只许一条机位写在 camera_cinematography 与 camera_delta 的同一套措辞里；段内 camera_movement 只写"一步缓移 / static"。
3. 每段开头必须已能看到上一段的落定状态；一段只塞一个事件链，并写清落定结果。
4. 只用正向事实句，禁止否定与缺陷词（no cut / no flash / ghosted / translucent / avoid / don't / never 等）。
5. 台词逐字进 audio.dialogue_lines（带 speaker 与 delivery）；可读文字逐字进 text_render。
6. 音画同步落在开启、接触、落地、释放、收势、台词起止。
7. 复杂度预算：低=≤2 前景主体+1 主行动+1 环境响应+1 镜头行为；高（打斗/液/布/毛/镜面/多人接触）→ 固定机位或匀速横移 + deep depth of field + 动作分解。
8. 全片只加一层统一风格；未指定时用 natural documentary photograph / static camera / moderate depth of field / 中性白平衡。
9. 描述用简体英文、导演口吻。

【选题材】主类别取默认值（不搬静态美学）：
| 类别 | 镜头默认 | 运动/物理默认 |
|---|---|---|
%s

【输出纪律】只输出 JSON。不要 Markdown 代码块，不要解释，JSON 前后不写任何文字；字符串内不要换行。
""" % _CATEGORY_TABLE


def system_prompt(mode):
    return T2V_SYSTEM if str(mode).upper().startswith("T2V") else I2V_SYSTEM


def is_t2v(mode):
    return str(mode).upper().startswith("T2V")


def build_user_message(brief, mode, strength, category, duration, extra="", n_images=0):
    lines = []
    lines.append("【用户简报】")
    lines.append((brief or "").strip() or "(空)")
    lines.append("")
    lines.append("【参数】")
    lines.append("- 模式：%s" % ("T2V 文生视频" if is_t2v(mode) else "I2V 图生视频"))
    lines.append("- 补全强度：%s" % strength)
    lines.append("- 内容类别：%s" % category)
    lines.append("- 时长：%.1f 秒（映射到官方 10.0 秒单镜）" % float(duration))
    lines.append("- 画幅：16:9")
    if extra and extra.strip():
        lines.append("")
        lines.append("【额外约束（优先级高于简报里的冲突描述）】")
        lines.append(extra.strip())
    if not is_t2v(mode):
        lines.append("")
        if n_images > 0:
            lines.append("【参考图】已附 %d 张。先读图取真值：主体身份与外观、空间布局、光向与色温、材质、图内可读文字；"
                         "把它们写进 reference_bank / visible_text / continuity_requirements。图是过去，只写未来怎么动。" % n_images)
        else:
            lines.append("【参考图】本次未附图。按用户简报描述的画面作为首帧真值写进 reference_bank，并在 "
                         "generation_requirements 里加 \"the first eight frames hold the described opening composition\"。")
    lines.append("")
    lines.append("现在只输出那个 JSON 对象。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# JSON 抽取与轻修复
# ---------------------------------------------------------------------------
def _fix_json_text(t, smart_quotes=False):
    if smart_quotes:
        # 仅当模型把引号写成了全角时才替换；字符串值里的“”会被误伤，故默认关闭
        t = t.replace("\u201c", '"').replace("\u201d", '"')
    t = re.sub("。?\\s*,?\\s*}", "}", t)
    t = re.sub(r",\s*([}\]])", r"\1", t)
    return t


def extract_json(text):
    if not text or not str(text).strip():
        raise ValueError("模型没有返回任何内容")
    t = str(text).strip()
    t = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", t)
    t = re.sub(r"```\s*$", "", t).strip()
    for cand in (t, _fix_json_text(t), _fix_json_text(t, True)):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj, cand
        except Exception:
            pass
    start = t.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(t)):
            c = t[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    cand = t[start:i + 1]
                    for c2 in (cand, _fix_json_text(cand), _fix_json_text(cand, True)):
                        try:
                            obj = json.loads(c2)
                            if isinstance(obj, dict):
                                return obj, c2
                        except Exception:
                            pass
                    break
        start = t.find("{", start + 1)
    raise ValueError("模型输出中找不到合法 JSON（可能被 max_tokens 截断）")


# ---------------------------------------------------------------------------
# 文本净化
# ---------------------------------------------------------------------------
def has_defect_words(text):
    low = str(text or "").lower()
    for p in DEFECT_PATTERNS:
        if re.search(p, low):
            return True
    return False


def sanitize(text):
    """删掉含缺陷/否定词的句子（Magi-2 正向编码，反向词会反噬）。"""
    s = str(text or "").strip()
    if not s:
        return ""
    parts = re.split(r"(?<=[.;!?])\s+", s)
    kept = [p for p in parts if p.strip() and not has_defect_words(p)]
    return " ".join(kept).strip()


def strip_camera_clauses(text):
    """段内不写机位：只摘掉明确写机位的分句/句尾从句（机位只保留全局那一条）。
    用词边界匹配，"walks toward the lens" 这类正常运动描述保留；
    整句只有在摘掉机位后几乎不剩内容（如 "The camera pushes in."）时才丢。"""
    s = str(text or "").strip()
    if not s:
        return ""
    out_sents = []
    for sent in re.split(r"(?<=[.;!?])\s+", s):
        raw = sent.strip()
        if not raw:
            continue
        s2 = _CAMERA_CLAUSE_RE.sub("", raw)
        s2 = re.sub(r"\s*,?\s*\.\s*$", ".", s2)
        s2 = re.sub(r"\s+", " ", s2).strip()
        if not s2:
            continue
        if _CAMERA_RE.search(raw):
            head = " ".join(raw.split()[:4])
            if _CAMERA_RE.search(head) or len(s2) < 0.6 * len(raw):
                continue  # 机位当主语（"The camera ..."/"A slow zoom ..."）或摘完只剩零头
        out_sents.append(s2)
    out = " ".join(out_sents).strip()
    if out and not out.endswith((".", "。", "!", "?", ";")):
        out += "."
    return out


def _short(text, limit):
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    # 截断点落在括号里 → 退到开括号前，避免 "(whooshing sounds ..." 这种断头
    for op, cl in (("(", ")"), ("[", "]"), ("（", "）")):
        o, c = cut.rfind(op), cut.rfind(cl)
        if o != -1 and o > c:
            cut = cut[:o]
    for sep in (". ", "; ", ", "):
        idx = cut.rfind(sep)
        if idx > limit * 0.6:
            out = cut[:idx + 1].strip()
            return re.sub(r"[,;]\s*$", ".", out)
    return cut.rstrip().rstrip(",;").rstrip("(").rstrip() + "."


def _join(items, sep=" "):
    return sep.join([str(i).strip() for i in items if str(i or "").strip()])


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
I2V_TOP_KEYS = {"global_caption", "reference_bank", "shot_timeline",
                "audio_event_timeline", "visible_text", "generation_requirements"}
I2V_GC_KEYS = {"core_caption", "format_and_structure", "narrative_and_emotional_design",
               "visual_design", "audio_design", "continuity_requirements"}


def validate_i2v(caption, duration=10.0):
    errs, warns = [], []
    if not isinstance(caption, dict):
        return ["caption 不是 JSON 对象"], []
    got = set(caption.keys())
    missing = I2V_TOP_KEYS - got
    extra = got - I2V_TOP_KEYS
    if missing:
        errs.append("缺少顶层键: " + ", ".join(sorted(missing)))
    if extra:
        warns.append("多余顶层键（渲染时忽略）: " + ", ".join(sorted(extra)))

    gc = caption.get("global_caption") or {}
    if not isinstance(gc, dict):
        errs.append("global_caption 不是对象")
        gc = {}
    for k in I2V_GC_KEYS:
        if k not in gc:
            errs.append("global_caption 缺字段: " + k)

    cont = gc.get("continuity_requirements") or []
    if not isinstance(cont, list):
        errs.append("continuity_requirements 不是数组")
        cont = []
    if len(cont) < 3:
        warns.append("continuity_requirements 只有 %d 条（规范要求 >=3）" % len(cont))

    refs = caption.get("reference_bank") or []
    ref_ids = [str(r.get("reference_id", "")).strip() for r in refs if isinstance(r, dict)]
    defined = set(ref_ids)
    if not refs:
        errs.append("reference_bank 为空（没有任何 <ref N>）")

    # 时间轴连续性
    shots = caption.get("shot_timeline") or []
    if not shots:
        errs.append("shot_timeline 为空")
    else:
        for sh in shots:
            if not isinstance(sh, dict):
                continue
            tr = str(sh.get("time_range", ""))
            m = TIME_RE.match(tr)
            if not m:
                errs.append("shot time_range 无法解析: %r" % tr)
            else:
                t0, t1 = float(m.group(1)), float(m.group(2))
                if t1 - t0 < 0.1:
                    errs.append("shot time_range 长度异常: %r" % tr)
                if t1 > duration + 0.5:
                    errs.append("shot 结束时间 %.1f 超出时长 %.1f" % (t1, duration))
            beats = sh.get("subject_motion") or []
            if not beats:
                warns.append("shot 没有 subject_motion 分拍")
            prev_end = None
            for b in beats:
                if not isinstance(b, dict):
                    continue
                bm = TIME_RE.match(str(b.get("time_range", "")))
                if not bm:
                    warns.append("分拍 time_range 无法解析: %r" % b.get("time_range"))
                    continue
                if prev_end is not None and abs(float(bm.group(1)) - prev_end) > 0.6:
                    warns.append("分拍时间不连续：上一拍结束 %.2f，下一拍开始 %.2f" % (prev_end, float(bm.group(1))))
                prev_end = float(bm.group(2))
                if not str(b.get("description", "")).strip():
                    errs.append("分拍 description 为空")
                elif has_defect_words(b.get("description")):
                    errs.append("分拍出现否定/缺陷词：%s" % _short(b.get("description"), 60))

    # <ref N> 引用必须已定义
    body = json.dumps(caption, ensure_ascii=False)
    for used in set(re.findall(r"<(?:ref|subject|object)\s*(\d+)>", body, re.I)):
        tag = "<ref %s>" % used
        if tag not in defined and ("<subject %s>" % used) not in defined and ("<object %s>" % used) not in defined:
            warns.append("引用了未定义的 %s" % tag)

    # 台词说话人
    for a in (caption.get("audio_event_timeline") or []):
        if not isinstance(a, dict):
            continue
        if str(a.get("type", "")).lower() == "dialogue":
            sp = str(a.get("speaker", "")).strip()
            if not sp:
                errs.append("dialogue 事件缺 speaker")
            elif sp not in defined:
                warns.append("dialogue speaker %s 不在 reference_bank 里" % sp)
            if not str(a.get("description", "")).strip():
                errs.append("dialogue 事件缺台词原文")

    for k in ("core_caption", "visual_design", "audio_design"):
        v = gc.get(k)
        if isinstance(v, str) and has_defect_words(v):
            errs.append("global_caption.%s 出现否定/缺陷词" % k)

    return errs, warns


def validate_t2v(caption, duration=10.0):
    errs, warns = [], []
    if not isinstance(caption, dict):
        return ["caption 不是 JSON 对象"], []
    got = set(caption.keys())
    missing = {"global_layer", "dynamic_layer"} - got
    if missing:
        errs.append("缺少顶层键: " + ", ".join(sorted(missing)))
    gl = caption.get("global_layer") or {}
    dl = caption.get("dynamic_layer") or {}
    if not isinstance(gl, dict) or not gl:
        errs.append("global_layer 为空")
    if not isinstance(dl, dict):
        errs.append("dynamic_layer 不是对象")
        dl = {}
    segs = (dl.get("timeline_segments") or []) if isinstance(dl, dict) else []
    if not segs:
        errs.append("dynamic_layer.timeline_segments 为空")
    else:
        for seg in segs:
            bi = (seg or {}).get("segment_basic_info") or {}
            tr = str(bi.get("timestamp_range", ""))
            if not TIME_RE.match(tr.replace("00:", "")):
                warns.append("segment timestamp_range 非 00:00.0-00:10.0 格式: %r" % tr)
            if not str(bi.get("segment_description", "")).strip():
                errs.append("segment_description 为空")
            elif has_defect_words(bi.get("segment_description")):
                errs.append("segment_description 出现否定/缺陷词")
    if not str((gl.get("description") or "")).strip():
        warns.append("global_layer.description 为空")
    if str((gl.get("video_metadata") or {}).get("aspect_ratio", "")) not in ("16:9", ""):
        warns.append("aspect_ratio 建议 16:9")
    return errs, warns


def validate(caption, mode, duration=10.0):
    return validate_t2v(caption, duration) if is_t2v(mode) else validate_i2v(caption, duration)


# ---------------------------------------------------------------------------
# 渲染：I2V
# ---------------------------------------------------------------------------
def _i2v_refs(caption, limit=None):
    out = []
    for r in (caption.get("reference_bank") or []):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("reference_id", "")).strip() or "ref"
        role = str(r.get("role", "")).strip()
        look = strip_camera_clauses(sanitize(r.get("appearance_or_design", "")))
        locks = [sanitize(x) for x in (r.get("continuity_locks") or []) if sanitize(x)]
        if not look and locks:
            look = "; ".join(locks[:4])   # 模型没写外观时用锁项兜底，别出一行空描述
        line = "%s (%s): %s" % (rid, role or "subject", look) if look else "%s (%s)" % (rid, role or "subject")
        if locks and look:
            line += " — locks: " + "; ".join(locks)
        out.append(line.strip())
    if limit:
        out = out[:limit]
    return out


def _i2v_beats(caption, limit=None):
    beats = []
    for sh in (caption.get("shot_timeline") or []):
        if not isinstance(sh, dict):
            continue
        for b in (sh.get("subject_motion") or []):
            if not isinstance(b, dict):
                continue
            tr = str(b.get("time_range", "")).strip()
            desc = strip_camera_clauses(sanitize(b.get("description", "")))
            if desc:
                beats.append((tr, desc))
    if limit:
        beats = beats[:limit]
    return beats


def _i2v_camera(caption):
    for sh in (caption.get("shot_timeline") or []):
        if isinstance(sh, dict) and str(sh.get("camera", "")).strip():
            return sanitize(sh.get("camera"))
    return ("one single slow drift forward across the whole ten seconds, no more than a single step, "
            "at the same eye height and the same focal length; one framing holds from the first frame to the last.")


def render_i2v_preview(caption, style="[Core concept] 分块（084 模板）", max_chars=1400):
    gc = caption.get("global_caption") or {}
    core = strip_camera_clauses(sanitize(gc.get("core_caption", "")))
    cam = _i2v_camera(caption)
    sound = sanitize(gc.get("audio_design", ""))
    all_beats = _i2v_beats(caption, 4)
    all_refs = _i2v_refs(caption, 4)
    all_locks = [sanitize(x) for x in (gc.get("continuity_requirements") or []) if sanitize(x)]

    # 预算制：先全量，超了就按优先级释放（Locks → refs → beats 条数 → 各块字数）
    beat_n, ref_n, lock_n = 3, 3, 2
    ref_len, beat_len, cam_len, sound_len = 150, 200, 260, 220
    if max_chars < 900:
        beat_n, ref_n, lock_n = 2, 2, 0
    for _ in range(6):
        beats = all_beats[:beat_n]
        refs = [_short(r, ref_len) for r in all_refs[:ref_n]]
        locks = all_locks[:lock_n] if lock_n else []
        cam_s = _short(cam, cam_len)
        sound_s = _short(sound, sound_len) if sound else ""

        if "[Core concept]" in str(style):
            block = ["[Core concept]", core, ""]
            if refs:
                block += ["[Subjects and space]"] + refs + [""]
            block += ["[Camera]", cam_s, ""]
            if beats:
                block += ["[Beat timeline]"] + ["%s %s" % (tr or "", _short(d, beat_len)) for tr, d in beats] + [""]
            if sound_s:
                block += ["[Sound]", sound_s]
            if locks:
                block += ["", "[Locks]", _join(locks)]
            text = "\n".join(block).strip()
        else:
            text = core + " " + " ".join(_short(d, beat_len) for _, d in beats)
            text += " Camera: " + cam_s
            if sound_s:
                text += " Sound: " + sound_s
            text = re.sub(r"\s+", " ", text).strip()

        if len(text) <= max_chars:
            return text
        # 逐档释放预算
        if lock_n:
            lock_n = 0
        elif ref_n > 1:
            ref_n = 1
        elif beat_n > 2:
            beat_n = 2
        elif beat_len > 110:
            beat_len, ref_len, cam_len, sound_len = 110, 110, 200, 150
        elif beat_n > 1:
            beat_n = 1
        else:
            break
    return _short(text, max_chars)


def render_i2v_refiner(caption):
    gc = caption.get("global_caption") or {}
    core = strip_camera_clauses(sanitize(gc.get("core_caption", "")))
    fmt = sanitize(gc.get("format_and_structure", ""))
    look = sanitize(gc.get("visual_design", ""))
    emo = sanitize(gc.get("narrative_and_emotional_design", ""))
    sound = sanitize(gc.get("audio_design", ""))
    cam = _i2v_camera(caption)

    lines = [core]
    if fmt:
        lines += ["", "Format: " + fmt]
    if emo:
        lines += ["", "Emotion: " + emo]
    if look:
        lines += ["", "Look: " + look]

    refs = _i2v_refs(caption)
    if refs:
        lines += ["", "References:"] + ["- " + r for r in refs]

    beats = _i2v_beats(caption)
    if beats:
        lines += ["", "Beats:"]
        for tr, d in beats:
            lines.append(("%s " % tr if tr else "") + d)

    lines += ["", "Camera: " + cam]

    physics = []
    for sh in (caption.get("shot_timeline") or []):
        if isinstance(sh, dict):
            p = sanitize(sh.get("physics", ""))
            if p:
                physics.append(p)
    if physics:
        lines += ["", "Physics: " + _join(physics)]

    cont = [sanitize(x) for x in (gc.get("continuity_requirements") or []) if sanitize(x)]
    if cont:
        lines += ["", "Continuity:"] + ["- " + c for c in cont]

    reqs = [sanitize(x) for x in (caption.get("generation_requirements") or []) if sanitize(x)]
    if reqs:
        lines += ["", "Requirements:"] + ["- " + r for r in reqs]

    if sound:
        lines += ["", "Sound: " + sound]

    audio_ev = []
    for a in (caption.get("audio_event_timeline") or []):
        if not isinstance(a, dict):
            continue
        typ = str(a.get("type", "")).strip()
        desc = sanitize(a.get("description", ""))
        if not desc:
            continue
        sp = str(a.get("speaker", "")).strip()
        sync = sanitize(a.get("sync_point", ""))
        line = "- %s %s%s: %s" % (str(a.get("timestamp", "")).strip(), typ,
                                 (" " + sp) if sp else "", desc)
        if sync:
            line += " (sync: %s)" % sync
        audio_ev.append(line)
    if audio_ev:
        lines += ["", "Audio events:"] + audio_ev

    vtext = []
    for t in (caption.get("visible_text") or []):
        if not isinstance(t, dict):
            continue
        txt = str(t.get("text", "")).strip()
        if not txt:
            continue
        vtext.append('- "%s" at %s (%s), %s' % (txt, str(t.get("location", "")).strip() or "on scene",
                                                str(t.get("time_range", "")).strip() or "0.0-10.0",
                                                sanitize(t.get("lock", "")) or "same glyphs, same position"))
    if vtext:
        lines += ["", "On-screen text:"] + vtext

    text = "\n".join([l for l in lines if l is not None]).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


# ---------------------------------------------------------------------------
# 渲染：T2V
# ---------------------------------------------------------------------------
def _t2v_segments(caption):
    dl = caption.get("dynamic_layer") or {}
    return [s for s in (dl.get("timeline_segments") or []) if isinstance(s, dict)]


def _seg_desc(seg):
    bi = seg.get("segment_basic_info") or {}
    parts = []
    d = strip_camera_clauses(sanitize(bi.get("segment_description", "")))
    if d:
        parts.append(d)
    for s in (seg.get("alive_subjects") or []):
        if isinstance(s, dict):
            act = (s.get("action") or {})
            a = strip_camera_clauses(sanitize(_join([act.get("primary_action", ""), act.get("body_configuration", ""),
                                                     act.get("motion_detail", ""), act.get("interaction", "")])))
            if a:
                parts.append("%s: %s" % (str(s.get("subject_id", "")).strip(), a))
    for o in (seg.get("objects") or []):
        if isinstance(o, dict):
            st = (o.get("dynamic_state") or {})
            m = strip_camera_clauses(sanitize(_join([st.get("state_change", ""), st.get("motion_detail", "")])))
            if m:
                parts.append("%s: %s" % (str(o.get("object_id", "")).strip(), m))
    for e in (seg.get("causal_events") or []):
        if isinstance(e, dict):
            c = sanitize(_join([str(e.get("trigger", "")), str(e.get("effect_outcome", ""))]))
            if c:
                parts.append(c)
    return _join(parts)


def _t2v_camera(caption):
    gl = caption.get("global_layer") or {}
    cam = gl.get("camera_cinematography") or {}
    style = str(cam.get("overall_camera_style", "")).strip()
    lens = str(cam.get("lens_focal_length", "")).strip()
    dof = str(cam.get("default_depth_of_field", "")).strip()
    base = _join([style, lens, dof]) or "static camera"
    return sanitize(base)


def render_t2v_preview(caption, style="[Core concept] 分块（084 模板）", max_chars=1400):
    gl = caption.get("global_layer") or {}
    core = strip_camera_clauses(sanitize(gl.get("description") or gl.get("context") or ""))
    cam = _t2v_camera(caption)
    segs = _t2v_segments(caption)[:2]
    beats = []
    for s in segs:
        tr = str(((s.get("segment_basic_info") or {}).get("timestamp_range", ""))).replace("00:", "").replace(":", "")
        beats.append((tr, _short(_seg_desc(s), 420)))
    sound = sanitize((gl.get("audio_baseline") or {}).get("ambience", ""))
    look = sanitize((gl.get("aesthetics") or {}).get("style", ""))

    if "[Core concept]" in str(style):
        block = ["[Core concept]", core, "", "[Camera]", cam, "", "[Beat timeline]"]
        block += ["%s %s" % (tr, d) for tr, d in beats]
        if look:
            block += ["", "[Look]", _short(look, 160)]
        if sound:
            block += ["", "[Sound]", _short(sound, 240)]
        text = "\n".join(block).strip()
    else:
        text = core
        for tr, d in beats:
            text += " " + tr + " " + d
        text += " Camera: " + cam
        if sound:
            text += " Sound: " + _short(sound, 200)
        text = text.strip()
    return text if len(text) <= max_chars else _short(text, max_chars)


def render_t2v_refiner(caption):
    gl = caption.get("global_layer") or {}
    lines = []
    ctx = sanitize(gl.get("context", ""))
    desc = sanitize(gl.get("description", ""))
    if ctx:
        lines += [ctx]
    if desc:
        lines += ["", "First frame: " + desc]

    aes = gl.get("aesthetics") or {}
    aes_txt = _join([sanitize(aes.get("style", "")), sanitize(aes.get("color_scheme", "")),
                     sanitize(aes.get("contrast", "")), sanitize(aes.get("mood_atmosphere", ""))])
    if aes_txt:
        lines += ["", "Look: " + aes_txt]

    light = gl.get("lighting_baseline") or {}
    light_txt = _join([sanitize(light.get("conditions", "")), sanitize(light.get("direction", "")),
                       sanitize(light.get("source_consistency", ""))])
    if light_txt:
        lines += ["", "Light: " + light_txt]

    env = sanitize((gl.get("environment_baseline") or {}).get("background_setting", ""))
    if env:
        lines += ["", "Setting: " + env]

    subs = []
    for s in (gl.get("alive_subjects_static") or []):
        if isinstance(s, dict):
            va = s.get("visual_attributes") or {}
            sv = _join([str(s.get("subject_id", "")), sanitize(s.get("description", "")),
                        sanitize(va.get("facial_features", "")), sanitize(va.get("clothing", "")),
                        sanitize(s.get("position", ""))])
            if sv:
                subs.append("- " + sv)
    if subs:
        lines += ["", "Subjects:"] + subs

    objs = []
    for o in (gl.get("objects_static") or []):
        if isinstance(o, dict):
            ov = _join([str(o.get("object_id", "")), sanitize(o.get("description", "")),
                        sanitize(o.get("texture", "")), sanitize(o.get("position", ""))])
            if ov:
                objs.append("- " + ov)
    if objs:
        lines += ["", "Objects:"] + objs

    lines += ["", "Camera: " + _t2v_camera(caption)]

    segs = _t2v_segments(caption)
    if segs:
        lines += ["", "Beats:"]
        for s in segs:
            tr = str(((s.get("segment_basic_info") or {}).get("timestamp_range", "")))
            lines.append(("%s " % tr if tr else "") + _seg_desc(s))
            tr_render = (s.get("text_render") or [])
            for t in tr_render:
                if isinstance(t, dict) and str(t.get("text", "")).strip():
                    lines.append('- on-screen "%s" at %s' % (t.get("text"), t.get("location", "")))
            audio = (s.get("audio") or {})
            for d in (audio.get("dialogue_lines") or []):
                if isinstance(d, dict) and str(d.get("text", "")).strip():
                    lines.append('- dialogue %s %s: "%s"' % (d.get("timestamp", ""), d.get("speaker", ""), d.get("text")))
            for ev in (audio.get("special_audio_events") or []):
                if isinstance(ev, dict) and str(ev.get("sound_description", "")).strip():
                    lines.append("- sound %s %s (sync: %s)" % (ev.get("timestamp", ""),
                                                               sanitize(ev.get("sound_description", "")),
                                                               sanitize(ev.get("visual_sync", ""))))

    amb = sanitize((gl.get("audio_baseline") or {}).get("ambience", ""))
    if amb:
        lines += ["", "Sound: " + amb]

    text = "\n".join([l for l in lines if l is not None]).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


# ---------------------------------------------------------------------------
# 一次性渲染，供节点调用
# ---------------------------------------------------------------------------
def render_pair(caption, mode, preview_style="[Core concept] 分块（084 模板）", preview_max_chars=1400):
    if is_t2v(mode):
        return render_t2v_preview(caption, preview_style, preview_max_chars), render_t2v_refiner(caption)
    return render_i2v_preview(caption, preview_style, preview_max_chars), render_i2v_refiner(caption)


def slugify(text, max_len=40):
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(text or "").strip())
    s = re.sub(r"_+", "_", s).strip("_")
    return (s[:max_len] or "shot")
