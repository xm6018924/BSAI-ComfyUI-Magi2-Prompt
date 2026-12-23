# BSAI-ComfyUI-Magi2-Prompt

**Magi-2 官方两段式提示词规范 → 我一个节点直接出两段提示词**
**Official Magi-2 two-stage prompt spec → one node that writes both prompts for you**

[中文](#中文) | [English](#english)

---

## 中文

把 Magi-2 官方两段式分镜提示词规范（`magi2-i2v-prompt` 的 I2V 八键结构、`magi2-t2v-prompt` 的两层结构）做成一个 ComfyUI 节点：

一次运行 = 中文简报（可带 1~3 张参考图）→ 结构化 `caption JSON` → **Preview 提示词 + Refiner 提示词**，
两路 STRING 直接接到 `BSAI_Magi2_Preview.prompt` 和 `BSAI_Magi2_Refiner.prompt`，配好示例工作流就能一键跑完两段式出片。

推理不自己实现，直接复用 **BSAI 全家桶** 的 `BSAI_QwenModelLoader`（llama.cpp 本地 GGUF / Strata / Qwen4 / Nemotron 任选），模型的热加载与卸载也跟着全家桶走。

### 一、为什么让 LLM 出 JSON、代码出散文

| 环节 | 由谁做 | 原因 |
|---|---|---|
| 结构化创作（主体、空间、分拍、音画同步、连续性锁） | LLM 出 `caption JSON` | 这是规范真正要吃创造力的部分，而且 JSON 能被 `magi2-i2v-prompt/scripts/validate_i2v.py` 复核 |
| 渲染成两段提示词 | 本插件代码确定性渲染 | Preview（896×512 / 125 帧 / 100 步）与 Refiner（1080p / 5 步）粒度完全不同，让模型一次写两种散文必漂移；改字数还得重跑模型 |

代码侧固定执行的硬规则：

- **段内不写机位，机位只保留一条**：渲染时摘掉分拍里的 `camera / zoom / dolly / pan / tilt` 从句，只留全局一条 `Camera:` 行。匹配带词边界，`walks toward the lens` 这类正常运动描述不会被误删。
- **正向表述**：含 `no / never / avoid / don't / double exposure / ghosted / translucent / see-through / motion trail` 等否定或缺陷词的句子整句删掉，另外做自检告警（Magi-2 是正向条件编码器，这些词会被编码成"要出现"）。
- **一人一体一位**：参考行统一用 `<ref N>` 绑定，continuity locks 单独成块。
- **音画同步只落在开启 / 接触 / 落地 / 释放 / 收势 / 台词起止**（JSON 的 `sync_point` 原样写进 Refiner 的 `Audio events`）。
- **字数预算**：Preview 段默认 1400 字，超预算按 `Locks → refs → beats 条数 → 各块字数` 逐档释放，不做粗暴截尾。

### 二、三个节点

分类都在 `BSAI/Magi2`。

| 节点（显示名） | class | 作用 |
|---|---|---|
| `BSAI Magi2 两段式提示词编译器（一键 · 走LLM）` | `BSAI_Magi2_TwoStagePrompt` | 简报 → LLM → caption JSON → 两段提示词；JSON 不合规自动带错误清单重试 |
| `BSAI Magi2 两段式提示词渲染（手改JSON · 不调模型）` | `BSAI_Magi2_PromptPair` | 已有/手改的 caption JSON → 两段提示词，不重跑模型也能反复微调 |
| `BSAI Magi2 两段式提示词自检` | `BSAI_Magi2_PromptCheck` | 只做规范校验，输出 `ok` + 报告 |

主节点输出四路：`preview_prompt` / `refiner_prompt` / `caption_json` / `report`。

### 三、主节点参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `qwen_model` | — | 接 `BSAI_QwenModelLoader` 的 `model` 输出（类型 `BSAI_QWEN_MODEL`） |
| `brief` | 中文示例 | 中文简述：主体、场景、要发生什么、情绪落点。多写几句比写一句准 |
| `mode` | I2V | `I2V 图生视频（官方 i2v 八键）` / `T2V 文生视频（官方 t2v 两层）` |
| `strength` | `Medium 中补（推荐）` | 另有 `Light 轻补` / `Strong 静图唤醒`（静图唤醒 = 只有一张静图时补足时间轴与微动） |
| `category` | `自动判定` | 18 类内容类别；自动判定交给模型，用于挑镜头默认与物理默认 |
| `duration` | 10.0 | 秒。Preview 锁 125 帧 = 10s@12.5fps，改长只影响文案口径，不改帧数 |
| `preview_style` | `[Core concept] 分块（084 模板）` | 另一种是 `单段自然语言` |
| `preview_max_chars` | 1400 | Preview 段字数上限 |
| `max_tokens` | 12288 | LLM 单次上限 |
| `temperature` | 0.55 | |
| `seed` | 0 | 0 = 随机；固定值可复现 |
| `auto_unload` | true | 出完提示词立刻释放 LLM 显存，给 Magi-2 让位（24G 卡必须开） |
| `save_files` | true | 两段提示词 + caption.json 落盘 |
| `output_dir` | 空 | 留空 = `ComfyUI/output/MAGI2_两段式提示词/` |
| `tag` | `shot` | 落盘文件夹名后缀，建议写镜头号 |
| `image_1..3`（可选） | — | I2V 首帧参考图，第 1 张当主体 |
| `extra_constraints`（可选） | 空 | 台词原文、道具不可变项等硬约束，原样喂给模型 |
| `fix_attempts`（可选） | 1 | JSON 不合规时的自动重试次数（0~3） |

### 四、安装

```
ComfyUI/custom_nodes/BSAI-ComfyUI-Magi2-Prompt/
├── __init__.py
├── nodes.py
├── magi2_prompt_core.py
└── workflows/BSAI_Magi2_两段式_1080p_自动提示词.json
```

- 只依赖 ComfyUI 自带的 `folder_paths` 与本机 BSAI 节点包，不需要 `pip install` 任何东西。
- 必须装 `BSAI_ComfyUI_Nodes`（提供 `BSAI_QwenModelLoader`）。没有它时节点仍能加载，但一键节点没模型可用。
- 装好后重启 ComfyUI，节点出现在 `BSAI/Magi2`。

### 五、一键示例工作流

`workflows/BSAI_Magi2_两段式_1080p_自动提示词.json`

在官方标准流程 `BSAI_Magi2_两段式_1080p.json` 上改了 4 处：

1. 新增 **⓪ 两段式提示词** 节点（id 101），插在 ① 环境自检与 ② Preview 之间。
2. `preview_prompt → ② Preview.prompt`、`refiner_prompt → ③ Refiner.prompt` 两条线直接接好。
3. 原 `CR Text` 两条线断开并置旁路（mode=4），改名「【手动备用】…」；想手写就取消旁路、摘掉新节点的线。
4. `BSAI_QwenModelLoader` 从旁路启用：后端 `llama.cpp (local GGUF)`，模型 `Huihui-Qwen3.8-27B-abliterated-Q4_K-noMTP.gguf` + `Huihui-Qwen3.8_model-bf16_mmproj.gguf`，`context_length 16384`，`gpu_layers -1`，`enable_thinking false`。

运行顺序：⓪ 出两段提示词 → ① 环境自检 → ② Preview → ③ Refiner → ④ 保存。

**关于「自动填进两个输入框」**：ComfyUI 的 widget 值不会被别的节点在运行时写回，所以"自动填入"在实现上就是把节点的 STRING 输出连到 prompt 输入槽。一个输入槽只能挂一条线，因此示例里必须断掉原 `CR Text` 的线。

### 六、换后端

- **显存紧**：加载器 `backend` 改 `BSAI Qwen4 HTTP (Qwen4-35B-A3B @127.0.0.1:8084)`，其余不动，引擎由 `strata_manager` 自动拉起，提示词不占本机显存。`auto_unload` 仍建议开。
- **纯文本后端**（Flint / Nemotron）会丢图：I2V 的参考图只对多模态后端有效，此时只用 `brief` 文字也能出稿。

### 七、落盘产物

```
ComfyUI/output/MAGI2_两段式提示词/<时间戳>_<tag>_i2v/
├── preview_prompt.txt    # 给 ② Preview
├── refiner_prompt.txt    # 给 ③ Refiner
├── caption.json          # 模型产出的结构化稿，可手改后喂 PromptPair 节点
└── report.txt            # 强度/类别/时长/字数/自检结果
```

### 八、已知边界

- LLM 偶发把 JSON 写坏（截断、尾逗号、全角引号）：内置 `extract_json` 会剥 ``` 围栏、做平衡括号扫描，再依次尝试「仅尾逗号修复」「尾逗号 + 全角引号修复」。
- 全角引号修复只在尾逗号修复也失败时才启用——把字符串值里的 `“”` 换成 `"` 会破坏 JSON，所以默认关。
- 主节点带 `IS_CHANGED → nan`，同一张图重复排队都会真跑，不会被缓存跳过。
- 模型偶尔漏写 `core_concept`，此时 Preview 的 `[Core concept]` 段落为空，其余段落正常；要严格必填可把该字段列进校验器。
- `auto_unload` 依赖 BSAI 节点包里同一份 `_BSAI_QwenStorage` 单例；探测时只在名字含 `BSAI_QwenNodes` / `BSAI_ComfyUI_Nodes` 的模块里找，并对 `hasattr` 包异常，避免踩到第三方插件自定义 `__getattr__`（例如 `seedvr2_videoupscaler` 会抛 `ImportError`）。

### 九、实测记录（本机 4090 / ComfyUI 8181）

| 项 | 结果 |
|---|---|
| 27B GGUF + ctx16384 端到端 | 105.1s 成功，Preview 1204 字符 / Refiner 4166 字符，自检 ERROR=0 WARN=0 |
| 显存回收 | 跑前约 21 GB → 跑完 3.1 GB，`auto_unload` 生效 |
| 9B GGUF 进程内 | 加载 55s、出稿 48.3s |

---

## English

This plugin packages the official Magi-2 two-stage storyboard prompt spec (`magi2-i2v-prompt` eight-key I2V structure and the two-layer `magi2-t2v-prompt` structure) into a single ComfyUI node:

one run = a short Chinese brief (optionally 1–3 reference images) → structured `caption JSON` → **Preview prompt + Refiner prompt**.

Both strings can be wired straight into `BSAI_Magi2_Preview.prompt` and `BSAI_Magi2_Refiner.prompt`, so the bundled example workflow runs the whole two-stage pipeline with one click.

Inference is not reimplemented here: the node reuses the **BSAI pack**'s `BSAI_QwenModelLoader` (llama.cpp local GGUF / Strata / Qwen4 / Nemotron), including its model hot-load and unload behaviour.

### 1. Why the LLM writes JSON and code writes the prose

| Stage | Owner | Why |
|---|---|---|
| Creative structure (subject, space, beats, audio sync, continuity locks) | LLM → `caption JSON` | This is where creativity is actually needed, and the JSON can be re-checked with `magi2-i2v-prompt/scripts/validate_i2v.py` |
| Rendering the two prompts | deterministic code in this plugin | Preview (896×512 / 125 frames / 100 steps) and Refiner (1080p / 5 steps) sit at completely different granularity. One model pass producing both prose styles drifts; and editing length would force a model re-run |

Hard rules the renderer always enforces:

- **No camera language inside beats** — camera clauses (`camera / zoom / dolly / pan / tilt`) are stripped from beats; a single global `Camera:` line remains. Word-boundary matching keeps normal motion such as `walks toward the lens`.
- **Positive phrasing only** — sentences containing `no / never / avoid / don't / double exposure / ghosted / translucent / see-through / motion trail` are dropped and reported by the self-check. Magi-2 is a positive-conditioning encoder, so such words get encoded as "please show it".
- **One body, one identity** — references are bound as `<ref N>`, and continuity locks form their own block.
- **Audio sync only at onset / contact / landing / release / settle / dialogue boundaries** — the JSON `sync_point` is written verbatim into the Refiner's `Audio events`.
- **Character budget** — Preview defaults to 1400 characters; over-budget releases progressively along `locks → refs → beat count → per-block length`, never a blind truncation.

### 2. The three nodes

All under category `BSAI/Magi2`.

| Display name | class | Purpose |
|---|---|---|
| `BSAI Magi2 两段式提示词编译器（一键 · 走LLM）` | `BSAI_Magi2_TwoStagePrompt` | brief → LLM → caption JSON → both prompts; retries with the error list when the JSON is non-conforming |
| `BSAI Magi2 两段式提示词渲染（手改JSON · 不调模型）` | `BSAI_Magi2_PromptPair` | existing / hand-edited caption JSON → both prompts, no model call |
| `BSAI Magi2 两段式提示词自检` | `BSAI_Magi2_PromptCheck` | spec validation only, returns `ok` + report |

The main node returns four outputs: `preview_prompt`, `refiner_prompt`, `caption_json`, `report`.

### 3. Main-node parameters

| Parameter | Default | Notes |
|---|---|---|
| `qwen_model` | — | connect `BSAI_QwenModelLoader.model` (type `BSAI_QWEN_MODEL`) |
| `brief` | Chinese sample | what happens, who, where, how it ends emotionally; a few sentences beat one |
| `mode` | I2V | `I2V 图生视频（官方 i2v 八键）` / `T2V 文生视频（官方 t2v 两层）` |
| `strength` | `Medium 中补（推荐）` | also `Light 轻补`, `Strong 静图唤醒` (wake a still image: fills a timeline and micro-motion from a single frame) |
| `category` | `自动判定` | one of 18 content categories, or let the model decide (drives camera and physics defaults) |
| `duration` | 10.0 s | Preview locks 125 frames = 10 s @ 12.5 fps; changing it only affects wording, not frame count |
| `preview_style` | `[Core concept] 分块（084 模板）` | alternative: single flowing paragraph |
| `preview_max_chars` | 1400 | Preview character ceiling |
| `max_tokens` | 12288 | per-call cap |
| `temperature` | 0.55 | |
| `seed` | 0 | 0 = random; fixed value reproduces |
| `auto_unload` | true | release LLM VRAM right after rendering so Magi-2 can load (mandatory on 24 GB cards) |
| `save_files` | true | writes both prompts + caption.json |
| `output_dir` | empty | empty = `ComfyUI/output/MAGI2_两段式提示词/` |
| `tag` | `shot` | output folder suffix, put the shot number here |
| `image_1..3` (optional) | — | I2V first-frame references; image 1 becomes the primary subject |
| `extra_constraints` (optional) | empty | verbatim constraints (dialogue lines, immutable props) |
| `fix_attempts` (optional) | 1 | automatic retries on invalid JSON (0–3) |

### 4. Install

```
ComfyUI/custom_nodes/BSAI-ComfyUI-Magi2-Prompt/
├── __init__.py
├── nodes.py
├── magi2_prompt_core.py
└── workflows/BSAI_Magi2_两段式_1080p_自动提示词.json
```

- No `pip install` needed: only ComfyUI's own `folder_paths` and the local BSAI node pack are used.
- `BSAI_ComfyUI_Nodes` is required for `BSAI_QwenModelLoader`. Without it the nodes still load, but the one-click node has no model to call.
- Restart ComfyUI; the nodes appear under `BSAI/Magi2`.

### 5. One-click example workflow

`workflows/BSAI_Magi2_两段式_1080p_自动提示词.json`

Derived from the official `BSAI_Magi2_两段式_1080p.json` with four changes:

1. Added node **⓪ 两段式提示词** (id 101) between ① environment check and ② Preview.
2. Wired `preview_prompt → ② Preview.prompt` and `refiner_prompt → ③ Refiner.prompt`.
3. Disconnected the original `CR Text` links and set them to bypass (mode=4), renamed `【手动备用】…`. To write prompts by hand, un-bypass them and remove the new node's links.
4. Enabled the bypassed `BSAI_QwenModelLoader`: backend `llama.cpp (local GGUF)`, model `Huihui-Qwen3.8-27B-abliterated-Q4_K-noMTP.gguf` + `Huihui-Qwen3.8_model-bf16_mmproj.gguf`, `context_length 16384`, `gpu_layers -1`, `enable_thinking false`.

Execution order: ⓪ prompts → ① check → ② Preview → ③ Refiner → ④ save.

**About "auto-filling the two prompt boxes"**: ComfyUI never writes widget values back at runtime, so "auto-fill" means connecting the node's STRING outputs into the prompt input slots. One input slot accepts one link only, which is why the example disconnects the original `CR Text` links.

### 6. Switching backends

- **Low VRAM**: set the loader's `backend` to `BSAI Qwen4 HTTP (Qwen4-35B-A3B @127.0.0.1:8084)`; `strata_manager` starts the engine, prompts cost no local VRAM. Keep `auto_unload` on.
- **Text-only backends** (Flint / Nemotron) cannot see images: I2V reference frames only work with multimodal backends, but a text-only `brief` still produces usable prompts.

### 7. Outputs on disk

```
ComfyUI/output/MAGI2_两段式提示词/<timestamp>_<tag>_i2v/
├── preview_prompt.txt    # for ② Preview
├── refiner_prompt.txt    # for ③ Refiner
├── caption.json          # structured draft; edit it and feed PromptPair
└── report.txt            # strength / category / duration / char counts / self-check
```

### 8. Known limits

- The model occasionally breaks JSON (truncation, trailing commas, full-width quotes). `extract_json` strips ``` fences, does a balanced-bracket scan, then tries "trailing-comma repair" and finally "trailing comma + full-width quotes".
- The full-width-quote repair runs only when the trailing-comma repair also failed, because converting `“”` inside string values would corrupt the JSON.
- The main node uses `IS_CHANGED → nan`, so re-queueing the same graph really re-runs instead of hitting cache.
- The model sometimes omits `core_concept`; the Preview `[Core concept]` block is then empty while the rest renders normally. Make it a hard requirement in the validator if you need it filled.
- `auto_unload` relies on the same `_BSAI_QwenStorage` singleton held by the BSAI pack. The probe only inspects modules whose name contains `BSAI_QwenNodes` / `BSAI_ComfyUI_Nodes`, and guards `hasattr` with `try/except`, so third-party modules with a custom `__getattr__` (e.g. `seedvr2_videoupscaler` raising `ImportError`) cannot break it.

### 9. Verified on this machine (RTX 4090, ComfyUI on :8181)

| Check | Result |
|---|---|
| 27B GGUF + ctx16384, end to end | success in 105.1 s; Preview 1204 chars / Refiner 4166 chars; self-check ERROR=0 WARN=0 |
| VRAM recovery | ~21 GB before → 3.1 GB after; `auto_unload` effective |
| 9B GGUF, in-process | load 55 s, draft 48.3 s |

---

## 许可 / License

Apache-2.0
