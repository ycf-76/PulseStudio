# 知识点动态演示视频 设计文档（B 为主 + 模板组件兜底）

日期：2026-11-28
状态：待审批

## 意图与背景

现有 AI 口播剪辑已具备完整幻灯片管线：`auto_deck` → LLM 生成 slides.json →
Playwright 渲染 PNG → 动画合成（N6 打字机 / N5 分层 / 整页，三级降级）→
xfade 转场链 → 画中画合成（`talking_head_overlay.py`）。层规划是零 LLM 确定性
生成（`deck_orchestrator.py:_slide_layers_plan`），层契约为
`{png, t0, dur, y0}`，入场仅 fade（alpha）+ 滑落（overlay y 表达式）+ pop 三种。

目标：新增"演示 PPT / 动态展示"产出类型——**知识点讲解视频**：画面元素随
讲解逐个演示（流程图逐节点点亮、图表生长、数字滚动、公式分步），配 TTS
讲解音频。默认无真人出镜（全屏动画 + 旁白），画中画口播作为可选增强。

## 目标

1. **层动画类型扩展（B 主路径）**：在现有 fade/slide/pop 基础上新增
   - `wipe-h`：水平揭示（左→右擦出）——折线图渐进、流程推进、时间轴
   - `wipe-v`：垂直揭示（自底向上）——柱状图生长、进度条、堆叠图
   - `count`：数字滚动（起点→终点渐增）——指标演示
   - `step`：公式/流程分步显示（沿用 stagger 入场，仅命名规范化）
2. **结构化内容块**：slides.json 元素支持结构化数据（chart 数据、flow 步骤、
   metric 数值、formula 分步），LLM 只输出紧凑 JSON，渲染完全确定性（零 LLM）
3. **模板组件兜底（A 收缩形态）**：预置 HTML 动画组件库（首批：曲线绘制、
   连接线描边），LLM 只填参数，Playwright screencast 渲染为短 MP4 片段
4. **层输入统一化**：`_build_layers_cmd` 层资产支持 PNG | 帧序列 | MP4 片段
   三种形态（ffmpeg overlay 原生支持视频层输入）
5. **纯动画讲解模式**：新 skill `knowledge_demo`——文案 → 逐句 TTS → 句
   时长驱动页时长与层 t0 → 合成 + 混音（narration + 现有 SFX 库）
6. **音画同步契约**：元素 `say_at` 句索引锚定（该句开始讲到该元素时入场）
7. **闸门复用**：deck 预览（approve/regenerate/retheme）与动画预览闸门不变；
   组件片段在同一预览中呈现
8. **用户自定义动画**：动画生成全参数化——节奏预设、类型映射覆盖、元素级
   参数、自然语言风格意图，四级配置（详见 how-11）；用户不写动画代码
9. **现有 PPT 兼容**：支持用户上传 .pptx / .pdf / 页图片作为演示素材源，
   两级兼容路线（保真模式 / 重排模式，详见 how-12），复用现有
   `deck_images` 直喂入口（talking_head_overlay.py L1579）

## 非目标

- 不做 Manim 级数学动画引擎（LaTeX 分步演示仅做"逐项入场"）
- 不改动现有口播剪辑默认路径（画中画模式行为不变，仅新增分支）
- 不引入新的重度依赖（保持 Playwright + ffmpeg + edge-tts/piper 栈）
- 不做 Web 端实时预览交互（预览沿用现有视频产物闸门）
- 不做 .pptx 静态页的图像切块式元素动画还原（无分层信息，切块是 hack）；
  保真模式动画止步于页级
- 不做 PPT 编辑器/在线协作（兼容处理只做"导入为素材源"）

## 反目标（出现即视为失败）

- LLM 裸写 JS/CSS 动画代码（token 爆炸 + 输出不确定）
- 幻灯片 Ken Burns 呼吸式缓动（用户明确拒绝：晃动、文字看不清）
- 新动画类型失败时静默回退到静态整页且无降级记录（违背降级链精神）

## 约束

- `_build_layers_cmd` 纯函数契约不可破坏：参数 → ffmpeg 命令一一对应，可快照测试
- xfade 转场样式轮换 / 触发翻页 offset 契约不变（层 t0 为页内相对时刻）
- 降级链延伸：新类型失败 → 回退 fade/enter → 回退整页，不阻断出片
- token 成本：规划输出为紧凑 JSON；仅组件参数允许生成非代码文本
- whisper 对 TTS 音频误听率高（10.20 实证）→ 纯动画模式句时间戳来自
  **逐句 TTS 合成时长**，不跑 whisper
- 渲染分辨率：横屏 1920x1080 默认（PPT 演示形态），竖屏可配置（现有
  竖屏管线保留）

## 方案取舍（已选定）

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| A：LLM 生成动画 HTML + screencast | 表现力天花板高 | token 高、输出不确定、音画同步脆弱 | 收缩为"模板组件"，仅兜底 |
| B：扩展 ffmpeg 层类型 | 确定性强、快、便宜、契约现成 | 沿路径描边/曲线绘制做不了 | **主路径** |
| 选定 | B 覆盖逐节点/分步/柱状/数字（约 80% 场景）；仅"曲线渐进绘制"走组件，组件失败降级到 wipe/enter | | |

## 已定的 how（按决定记录）

1. **slides.json schema 向后兼容扩展**：元素可选 `anim` 字段
   （`enter`(默认)/`wipe-h`/`wipe-v`/`count`/`component:<name>`）与结构化
   块（`chart`/`flow`/`metric`/`formula_steps`/`say_at`）。旧版 slides.json
   无新字段 → 行为与现状完全一致
2. **anim 类型决定权（builder 审查 Q4 裁定）**：规划器默认从结构化块类型
   **推断**（chart 折线→wipe-h、chart 柱状→wipe-v、metric→count、
   flow→逐节点 step）；LLM 的 `anim` 字段为可选覆盖提示（仅允许枚举值，
   不写动画逻辑）。LLM 可完全省略 anim → token 最省，反目标边界清晰
3. **chart/flow 渲染技术与粒度（builder 审查 Q1 裁定）**：主题化 SVG 由
   Playwright 渲染（走现有 deck theme 体系，不引入 matplotlib）。粒度
   按用户原话"流程图逐节点点亮"：**节点级分层**——每个节点渲染为独立
   PNG 层（含显式 x/y 锚点），连线/箭头为独立 wipe 层。层契约随之扩展
   `{png, t0, dur, y0}` → `{asset, t0, dur, x, y, type, params}`（x/y
   缺省沿用现旧行为，向后兼容）
4. **count 数字帧渲染（builder 审查 Q2 裁定）**：Pillow 画不出主题渐变字
   → 改用 Playwright 逐值截图渲染帧序列（15-20fps 足够，2s 计数 ≈ 30-40
   帧 ≈ 2-4s 渲染），数字样式与页面其他 emphasis 数字完全一致，保持确定性
   （固定值序列 + 固定 fps）
5. **页-句映射契约（builder 审查 Q3 裁定，音画同步命门）**：LLM 每页输出
   `sentences` 数组（该页旁白句列表，全文顺序拼接即完整讲稿）→ 逐句 TTS
   合成（edge-tts→piper）得到逐句精确时长 → 页时长 = 该页句时长之和，
   页 durations 直接喂 xfade 链。**不跑 whisper**（TTS 音频误听率高，10.20
   实证）。`say_at` = 页内句索引（0-based）
6. **`_build_layers_cmd` 扩展**（纯函数，保持快照可测）：
   - `wipe-h/wipe-v`：crop 表达式动画（`crop=w='iw*min(1,(t-tg)/d)':...`）
     + overlay 锚点表达式，无新输入
   - `count`：层输入为帧目录（复用 N6 image2 输入模式）
   - 视频层：MP4 片段作为层输入（去 `-loop 1`，overlay 直接吃视频流）
   - 层坐标：x/y 锚点接入 overlay x/y 表达式（缺省 0/现 y0 行为）
7. **组件库**：`capabilities/video/services/anim_components/` 首批两个组件
   （折线绘制、连接线描边），参数 schema 固定，Playwright screencast 逐页
   录制 → MP4；失败 → 降级为该元素的 wipe/enter 层
8. **knowledge_demo skill**（`backend/capabilities/video/skills/`）：
   输入 topic/transcript → LLM 大纲 + 分页脚本（结构化块 + 可选 anim）→
   逐句 TTS → 页 durations → 调 `TalkingHeadOverlaySkill` 无视频分支（新增
   `_execute_narration`：跳过画中画合成，slides.mp4 + 音轨 mux）→
   SFX 点缀（复用 `_plan_sfx`）
9. **音画同步**：元素 `say_at` = 页内句索引；页内 t0 = 该句起始 − 页起点；
   越界 clamp 到页末 − dur；无 say_at → 沿用现有 stagger 规则
10. **SFX**：wipe/count 入场配现有 SFX 库（pop/whoosh），音量参数化默认低
11. **用户自定义动画（四级配置体系）**：自定义只到参数/枚举层，不开放代码
    （与"LLM 不写动画逻辑"反目标同源）。优先级从低到高：
    - L1 节奏预设 preset：`slow/normal/fast` → 映射入场 dur、stagger 间隔、
      wipe 速度、count 时长（内置默认值表，参数化在 skill 输入 schema）
    - L2 类型映射 override：用户指令如"柱状图都自底向上生长" → 按块类型
      强制 anim 映射（如 chart-bar→wipe-v），覆盖规划器推断（how-2）
    - L3 元素级参数：anim 块内 `dur`/`t0_offset`/`count_to`/组件参数
      （描边速度、曲线颜色），LLM 或用户编辑 slides.json 时注入
    - L4 会话级自然语言意图：knowledge_demo 输入接受 style hints（如
      "数字滚动慢一点、流程图逐个蹦出来"）→ 意图解析映射到 L1/L2 参数
      （沿用项目意图解析层思路，解析失败 → 静默回退默认值，不阻断）
12. **现有 PPT 兼容（两级路线）**：
    - **保真模式**（默认）：.pptx → LibreOffice headless 转 PDF
      （`soffice --headless --convert-to pdf`）→ PyMuPDF 逐页渲染 PNG →
      `deck_images` 直喂现有管线。动画能力 = 页级（wipe-h/wipe-v/enter +
      xfade 翻页节奏 + 句边界同步），元素级动画不可用（静态页无分层信息，
      不做图像切块拆分的 hack）
    - **重排模式**（可选，`restyle=True`）：python-pptx 解析文本框/图片 →
      映射为 slides.json 结构化块 → 走完整动画管线（元素级动画全开）。
      保真度低于原版排版，产出前经 deck 预览闸门让用户确认
    - 降级链：soffice 未安装/转换失败 → 提示用户直接提供 PDF 或逐页图片
      （`deck_images` 本就支持）；python-pptx 解析失败 → 提示回退保真模式
    - 页-句映射：保真模式下 LLM 按"页数 + 页序 + 页图文本（PyMuPDF 可提取）
      + 讲稿"输出每页 sentences 数组（复用 how-5 契约）；重排模式走 how-5
      原生路径
    - 新增依赖仅两个轻量 pip 包：PyMuPDF、python-pptx；LibreOffice 为可选
      外部依赖（探测 soffice 路径，未装不阻断其他模式）

## 留给 builder

- crop/overlay 表达式边界：短页（e_i < 入场时长）t0 clamp、fps 取整漂移
  （沿用现有 offset 契约注释里的实证结论）
- 组件参数 schema 细节与首批组件的视觉规格（对齐现有 deck theme 体系）
- 测试策略：延续纯函数快照测试（_build_layers_cmd 各 type 的命令快照）+
  端到端小样（1 页 3 元素，伪 TTS 固定时长）
- `_execute_narration` 分支与现有闸门事件的接线细节
- soffice 路径探测（Windows 常见安装位置 + PATH）与转换超时；PyMuPDF
  渲染 DPI（建议 2x 1920x1080 对齐）与字体缺失兜底
- 四级自定义的参数默认值表（L1 preset 数值）与意图解析的映射词表初版
