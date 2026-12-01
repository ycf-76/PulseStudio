<p align="center">
  <img src="./assets/readme/hero.svg?v=2" width="760" alt="PulseStudio: AI Content Creation Workbench · Topic Pool Agent Collaboration Multi-Model Access">
</p>

<p align="center">
  <a href="README.md">简体中文</a> | <a href="README.en.md">English</a>
</p>

<p align="center">
  <strong>从一个热点，到一条发布</strong><br>
  <sub>AI 图文 · AI 视频 · AI 口播剪辑 —— 选题、创作、审核、发布与复盘，一条对话贯穿全流程</sub>
</p>

<p align="center">
  <a href="backend/app/agents/registry.py"><img src="https://img.shields.io/badge/Agents-12-0F9D8A?style=flat-square" alt="12 Agents"></a>
  <img src="https://img.shields.io/badge/Models-7%20Providers-F6C344?style=flat-square" alt="7 Model Providers">
  <a href="#-license"><img src="https://img.shields.io/badge/License-Apache_2.0-2EA44F?style=flat-square" alt="License: Apache 2.0"></a>
  <a href="https://github.com/ycf-76?tab=packages"><img src="https://img.shields.io/badge/Docker-GHCR-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Vue-3.x-42B883?style=flat-square&logo=vue.js&logoColor=white" alt="Vue 3">
</p>

## 🎬 30 秒，看它怎么工作

<p align="center">
  <video src="https://github.com/user-attachments/assets/b364e1fd-28c3-41f5-8c7e-34a38ad5a445" controls muted width="100%"></video>
</p>

## ✨ 为什么是 PulseStudio

- 🔗 **一条对话贯穿全链路** —— 搜热点、评选题、写文案、做配图、审合规、发平台，不在 5+ 个工具间来回切换。
- 🧠 **选题池驱动，不做一次性生成** —— 多平台热点持续监控，SimHash 去重 + LLM 价值评分，好选题进库存，不会聊完就丢。
- 🚦 **审核是真闸门，不是形式** —— 独立审核 + 发布前人工终审 + 配图合规检查，风险内容到不了发布环节。
- 🎞️ **一句话出成片** —— 你说一个主题，Agent 写脚本、拆分镜、生画面、配音、加字幕、合成，一条对话交付成片。
- 💰 **BYOK，成本自己掌控** —— DeepSeek / Qwen / OpenAI / Claude / Gemini / Moonshot / GLM，前端切换即用，默认 Key 与子 Agent 可分别指定。

## 🖥️ 看它长什么样

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>🔥 热点选题池</strong>

      <sub>多平台热点聚合、去重与价值评分，按水位管理选题库存。</sub>

      <img src="assets/readme/features/pool.png" width="100%" alt="热点选题池">
    </td>
    <td width="50%" valign="top">
      <strong>🎬 采集与创作</strong>

      <sub>爆款笔记采集入库，卡片化解析原文案，手机端实时预览成图效果。</sub>

      <img src="assets/readme/features/collect.png" width="100%" alt="采集与创作工作台">
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>💬 主对话智能体</strong>

      <sub>一条对话完成选题、创作、审核与发布，子 Agent 执行透明可见。</sub>

      <img src="assets/readme/features/chat.png" width="100%" alt="主对话智能体">
    </td>
    <td width="50%" valign="top">
      <strong>🎞️ AI 口播剪辑</strong>

      <sub>在原片全屏基础上叠加素材与特效，成片可直接导出。</sub>

      <img src="assets/readme/features/clip.png" width="100%" alt="AI 口播剪辑">
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>📚 我的空间</strong>

      <sub>图文 / 视频 / 音频作品统一管理，一键归档。</sub>

      <img src="assets/readme/features/library.png" width="100%" alt="我的空间作品库">
    </td>
    <td width="50%" valign="top">
      <strong>🚦 发布管理</strong>

      <sub>多平台发布通道，三级审核闸门 + 人工确认。</sub>

      <img src="assets/readme/features/publish.png" width="100%" alt="发布管理">
    </td>
  </tr>
</table>

## 🚀 快速开始

环境要求：Windows 10/11、macOS 或 Linux，Python 3.10+（推荐 [uv](https://docs.astral.sh/uv/)），Node.js 18+（推荐 pnpm）。默认 SQLite，启动自动建表，零配置运行。

### 方式一：Docker 一键启动（推荐）

```bash
git clone https://github.com/ycf-76/PulseStudio.git
cd PulseStudio

docker compose up -d          # 首次会构建镜像，之后秒起
# 打开 http://localhost:8080 · API 文档 http://localhost:8080/docs
# 数据持久化在 ./docker-data/（db / uploads / outputs）
# 模型 Key 在 docker-compose.yml 的 backend.environment 里配置
```

### 方式二：本地开发

```bash
git clone https://github.com/ycf-76/PulseStudio.git
cd PulseStudio

# 启动后端
cd backend
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
# 编辑 .env，至少填写 DEEPSEEK_API_KEY
pip install -e .              # 或 uv sync
python start_server.py        # http://localhost:8000 · API 文档 /docs

# 启动前端（新开终端）
cd frontend
pnpm install                  # 或 npm install
pnpm dev                      # http://localhost:5173
```

视频与语音转写等能力需要额外安装可选依赖：`pip install -e ".[media]"`；生产环境可通过 `DATABASE_URL` 切换 MySQL / PostgreSQL。

> 📌 **使用提示**
> - **谨慎自动发布到小红书**：平台可能检测自动化操作，存在限流或风控风险。PulseStudio 默认开启发布前人工确认闸门（`final_review`），建议保持开启。
> - **模型 Key 自备（BYOK）**：一个 DeepSeek API Key 即可启动全部核心链路；未配置的厂商会给出明确提示而不是静默失败。
> - **推荐使用 Web 前端**：会话、选题池、数据看板与发布管理的完整体验；后端同时提供 REST API 与 MCP Server，可独立集成。

## 🎬 AI 视频 · 口播剪辑：一句话主题，一条对话出成片

视频是 PulseStudio 最重的一条创作链路。你说一个主题，主对话智能体自动编排整条制作链——写脚本、拆分镜、生画面、配音、加字幕、合成——每一步进度实时推送前端：

```mermaid
flowchart LR
    A["你说一个主题"] --> B["LLM 写口播脚本<br/>hook + 分镜 + 时长 + 运镜"]
    B --> C{"确认闸门"}
    C -- 草稿推送作品面板<br/>逐镜可改文案/画面/时长 --> D["逐镜 AI 生图"]
    D --> E["TTS 配音<br/>edge-tts 在线 / piper 离线兜底"]
    E --> F["ffmpeg 合成<br/>9:16 竖屏 / 16:9 横屏"]
    F --> G["叠加增强<br/>词级动态字幕 · 图标 · 卡片动画"]
    G --> H["成片归档我的空间<br/>可直接预览"]
```

四个值得说的设计（全部来自代码，不是宣传话术）：

- **先看分镜再花钱**：第一次调用只生成分镜草稿，实时推送到作品面板；你逐镜确认后才触发付费的生图与 TTS——不浪费一分 API 钱。
- **零件可缺，绝不白屏**：没配图像 key 就用纯色占位照样出片；edge-tts 断网自动切 piper 本地离线配音；叠加增强失败自动降级返回原成片。
- **词级字幕不走 whisper**：直接用脚本原文构造词级时间轴（jieba 分词 + 按镜时长缩放），根除合成音频误听——实测曾把「90% 的人」听成「九十辈子的人」，现已从源头修复。
- **两条视频路线互补**：口播剪辑（逐镜生图 + 配音 + 合成，成本可控）与 text2video / image2video（万相 / 可灵 / 火山方舟单镜头直出）按需选择；现有视频还能随时转写，反向提取口播稿与字幕。

## 🧭 内容运营全链路

1. **发现** —— 多平台热点每 10 分钟一轮监控，SimHash 去重 + LLM 价值评分，沉淀进选题池。
2. **策划** —— 爆款搜索与任意链接采集，Qwen-VL 分析爆款规律与竞品，把热点变成有切入角度的选题。
3. **创作** —— 图文卡片（文案 → AI 生图 → DSL 渲染）· AI 视频（万相 / 可灵 / 火山方舟）· 口播剪辑（脚本 → 分镜 → 配音 → 成片）。
4. **审核** —— 配图合规检查、内容合规审核、发布前人工终审，三级闸门。
5. **发布与复盘** —— 8 个创作者平台半自动发布，作品数据自动回流看板，T+7 回采真实表现校准选题评分，闭环回到第 1 步。

## 🖼️ 真实产物

<p align="center">
  <img src="assets/readme/showcase/real-1.jpg?v=3" width="31%" alt="图文卡片：本地跑大模型的五个前提（极客终端风）">
  &nbsp;
  <img src="assets/readme/showcase/real-2.jpg?v=3" width="31%" alt="图文卡片：一周通勤穿搭公式（多巴胺亮色风）">
  &nbsp;
  <img src="assets/readme/showcase/real-3.jpg?v=3" width="31%" alt="图文卡片：巷子里的手冲小店（手账贴纸风）">
</p>
<p align="center">
  <img src="assets/readme/showcase/real-4.jpg?v=3" width="31%" alt="图文卡片：独居消费报告（高奢黑金风）">
  &nbsp;
  <img src="assets/readme/showcase/real-5.jpg?v=3" width="31%" alt="图文卡片：affect 还是 effect（奶油温柔风）">
  &nbsp;
  <img src="assets/readme/showcase/real-6.jpg?v=3" width="31%" alt="图文卡片：自律不是靠意志力（瑞士极简风）">
</p>
<p align="center"><sub>图文卡片 · 卡片引擎实际渲染输出，六个使用场景 × 六套视觉主题 · 🎨 更多生成案例见 <a href="assets/showcase-local">插画系列</a></sub></p>

## 🏗️ 系统架构

<p align="center">
  <img src="./assets/readme/architecture.svg" width="100%" alt="PulseStudio 五层架构：前端层、网关层、编排层、能力层、数据层，热点选题池旁路接入编排层">
</p>

<details>
<summary><strong>🧰 已落地的能力</strong>（点击展开）</summary>

| 能力层 | 已实现功能 |
| --- | --- |
| **发现与策划** | 多平台热点监控（Scrapling 隐身爬虫：小红书 / 抖音 / B站）、SimHash 去重、LLM 价值评分、选题水位管理、爆款搜索与采集、爆款规律分析、竞品对比、选题方向生成 |
| **文字与视觉** | 小红书文案（标题 / 正文 / 标签）、图文卡片 DSL 渲染链路、通义万相 AI 生图、Qwen-VL 配图视觉分析、配图合规检查 |
| **发布与集成** | 发布适配器与确认闸门、小红书 MCP 通道、Playwright 浏览器自动化（域名白名单）、飞书 Bot / OAuth / 多维表格、微信 iLink Bot、对外 MCP Server |
| **数据与运营** | 平台账号绑定、作品数据回收、数据看板、多日定时发布计划、用户反馈闭环 |
| **工程化底座** | 12 个内置智能体 + 10 个运营团队角色、技能白名单、重试 / 熔断 / 降级 / 模型切换、LangSmith 全链路追踪、SQLite 零配置启动（可切 MySQL / PostgreSQL）、Windows 原生执行沙箱（Low 完整性令牌 + 强制完整性标签 + Job Object） |

</details>

<details>
<summary><strong>🤖 内置智能体</strong>（点击展开）</summary>

| Agent | 职责 |
| --- | --- |
| `chat_agent` | 主对话入口「内容运营搭档」，协调所有子 Agent |
| `search` | 爆款搜索：热点、趋势、爆款笔记与任意网页采集 |
| `analyze` | 爆款分析：规律洞察、选题方向、竞品对比 |
| `copywrite` | 文案创作：标题、正文、标签 |
| `image_plan` | 图片规划：卡片配图方案 |
| `image_gen` | 图片生成：AI 生图方案 |
| `image_review` | 图片审核：配图合规检查 |
| `audit` | 合规审核：独立无偏见的内容审核视角 |
| `final_review` | 终审确认：发布前最终把关（人工确认闸门） |
| `publish` | 发布：对接平台发布适配器 |
| `explore` | 探索研究：搜索 + 分析 + 文案的全链路深度研究 |

另有 10 个运营团队角色（persona + 技能白名单），定义见 [registry.py](backend/app/agents/registry.py)。

</details>

<details>
<summary><strong>⚙️ 配置速查</strong>（点击展开）</summary>

完整配置见 [backend/.env.example](backend/.env.example)，核心项：

| 变量 | 说明 | 必需性 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 主对话与子 Agent 默认模型 | 必填 |
| `DASHSCOPE_API_KEY` | Qwen-VL 视觉分析 + 通义万相生图 | 按需 |
| `XHS_MCP_PLUGIN_URL` / `XHS_MCP_LOCAL_CMD` | 小红书 MCP 发布通道 | 按需 |
| `TAVILY_API_KEY` 等内容源 Key | Tavily / Serper / YouTube / Brave / Reddit | 按需 |
| `OPENAI_API_KEY` 等 | 多厂商对话模型（前端切换器） | 按需 |
| `LANGCHAIN_API_KEY` | LangSmith 运行追踪 | 可选 |
| `REDIS_URL` | 分布式缓存（缺省降级为内存缓存） | 可选 |
| `SMTP_*` | 邮箱验证码（缺省开发模式打印到日志） | 可选 |

</details>

<details>
<summary><strong>🗂️ 目录结构与文档</strong>（点击展开）</summary>

```text
├── frontend/         # Vue 3 + Vite + Pinia + Tailwind 前端工作台
├── backend/
│   ├── app/          # FastAPI 应用：agents / pool_monitor / 路由与服务
│   ├── capabilities/ # 能力层（热点池、能力服务等）
│   ├── skills/       # 智能体可执行技能
│   ├── alembic/      # 数据库迁移
│   └── start_server.py
├── docs/             # 设计文档与方案
└── assets/readme/    # README 视觉资产
```

- [智能体团队设计](docs/agent-team-design.md)
- [内核能力分层架构方案](docs/内核-能力分层架构方案.md)
- [ROADMAP v2 桌面端](docs/ROADMAP_v2_desktop.md)

</details>

## 🤝 贡献与社区

欢迎一切形式的参与：

- 🐛 提交 [Issue](https://github.com/ycf-76/PulseStudio/issues) 反馈 Bug 或建议功能
- 🔧 直接提交 PR（设计文档在 [docs](docs) 目录，改代码前先对齐设计）
- ⭐ 觉得有用的话，点个 Star 就是最大的支持

## 🙌 致谢

项目的智能体架构与产品设计均为自主研发。[ZJU-REAL/Easel](https://github.com/ZJU-REAL/Easel)（Apache 2.0）的 Skills 组织方式为我们提供了参考，在此感谢浙大 REAL Lab 与北大 OpenDCAI Lab 的开源工作。

## 📄 License

本项目基于 [Apache License 2.0](LICENSE) 协议开源。
