<p align="center">
  <img src="./assets/readme/hero.svg?v=2" width="760" alt="PulseStudio: AI Content Creation Workbench · Topic Pool Agent Collaboration Multi-Model Access">
</p>

<p align="center">
  <a href="README.md">简体中文</a> | <a href="README.en.md">English</a>
</p>

<p align="center">
  <strong>From a trending topic to a published post</strong><br>
  <sub>AI photo-text · AI video · AI talking-head editing — topic selection, creation, review, publishing, and performance review in one conversation</sub>
</p>

<p align="center">
  <a href="backend/app/agents/registry.py"><img src="https://img.shields.io/badge/Agents-12-0F9D8A?style=flat-square" alt="12 Agents"></a>
  <img src="https://img.shields.io/badge/Models-7%20Providers-F6C344?style=flat-square" alt="7 Model Providers">
  <a href="#-license"><img src="https://img.shields.io/badge/License-Apache_2.0-2EA44F?style=flat-square" alt="License: Apache 2.0"></a>
  <a href="https://github.com/ycf-76?tab=packages"><img src="https://img.shields.io/badge/Docker-GHCR-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Vue-3.x-42B883?style=flat-square&logo=vue.js&logoColor=white" alt="Vue 3">
</p>

## 🎬 30 seconds, see it work

<p align="center">
  <video src="https://github.com/user-attachments/assets/b364e1fd-28c3-41f5-8c7e-34a38ad5a445" controls muted width="100%"></video>
</p>

## ✨ Why PulseStudio

- 🔗 **One conversation across the whole pipeline** — trend search, topic selection, copywriting, visuals, compliance review, publishing. No juggling 5+ tools.
- 🧠 **Topic-pool driven, not one-shot generation** — continuous multi-platform trend monitoring with SimHash dedup + LLM value scoring. Good topics become managed inventory, not chat history.
- 🚦 **Reviews are real gates, not formalities** — independent audit + human final review before publishing + dedicated visual compliance checks. Risky content never reaches the publishing stage.
- 🎞️ **One sentence in, a finished video out** — give it a topic, and the agent writes the script, splits shots, generates visuals, narrates, subtitles, and composites the final cut.
- 💰 **BYOK, cost under your control** — DeepSeek / Qwen / OpenAI / Claude / Gemini / Moonshot / GLM, switchable in the frontend, with per-agent key overrides.

## 🖥️ What it looks like

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>🔥 Trending Topic Pool</strong>

      <sub>Multi-platform trend aggregation, deduplication, and value scoring with water-level inventory management.</sub>

      <img src="assets/readme/features/pool.png" width="100%" alt="Trending Topic Pool">
    </td>
    <td width="50%" valign="top">
      <strong>🎬 Collection & Creation</strong>

      <sub>Collect viral notes, parse their copy into cards, and preview the rendered result in real time.</sub>

      <img src="assets/readme/features/collect.png" width="100%" alt="Collection & Creation workbench">
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>💬 Primary Conversational Agent</strong>

      <sub>Topic selection, creation, review, and publishing in one conversation, with sub-agent execution visible end to end.</sub>

      <img src="assets/readme/features/chat.png" width="100%" alt="Primary conversational agent">
    </td>
    <td width="50%" valign="top">
      <strong>🎞️ AI Talking-Head Editing</strong>

      <sub>Overlays and effects layered on the original full-frame footage, with direct export.</sub>

      <img src="assets/readme/features/clip.png" width="100%" alt="AI talking-head editing">
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>📚 My Library</strong>

      <sub>Photo-text, video, and audio works managed in one place, archived in one click.</sub>

      <img src="assets/readme/features/library.png" width="100%" alt="My Library">
    </td>
    <td width="50%" valign="top">
      <strong>🚦 Publishing Management</strong>

      <sub>Multi-platform publishing channels, three review gates plus human confirmation.</sub>

      <img src="assets/readme/features/publish.png" width="100%" alt="Publishing management">
    </td>
  </tr>
</table>

## 🚀 Quick Start

Requirements: Windows 10/11, macOS, or Linux; Python 3.10+ ([uv](https://docs.astral.sh/uv/) recommended); Node.js 18+ (pnpm recommended). Defaults to SQLite with auto-migration on startup — zero configuration.

### Option 1: One-command Docker start (recommended)

```bash
git clone https://github.com/ycf-76/PulseStudio.git
cd PulseStudio

docker compose up -d          # first run builds images, afterwards it starts instantly
# Open http://localhost:8080 · API docs at http://localhost:8080/docs
# Data persists in ./docker-data/ (db / uploads / outputs)
# Model keys go in backend.environment of docker-compose.yml
```

### Option 2: Local development

```bash
git clone https://github.com/ycf-76/PulseStudio.git
cd PulseStudio

# Start the backend
cd backend
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
# Edit .env — at minimum set DEEPSEEK_API_KEY
pip install -e .              # or uv sync
python start_server.py        # http://localhost:8000 · API docs at /docs

# Start the frontend (new terminal)
cd frontend
pnpm install                  # or npm install
pnpm dev                      # http://localhost:5173
```

Video and speech-transcription capabilities need optional dependencies: `pip install -e ".[media]"`. For production, switch to MySQL / PostgreSQL via `DATABASE_URL`.

> 📌 **Usage notes**
> - **Be cautious about fully automated publishing to Xiaohongshu (RED)**: platforms may detect automation, risking rate limits or account flags. PulseStudio enables a human confirmation gate (`final_review`) before publishing by default — we recommend keeping it on.
> - **Bring your own keys (BYOK)**: a single DeepSeek API key unlocks the entire core pipeline; missing providers fail with clear messages instead of silent errors.
> - **The web frontend is the recommended experience**: conversations, topic pool, analytics dashboard, and publishing management. The backend also exposes REST APIs and an MCP Server for standalone integration.

## 🎬 AI video & voiceover editing: one sentence in, a finished video out

Video is the heaviest creation pipeline in PulseStudio. Give it one topic, and the main agent orchestrates the whole production chain — script, storyboard, visuals, narration, subtitles, compositing — with live progress at every step:

```mermaid
flowchart LR
    A["You give a topic"] --> B["LLM writes the voiceover script<br/>hook + shots + timing + camera"]
    B --> C{"Confirmation gate"}
    C -- Draft pushed to the work panel<br/>edit copy/visuals/duration per shot --> D["Per-shot AI images"]
    D --> E["TTS narration<br/>edge-tts online / piper offline fallback"]
    E --> F["ffmpeg compositing<br/>9:16 vertical / 16:9 landscape"]
    F --> G["Overlay enhancement<br/>word-level dynamic subtitles · icons · card animations"]
    G --> H["Final cut archived to My Workspace<br/>ready to preview"]
```

Four design choices worth knowing (all from the code, not marketing copy):

- **See the storyboard before spending money**: the first call only produces an editable shot draft, pushed live to the work panel. Paid image-gen and TTS only run after your per-shot confirmation.
- **Missing parts never break the film**: no image API key? Solid-color placeholders still produce a video. edge-tts unreachable? Automatic fallback to piper for fully local narration. Overlay enhancement failing? You get the original cut back.
- **Word-level subtitles without whisper**: the overlay builds a word-level timeline straight from the script text (jieba tokenization + per-shot scaling), eliminating mishearings of synthetic audio — in real runs, "90% of people" was once transcribed as "ninety lifetimes of people"; fixed at the source.
- **Two complementary video routes**: voiceover editing (per-shot images + narration + compositing, cost-controllable) and text2video / image2video (single-clip generation via Wanxiang / Kling / Volcano Ark) by need; existing videos can be transcribed at any time.

## 🧭 The full content operations loop

1. **Discover** — multi-platform trend monitoring every 10 minutes, SimHash dedup + LLM value scoring, settled into the topic pool.
2. **Plan** — viral-note search and arbitrary link collection, Qwen-VL analysis of viral patterns and competitors, turning trends into concrete angles.
3. **Create** — photo-text cards (copy → AI images → DSL rendering) · AI video (Wanxiang / Kling / Volcano Ark) · voiceover editing (script → storyboard → narration → final cut).
4. **Review** — visual compliance checks, content compliance audit, human final review — three gates.
5. **Publish & review** — semi-auto publishing to 8 creator platforms, performance data flowing back to the dashboard, T+7 re-collection calibrating topic-scoring weights — closing the loop back to step 1.

## 🖼️ Real outputs

<p align="center">
  <img src="assets/readme/showcase/real-1.jpg?v=3" width="31%" alt="Photo-text card: five prerequisites for running LLMs locally (geek terminal style)">
  &nbsp;
  <img src="assets/readme/showcase/real-2.jpg?v=3" width="31%" alt="Photo-text card: a week of commuter outfit formulas (dopamine bright style)">
  &nbsp;
  <img src="assets/readme/showcase/real-3.jpg?v=3" width="31%" alt="Photo-text card: a pour-over coffee shop in the alley (journal sticker style)">
</p>
<p align="center">
  <img src="assets/readme/showcase/real-4.jpg?v=3" width="31%" alt="Photo-text card: where the money of solo dwellers goes (luxe noir style)">
  &nbsp;
  <img src="assets/readme/showcase/real-5.jpg?v=3" width="31%" alt="Photo-text card: affect or effect (cream soft style)">
  &nbsp;
  <img src="assets/readme/showcase/real-6.jpg?v=3" width="31%" alt="Photo-text card: discipline is not willpower (Swiss minimal style)">
</p>
<p align="center"><sub>Photo-text cards · actual output of the card engine — six scenarios × six visual themes · 🎨 More generated examples: <a href="assets/showcase-local">illustration series</a></sub></p>

## 🏗️ Architecture

<p align="center">
  <img src="./assets/readme/architecture.svg" width="100%" alt="PulseStudio five-layer architecture: frontend, gateway, orchestration, capabilities, data — with the trending-topic pool feeding the orchestration layer">
</p>

<details>
<summary><strong>🧰 What's already built</strong> (click to expand)</summary>

| Capability | Implemented features |
| --- | --- |
| **Discovery & planning** | Multi-platform trend monitoring (Scrapling stealth crawlers: Xiaohongshu / Douyin / Bilibili), SimHash dedup, LLM value scoring, topic inventory management, viral-note search & collection, viral-pattern analysis, competitor comparison, topic direction generation |
| **Text & visuals** | Xiaohongshu copy (title / body / hashtags), photo-text card DSL rendering pipeline, Tongyi Wanxiang image generation, Qwen-VL visual analysis, visual compliance checks |
| **Publishing & integrations** | Publishing adapters with confirmation gates, Xiaohongshu MCP channel, Playwright browser automation (domain whitelist), Feishu Bot / OAuth / Bitable, WeChat iLink Bot, external MCP Server |
| **Data & operations** | Platform account binding, post-performance collection, analytics dashboard, multi-day scheduled publishing plans, user feedback loop |
| **Engineering foundation** | 12 built-in agents + 10 ops-team roles, skill whitelists, retry / circuit-breaking / degradation / model failover, LangSmith tracing, zero-config SQLite startup (MySQL / PostgreSQL optional), native Windows execution sandbox (Low integrity token + mandatory integrity labels + Job Object) |

</details>

<details>
<summary><strong>🤖 Built-in agents</strong> (click to expand)</summary>

| Agent | Responsibility |
| --- | --- |
| `chat_agent` | Primary conversational entry point — the "content operations partner" that coordinates all sub-agents |
| `search` | Viral search: trends, hot topics, viral notes, and general web collection |
| `analyze` | Viral analysis: pattern insights, topic directions, competitor comparison |
| `copywrite` | Copywriting: titles, body text, hashtags |
| `image_plan` | Image planning: card visual schemes |
| `image_gen` | Image generation: AI image schemes |
| `image_review` | Image review: visual compliance checks |
| `audit` | Compliance audit: independent, unbiased content review |
| `final_review` | Final review: last gate before publishing (human confirmation gate) |
| `publish` | Publishing: platform publishing adapters |
| `explore` | Deep research: the full search → analysis → copywriting pipeline |

Plus 10 ops-team roles (persona + skill whitelist), defined in [registry.py](backend/app/agents/registry.py).

</details>

<details>
<summary><strong>⚙️ Configuration reference</strong> (click to expand)</summary>

Full configuration in [backend/.env.example](backend/.env.example). Core entries:

| Variable | Purpose | Required |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | Default model for the primary agent and sub-agents | Required |
| `DASHSCOPE_API_KEY` | Qwen-VL visual analysis + Tongyi Wanxiang image generation | On demand |
| `XHS_MCP_PLUGIN_URL` / `XHS_MCP_LOCAL_CMD` | Xiaohongshu MCP publishing channel | On demand |
| `TAVILY_API_KEY` and other content sources | Tavily / Serper / YouTube / Brave / Reddit | On demand |
| `OPENAI_API_KEY` etc. | Multi-provider chat models (frontend switcher) | On demand |
| `LANGCHAIN_API_KEY` | LangSmith tracing | Optional |
| `REDIS_URL` | Distributed cache (falls back to in-memory) | Optional |
| `SMTP_*` | Email verification codes (dev mode prints to logs) | Optional |

</details>

<details>
<summary><strong>🗂️ Project structure & docs</strong> (click to expand)</summary>

```text
├── frontend/         # Vue 3 + Vite + Pinia + Tailwind web workbench
├── backend/
│   ├── app/          # FastAPI application: agents / pool_monitor / routers & services
│   ├── capabilities/ # Capability layer (topic pool, capability services)
│   ├── skills/       # Agent-executable skills
│   ├── alembic/      # Database migrations
│   └── start_server.py
├── docs/             # Design documents (Chinese)
└── assets/readme/    # README visual assets
```

- [Agent team design](docs/agent-team-design.md)
- [Kernel-capability layered architecture](docs/内核-能力分层架构方案.md) (Chinese)
- [ROADMAP v2 desktop](docs/ROADMAP_v2_desktop.md) (Chinese)

</details>

## 🤝 Contributing & community

All forms of contribution are welcome:

- 🐛 Open an [Issue](https://github.com/ycf-76/PulseStudio/issues) for bugs or feature ideas
- 🔧 Submit a PR (design docs live in [docs](docs); align on the design before changing code)
- ⭐ If you find this useful, a Star is the best support

## 🙌 Acknowledgements

The agent architecture and product design of PulseStudio are originally developed by this team. The Skills organization of [ZJU-REAL/Easel](https://github.com/ZJU-REAL/Easel) (Apache 2.0) served as a reference — thanks to the ZJU REAL Lab and PKU OpenDCAI Lab for their open-source work.

## 📄 License

Licensed under the [Apache License 2.0](LICENSE).
