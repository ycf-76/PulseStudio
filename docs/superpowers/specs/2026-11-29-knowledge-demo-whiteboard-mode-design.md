# knowledge_demo 白板推演形态（whiteboard mode）设计

日期：2026-11-29
分支：feat/skill-progressive-disclosure
前置：2026-11-28-knowledge-demo-animated-slides-design.md（分页形态，已交付）

## 1. 意图与动机

用户否决分页形态："效果太差了，ppt感太强了，我需要的实时演示的讲解视频"。
分页形态的本质是"整页截图 + 入场动画拼贴"，页与页之间有硬切，观感是 PPT。
目标形态是**实时白板推演**：无"页"概念，讲到哪画到哪，元素随旁白逐笔生长，
镜头在一张大画布上平移推近——近似无边框动画 / 3Blue1Brown 的观感。

用户裁决（已确认）：
- 手绘感取**线条生长**风格，**不要**手型入画（复杂度与素材成本砍半）
- 两种形态**并存**：knowledge_demo 加 `mode` 参数（`slides` 默认 / `whiteboard`），
  后续再清理旧分页代码
- LLM 只输出紧凑 JSON/枚举，禁写任何动画代码（延续铁律）
- Ken Burns 式随机摇摆禁止；镜头是确定性关键帧插值，不是滤镜

## 2. 目标 / 非目标 / 反目标

目标：
- 单画布连续时间轴：一支视频一条时间轴，无翻页、无整页入场
- 镜头叙事：视口在站点间平移/推近，移动绑定旁白句起点（0.6–0.9s ease）
- 线条生长语言：元素逐笔 stroke 生长，重点内容强调色
- 代码实敲站：代码逐行逐字敲出 + 重点行高亮（内置，不走组件兜底）
- 全链复用：TTS 逐句、句时长前缀和、SFX 库、narration 合成、降级链

非目标：
- 不做真手素材、笔迹轨迹同步（明确否决）
- 不做用户上传素材/图片站位（后续版本）
- 不改 slides 形态的现有行为与测试

反目标（出现即失败）：
- 任何"整页一起出现"的入场（PPT 感复发）
- 镜头漂移/随机摇摆（Ken Burns 复发）
- LLM 输出动画代码或自由 HTML（越权复发）
- 音画不同步（句时长驱动链断裂）

## 3. 约束

- 渲染分辨率 landscape 1920×1080 / portrait 1080×1920；画布 2× 视口（3840×2160），
  站点推近约 2.5×
- 帧率 30fps，与层契约 v2 帧序列 image2 fps 一致
- LLM 输出 token 敏感：紧凑 JSON、枚举白名单、站数 ≤6
- 渲染时长预算：3 分钟成片 ≈ 5400 帧，单帧 Playwright evaluate+截图 50–100ms，
  总渲染 5–9 分钟可接受（一次性，非实时）
- 沙箱限制：全量 pytest 卡 Redis 集成测试（预先存在），回归用
  `--ignore=tests/test_crawler_real_integration.py`
- edge-tts ≥7.3.1；`probe_duration` 是 async（已有实证注释）

## 4. 方案取舍（Approaches）

### A. 渲染引擎：逐帧确定性渲染（选定）vs Playwright screencast 实时录制

- **screencast 实时录制**：快（一遍过），但帧时间漂移、丢帧不可控，音画同步
  靠事后对齐，长片必然漂——**否决**。
- **逐帧确定性渲染**（选定）：单 Playwright 页面常驻，JS 暴露 `setFrame(t)`
  纯函数，按 t 计算每个元素的描边进度与镜头位置，逐帧 evaluate+截图，
  image2 30fps 合成。时间轴完全由句时长驱动，帧号即真相，可断点续渲、
  可抽帧验证。同 karaoke `setFrame(si,wi)` 先例，项目内已实证。

推论：**逐帧模式下元素生长不能用 CSS animation**（不可回放任意 t），
全部用 JS 按 t 设置 stroke-dashoffset / opacity / transform 的确定性进度函数。

### B. 镜头实现：页面内 CSS transform（选定）vs ffmpeg crop/zoompan 后期

- ffmpeg zoompan：需要另维护镜头时间轴副本，表达式调试黑洞——否决。
- **页面内 transform**（选定）：大画布 div，JS 按关键帧插值设置
  translate/scale，镜头即所见。关键帧 = 站点框中心 + 适配 zoom，
  插值窗口 = 站点首句起点开始的 0.7s，cubic ease-in-out。

### C. 站点排布：LLM 指定坐标 vs 确定性布局算法（选定）

LLM 只输出站点**序列与内容**；坐标由确定性蛇形网格布局分配（n≤6，
2 行×3 列 / 3 行×2 列按 n 与画幅），站点尺寸按 kind 定（title 小、
concept/flow/code 大）。布局是纯函数可单测。

### D. 形态并存：mode 参数（选定）

`KnowledgeDemoInput.mode: "slides"|"whiteboard"`，默认 `slides` 保持兼容。
whiteboard 走新编排链，slides 链原样保留；旧代码清理是后续独立任务。

## 5. 核心设计

### 5.1 场景图 schema（LLM 输出契约，白名单校验）

```json
{
  "theme": "whiteboard|midnight",
  "stations": [
    {"kind": "title",    "title": "...", "subtitle": "...", "sentences": ["..."]},
    {"kind": "concept",  "title": "...", "nodes": [{"label": "...", "say": 0}],
     "links": [[0,1]], "sentences": ["..."]},
    {"kind": "flow",     "title": "...", "steps": [{"label": "...", "say": 0}], "sentences": ["..."]},
    {"kind": "code",     "title": "...", "language": "python", "lines": ["..."],
     "highlight": [2], "sentences": ["..."]},
    {"kind": "metric",   "title": "...", "value": 98, "unit": "%", "decimals": 0, "sentences": ["..."]},
    {"kind": "summary",  "points": [{"text": "...", "say": 0}], "sentences": ["..."]}
  ]
}
```

- `say`：站内句索引（0 起），元素在该句被讲到的时刻开始生长，缺省 0
- `sentences` 全局顺序拼接即完整讲稿（同 slides 契约）
- 白名单校验：非法 kind/字段剔除，station 数 ≤6，解析失败降级为
  title+summary 两站兜底（同 slides 降级纯要点页先例）
- `highlight`：代码行号数组，强调色高亮

### 5.2 主题

新增 `whiteboard` 主题：暖纸白底（#faf7f0 近似）+ 石墨深笔色 + 橙强调色；
允许复用 midnight（深色白板）。线条色用纯色 token（SVG 渐变描边教训已入库）。

### 5.3 时间轴与镜头（纯函数，重点单测对象）

- 全局句起点：复用 `page_sentence_offsets` 思路，按站展开为全局前缀和
- 站点 i 的镜头关键帧：`start_i` = 该站首句全局起点（站 0 为 t=0，无移动）；
  移动窗 0.7s，`ease(t)` cubic；视口目标 = 站点框中心 + fit zoom
- 元素生长：`progress = clamp((t - t_start) / 0.5)`；描边元素
  `dashoffset = (1-p) * pathLength`；文本/整块元素 opacity+上移 8px
- 代码敲字：行 k 逐字出现，字符速率按该站句时长/总字符数摊派（确定性）

### 5.4 渲染管线（canvas_orchestrator，新服务）

```
LLM 场景图 → 白名单校验 → 确定性布局（蛇形网格）→ 时间轴编译（纯函数：
场景图+句起点 → 每元素 (t_start, kind, params) + 镜头关键帧）
→ Playwright 单页 setFrame(t) 逐帧截图 → image2 30fps → 画布无声视频
```

音频与合成复用现有链：逐句 TTS → 句时长 → 时间轴编译的输入 →
拼接旁白音轨 → 与画布视频合流 → SFX（生长完成 pop / 镜头移动 whoosh，
复用 _SFX_LIBRARY）→ narration 合成（字幕可选，复用 TalkingHeadOverlaySkill
narration_mode 或直接合流，builder 裁决，倾向直接合流减依赖）。

### 5.5 降级链

- LLM 解析失败 → title+summary 两站兜底场景图（不阻断）
- 单句 TTS 失败 → 时长 0 静默并入（同现有）
- 渲染中途异常 → 已渲染帧可用则续，整体失败回退 slides mode 并记 notes
- SFX 文件缺失 → 静默跳过

## 6. 已裁决事项清单（用户确认）

1. 线条生长、无手 —— 用户裁决
2. mode 并存、后续清理 —— 用户裁决
3. 逐帧确定性渲染（非 screencast）—— 本文档裁决（音画同步命门优先）
4. 页面内 transform 镜头（非 ffmpeg zoompan）—— 本文档裁决
5. 确定性蛇形布局（LLM 不出坐标）—— 本文档裁决
6. 代码站内置逐字敲出（不走组件兜底）—— 本文档裁决

## 7. 留给 builder 的决策空间

- narration 合成走 TalkingHeadOverlaySkill 还是直接 ffmpeg 合流（倾向后者）
- 逐帧渲染的并行化（多页并发分段渲染）与断点续渲粒度
- portrait 画幅的网格变体细节
- 测试帧抽查的抽样策略（首/中/尾 + 每站到位帧）

## 8. Builder check 裁决（2026-11-29，reviewer 提问 6 项，均为本设计裁决）

1. **ppt_path × whiteboard**：whiteboard 模式下收到 ppt_path → 记 notes
   （"PPT 导入仅支持 slides 形态"）并回退 slides 链。PPT→白板场景图重建
   是后续独立任务（保真导入的整页图直接违反反目标）。
2. **画布几何**：画布固定 3840×2160（portrait 对应 2160×3840）；站点推近
   zoom = fit 到站点框（实测约 1.5–1.8×），"2.5×"仅是 mock 期期望值，
   以 fit zoom 为准、不强制。
3. **音画对齐基准**：时间轴真相 = probe_duration 句前缀和（同 slides
   实证链），mp3 concat 沿用现有方式；不新增拼接后整体校正步骤。
   ±0.2s 验收即以前缀和为基准抽帧比对。
4. **SFX 策略**：事件上限 12（>库轮换）；规则 = 每站末尾 1 个 pop +
   每次镜头移动 1 个 whoosh；混音在新服务内完成（导入 assets/sfx 与
   量级常量，不反向改 overlay）。
5. **L1/L4 生效**：preset 映射为生长/镜头时长系数（slow 1.5× / fast 0.7×，
   normal 1.0×）；style_hints 经 parse_style_hints 词表映射（"慢一点"→
   生长慢、"快一点"→镜头快），未命中词忽略并记 notes。
6. **代码 highlight 时机**：highlight 行敲到时即用强调色笔触（高亮=笔色），
   不加 per-line say 字段，schema 不扩。

## 9. 验收

- LangChain 主题 whiteboard 模式出片 ≥2 分钟，抽帧验证：无整页入场、
  元素逐笔生长、镜头移动与句起点对齐（±0.2s）、代码逐字敲出
- 既有 slides 模式测试全绿（零回归）
- 新增纯函数单测：布局、时间轴编译、进度函数、schema 校验降级
