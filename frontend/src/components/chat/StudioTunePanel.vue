<script setup lang="ts">
/**
 * StudioTunePanel：AI 口播视频「微调编辑」右侧抽屉（计划 Task 10，设计 G4/G5/G6）。
 * 零 LLM——全部操作走 Task 8 编辑 API（GET/PATCH/POST），token 成本为零：
 * - 上：预览播放器（当前 beat 片段，?v= 防缓存；@ended 自动跳下一个有片段的 beat）
 * - 中：beat 横条（缩略图/占位格，点击跳转；↑↓ 调 POST /order 改导出顺序）
 * - 下：属性面板（字幕失焦 PATCH /speech；params 动态表单；「应用并重渲本段」
 *   = PATCH 保存 → POST /render → 轮询 jobs → 刷新片段）
 * - 底部：「打开场景实时预览」（POST /preview start，改参数刷新页面即生效，零渲染；
 *   关面板自动 stop）；「导出成片」（POST /export 带 session_id，成片经
 *   media_artifact_ready 回写主聊天流）。
 * 抽屉形态复用 SideSessionPanel（absolute 右上固定面板 + @close）。
 */
import { ref, reactive, computed, watch, nextTick, onUnmounted } from 'vue'
import { X } from 'lucide-vue-next'
import { authFetch } from '@/api/client'
import { useStudioTune, closeTune } from './useStudioTune'

const tune = useStudioTune()

// ── 项目态 ──────────────────────────────────
const loading = ref(false)
const unsupported = ref(false) // GET 404：旧项目无编辑 API 数据，面板降级提示
const error = ref('')
const notice = ref('')
const tl = ref<any>(null)
const beats = ref<any[]>([])
const assets = ref<string[]>([])
const curId = ref('')
/** 片段防缓存版本号：每次刷新项目自增，重渲后 src 变化触发 <video> 重载 */
const renderTick = ref(0)
const rendering = ref(false)
const exporting = ref(false)
let previewStarted = false

const API_BASE = '/api/studio/projects'

async function _req(method: string, path: string, body?: any): Promise<any> {
  const res = await authFetch(`${API_BASE}/${tune.filmId}${path}`, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (res.status === 404) throw new Error('项目不存在')
  if (!res.ok) {
    let detail = `请求失败（${res.status}）`
    try {
      const data = await res.json()
      detail = data?.detail?.message || data?.detail || detail
    } catch { /* 保留默认文案 */ }
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
  }
  return res.json()
}

async function load() {
  if (!tune.filmId) return
  loading.value = true
  error.value = ''
  try {
    const res = await authFetch(`${API_BASE}/${tune.filmId}`)
    if (res.status === 404) {
      unsupported.value = true
      return
    }
    if (!res.ok) throw new Error(`加载项目失败（${res.status}）`)
    const data = await res.json()
    tl.value = data.timeline
    beats.value = data.beats || []
    assets.value = data.assets || []
    unsupported.value = false
    renderTick.value++
    if (!curId.value || !beats.value.some(b => b.id === curId.value)) {
      curId.value = orderedEntries.value[0]?.id || ''
    }
  } catch (e: any) {
    error.value = e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

watch(
  () => [tune.open, tune.filmId] as const,
  ([open, filmId]) => {
    if (open && filmId) {
      curId.value = ''
      unsupported.value = false
      load()
    }
  },
  { immediate: true },
)

// ── 导出顺序与 beat 横条 ────────────────────
// order = 顶层 order 字段（纯导出顺序），未落盘时按 beats 数组序兜底
function currentOrder(): string[] {
  const ids = beats.value.map(b => b.id)
  const ord = ((tl.value?.order as string[]) || []).filter(id => ids.includes(id))
  for (const id of ids) if (!ord.includes(id)) ord.push(id)
  return ord
}

const orderedEntries = computed(() =>
  currentOrder().map(id => beats.value.find(b => b.id === id)).filter(Boolean),
)

const curEntry = computed(() => beats.value.find(b => b.id === curId.value))
const curTlBeat = computed(() => (tl.value?.beats || []).find((b: any) => b.id === curId.value))

const fragmentSrc = computed(() => {
  const u = curEntry.value?.fragment_url
  return u ? `${u}?v=${renderTick.value}` : ''
})

async function moveBeat(idx: number, dir: -1 | 1) {
  const ord = currentOrder()
  // ↑↓ 绑在 orderedEntries（导出顺序）上，必须按它取 beat id——
  // 用 beats 数组下标会在 order 与数组序不一致后移错格
  const id = orderedEntries.value[idx]?.id
  if (!id) return
  const i = ord.indexOf(id)
  const j = i + dir
  if (i < 0 || j < 0 || j >= ord.length) return
  ;[ord[i], ord[j]] = [ord[j], ord[i]]
  try {
    await _req('POST', '/order', { order: ord })
    if (tl.value) tl.value.order = ord
  } catch (e: any) {
    error.value = e?.message || '排序失败'
  }
}

// ── 预览播放器：@ended 自动跳下一个有片段的 beat（循环） ──
const videoRef = ref<HTMLVideoElement | null>(null)

async function onEnded() {
  const list = orderedEntries.value
  if (!list.length) return
  const start = list.findIndex(b => b.id === curId.value)
  for (let k = 1; k <= list.length; k++) {
    const nb = list[(start + k) % list.length]
    if (nb?.fragment_url) {
      curId.value = nb.id
      break
    }
  }
  await nextTick()
  try {
    videoRef.value?.play?.()
  } catch { /* jsdom / 自动播放策略下静默 */ }
}

// ── 字幕：与当前 beat 时间窗重叠的 speech 段，失焦保存 ──
const speechSegs = computed(() => {
  const b = curTlBeat.value
  if (!b) return []
  const out: { index: number; text: string; start: number; end: number }[] = []
  ;(tl.value?.speech || []).forEach((s: any, i: number) => {
    if (
      typeof s?.start === 'number' && typeof s?.end === 'number' &&
      s.start < b.t_end && s.end > b.t_start
    ) {
      out.push({ index: i, text: String(s.text ?? ''), start: s.start, end: s.end })
    }
  })
  return out
})

async function saveSpeech(seg: { index: number; text: string }) {
  const original = tl.value?.speech?.[seg.index]?.text
  if (original === seg.text) return
  try {
    await _req('PATCH', '/speech', { index: seg.index, text: seg.text })
    if (tl.value?.speech?.[seg.index]) tl.value.speech[seg.index].text = seg.text
    notice.value = '字幕已保存，重渲本段后生效'
  } catch (e: any) {
    error.value = e?.message || '字幕保存失败'
  }
}

// ── 参数动态表单：顶层 params + 当前 beat params 合并展示 ──
const paramDraft = reactive<Record<string, any>>({})

function rebuildParamDraft() {
  for (const k of Object.keys(paramDraft)) delete paramDraft[k]
  const merged = { ...(tl.value?.params || {}), ...(curTlBeat.value?.params || {}) }
  Object.assign(paramDraft, JSON.parse(JSON.stringify(merged)))
}
watch([curId, () => tl.value], rebuildParamDraft, { immediate: true })

type ParamKind = 'asset' | 'color' | 'number' | 'text'
function inputKind(key: string, value: any): ParamKind {
  if (typeof value === 'string' && value.startsWith('../')) return 'asset'
  if (typeof value === 'string' && (/color/i.test(key) || /^#[0-9a-fA-F]{3,8}$/.test(value))) return 'color'
  if (typeof value === 'number') return 'number'
  return 'text'
}

/** ../ 相对引用的可选值：assets（web url）转回 ../ 相对路径 + 保留原值 */
function assetOptions(key: string): string[] {
  const prefix = `/outputs/studio/${tune.filmId}/`
  const opts = assets.value.map(u => '../' + (u.startsWith(prefix) ? u.slice(prefix.length) : u))
  const cur = paramDraft[key]
  if (cur && !opts.includes(cur)) opts.unshift(cur)
  return opts
}

// ── 应用并重渲本段：保存 PATCH → POST /render → 轮询 jobs ──
async function applyAndRender() {
  const b = curTlBeat.value
  if (!b || rendering.value) return
  error.value = ''
  notice.value = ''
  try {
    // 参数按归属拆分：beat 自有 key → beats/{id}；其余 → 顶层 params（字幕已由失焦保存）
    const beatParams: Record<string, any> = {}
    const topParams: Record<string, any> = {}
    for (const [k, v] of Object.entries(paramDraft)) {
      if (k in (b.params || {})) beatParams[k] = v
      else topParams[k] = v
    }
    if (Object.keys(beatParams).length) await _req('PATCH', `/beats/${b.id}`, { params: beatParams })
    if (Object.keys(topParams).length) await _req('PATCH', '/params', { params: topParams })
    const job = await _req('POST', '/render', { beat_ids: [b.id] })
    rendering.value = true
    notice.value = '正在重渲本段…'
    await pollJob(job.id)
    await load()
    if (!error.value) notice.value = '重渲完成'
  } catch (e: any) {
    error.value = e?.message || '重渲失败'
  } finally {
    rendering.value = false
  }
}

function pollJob(jobId: string): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setInterval(async () => {
      try {
        const data = await _req('GET', '/jobs')
        const job = (data.jobs || []).find((x: any) => x.id === jobId)
        if (job && (job.status === 'done' || job.status === 'error')) {
          window.clearInterval(timer)
          if (job.status === 'error') error.value = `重渲失败：${job.error || '未知原因'}`
          resolve()
        }
      } catch { /* 下一轮再试 */ }
    }, 500)
  })
}

// ── 底部：场景实时预览（零渲染热更）与导出回写 ──
async function openLivePreview() {
  error.value = ''
  try {
    const data = await _req('POST', '/preview', { action: 'start' })
    previewStarted = true
    if (data.scene_url) window.open(data.scene_url)
  } catch (e: any) {
    error.value = e?.message || '预览启动失败'
  }
}

async function stopPreview() {
  if (!previewStarted) return
  previewStarted = false
  try {
    await _req('POST', '/preview', { action: 'stop' })
  } catch { /* 面板已关，静默 */ }
}

watch(() => tune.open, (open) => {
  if (!open) stopPreview()
})
onUnmounted(stopPreview)

async function exportFilm() {
  if (exporting.value) return
  error.value = ''
  exporting.value = true
  try {
    const data = await _req('POST', '/export', { session_id: tune.sessionId })
    notice.value = `已导出新版本 v${data.version}，成片将出现在对话中`
    // 缺段可见：concat 跳过无片段 beat，不许静默出版本
    const skipped: string[] = Array.isArray(data.skipped) ? data.skipped : []
    if (skipped.length) notice.value += `（注意：${skipped.length} 段无片段被跳过：${skipped.join('、')}）`
    // G5 闭环：主聊天 SSE 流在回合结束后通常已关，后端 media_artifact_ready
    // 大概率进不了前端（只落事件历史）——这里同步派发事件，由 ChatView
    // 直接把成片写进对应消息的 agentMeta（版本条/播放器原位出现）。
    window.dispatchEvent(new CustomEvent('chat:studio-artifact', {
      detail: { sessionId: tune.sessionId, filmId: tune.filmId, url: data.video_url, version: data.version },
    }))
  } catch (e: any) {
    error.value = e?.message || '导出失败'
  } finally {
    exporting.value = false
  }
}

function onClose() {
  closeTune()
}
</script>

<template>
  <div v-if="tune.open" class="stp-panel" data-testid="tune-panel">
    <div class="stp-header">
      <span class="stp-title">微调编辑</span>
      <span class="stp-film">{{ tune.filmId }}</span>
      <button class="stp-close" title="关闭面板" @click="onClose">
        <X :size="14" />
      </button>
    </div>

    <div v-if="unsupported" class="stp-unsupported" data-testid="tune-unsupported">
      该项目不支持微调编辑
    </div>
    <div v-else-if="loading" class="stp-loading">加载中…</div>
    <template v-else-if="!unsupported">
      <!-- 上：预览播放器 -->
      <div class="stp-preview">
        <video
          v-if="fragmentSrc"
          ref="videoRef"
          :key="fragmentSrc"
          data-testid="tune-video"
          class="stp-video"
          controls
          playsinline
          preload="auto"
          :src="fragmentSrc"
          @ended="onEnded"
        />
        <div v-else class="stp-nofrag">当前 beat 暂无片段（重渲后可预览）</div>
        <p v-if="curEntry?.stale && fragmentSrc" class="stp-stale">该 beat 有改动待重渲</p>
      </div>

      <!-- 中：beat 横条（导出顺序） -->
      <div class="stp-strip">
        <div
          v-for="(b, i) in orderedEntries"
          :key="b.id"
          class="stp-cell"
          :class="{ 'is-cur': b.id === curId, 'is-nograd': !b.fragment_url }"
          data-testid="tune-beat"
          :title="`${b.title || b.id}（${b.t_start}-${b.t_end}s${b.fragment_url ? '' : '，无片段'}）`"
          @click="curId = b.id"
        >
          <img v-if="b.thumb_url" :src="b.thumb_url" class="stp-thumb" />
          <span v-else class="stp-thumb is-empty">{{ i + 1 }}</span>
          <span class="stp-cell-title">{{ b.title || b.id }}</span>
          <span class="stp-cell-ops" @click.stop>
            <button class="stp-op" :disabled="i === 0" title="上移（导出顺序）" @click="moveBeat(i, -1)">↑</button>
            <button class="stp-op" :disabled="i === orderedEntries.length - 1" title="下移（导出顺序）" @click="moveBeat(i, 1)">↓</button>
          </span>
        </div>
      </div>

      <!-- 下：属性面板 -->
      <div class="stp-props">
        <p class="stp-sec">字幕</p>
        <textarea
          v-for="seg in speechSegs"
          :key="seg.index"
          v-model="seg.text"
          class="stp-speech"
          rows="2"
          :data-testid="`tune-speech-${seg.index}`"
          @blur="saveSpeech(seg)"
        />
        <div v-if="!speechSegs.length" class="stp-dim">当前 beat 无字幕段</div>

        <p class="stp-sec">参数</p>
        <div class="stp-params">
          <label v-for="(v, k) in paramDraft" :key="k" class="stp-param">
            <span class="stp-param-key">{{ k }}</span>
            <select v-if="inputKind(String(k), v) === 'asset'" v-model="paramDraft[k]" :data-testid="`tune-param-${k}`">
              <option v-for="o in assetOptions(String(k))" :key="o" :value="o">{{ o }}</option>
            </select>
            <input
              v-else-if="inputKind(String(k), v) === 'color'"
              v-model="paramDraft[k]"
              type="color"
              :data-testid="`tune-param-${k}`"
            />
            <input
              v-else-if="inputKind(String(k), v) === 'number'"
              v-model.number="paramDraft[k]"
              type="number"
              step="any"
              :data-testid="`tune-param-${k}`"
            />
            <input v-else v-model="paramDraft[k]" type="text" :data-testid="`tune-param-${k}`" />
          </label>
        </div>
      </div>

      <!-- 底部操作 -->
      <div class="stp-footer">
        <button class="stp-btn" data-testid="tune-apply" :disabled="rendering" @click="applyAndRender">
          {{ rendering ? '渲染中…' : '应用并重渲本段' }}
        </button>
        <button class="stp-btn" data-testid="tune-live-preview" @click="openLivePreview">打开场景实时预览</button>
        <button class="stp-btn is-primary" data-testid="tune-export" :disabled="exporting" @click="exportFilm">
          {{ exporting ? '导出中…' : '导出成片' }}
        </button>
      </div>
      <p v-if="notice" class="stp-notice">{{ notice }}</p>
      <p v-if="error" class="stp-notice is-err">{{ error }}</p>
    </template>
  </div>
</template>

<style scoped>
/* 抽屉形态：与 SideSessionPanel 同语言（右上固定圆角面板），略宽高 */
.stp-panel {
  position: absolute;
  top: 12px;
  right: 16px;
  width: 380px;
  height: 560px;
  display: flex;
  flex-direction: column;
  background: var(--rl-panel-bg, #fff);
  border: 1px solid var(--rl-border, rgba(0, 0, 0, 0.08));
  border-radius: 12px;
  box-shadow: 0 8px 32px rgba(0, 0, 0, 0.12);
  z-index: 45;
  overflow-y: auto;
  padding-bottom: 12px;
}
.stp-header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--rl-border, rgba(0, 0, 0, 0.06));
  position: sticky;
  top: 0;
  background: var(--rl-panel-bg, #fff);
  z-index: 1;
}
.stp-title { font-size: 13px; font-weight: 600; }
.stp-film { font-size: 11px; color: var(--rl-text-secondary, #888); flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stp-close {
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 12px; padding: 4px 6px; border-radius: 8px;
  border: 0.5px solid var(--rl-border, rgba(0, 0, 0, 0.1)); background: transparent; cursor: pointer;
}
.stp-unsupported, .stp-loading, .stp-nofrag { padding: 24px 12px; font-size: 12px; color: var(--rl-text-secondary, #888); text-align: center; }

/* 预览 */
.stp-preview { padding: 10px 12px 4px; }
.stp-video { width: 100%; border-radius: 8px; background: #000; max-height: 180px; }
.stp-stale { margin: 6px 0 0; font-size: 11px; color: #b45309; }

/* beat 横条 */
.stp-strip {
  display: flex; gap: 8px; overflow-x: auto;
  padding: 8px 12px;
}
.stp-cell {
  flex: none; width: 84px;
  display: flex; flex-direction: column; align-items: center; gap: 4px;
  padding: 6px; border: 0.5px solid var(--rl-border, rgba(0, 0, 0, 0.1));
  border-radius: 8px; cursor: pointer; font-size: 11px;
}
.stp-cell.is-cur { border-color: #111; box-shadow: 0 0 0 1px #111; }
.stp-cell.is-nograd { opacity: 0.45; }
.stp-thumb { width: 68px; height: 40px; object-fit: cover; border-radius: 4px; background: #eee; }
.stp-thumb.is-empty { display: inline-flex; align-items: center; justify-content: center; color: #999; }
.stp-cell-title { max-width: 70px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stp-cell-ops { display: flex; gap: 4px; }
.stp-op {
  font-size: 10px; line-height: 1; padding: 2px 5px; border-radius: 4px; cursor: pointer;
  border: 0.5px solid var(--rl-border, rgba(0, 0, 0, 0.1)); background: transparent;
}
.stp-op:disabled { opacity: 0.35; cursor: default; }

/* 属性面板 */
.stp-props { padding: 4px 12px; flex: 1; }
.stp-sec { margin: 8px 0 4px; font-size: 11px; font-weight: 600; color: var(--rl-text-secondary, #666); }
.stp-speech {
  width: 100%; box-sizing: border-box; resize: vertical;
  font-size: 12px; line-height: 1.5; padding: 6px 8px;
  border: 0.5px solid var(--rl-border, rgba(0, 0, 0, 0.12)); border-radius: 6px;
  margin-bottom: 6px; background: var(--rl-bg-secondary, #fafafa);
}
.stp-params { display: flex; flex-direction: column; gap: 6px; }
.stp-param { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.stp-param-key { flex: none; width: 110px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--rl-text-secondary, #555); }
.stp-param input, .stp-param select {
  flex: 1; min-width: 0; font-size: 12px; padding: 4px 6px;
  border: 0.5px solid var(--rl-border, rgba(0, 0, 0, 0.12)); border-radius: 6px;
  background: var(--rl-bg-secondary, #fafafa);
}
.stp-param input[type='color'] { padding: 1px; height: 26px; }
.stp-dim { font-size: 11px; color: var(--rl-text-secondary, #999); }

/* 底部操作 */
.stp-footer {
  display: flex; gap: 8px; padding: 10px 12px 0;
  border-top: 1px solid var(--rl-border, rgba(0, 0, 0, 0.06));
  flex-wrap: wrap;
}
.stp-btn {
  font-size: 12px; padding: 6px 10px; border-radius: 8px; cursor: pointer;
  border: 0.5px solid var(--rl-border, rgba(0, 0, 0, 0.14)); background: transparent;
}
.stp-btn.is-primary { background: #111; color: #fff; border-color: #111; }
.stp-btn:disabled { opacity: 0.5; cursor: default; }
.stp-notice { margin: 6px 12px 0; font-size: 11px; color: #166534; }
.stp-notice.is-err { color: #b91c1c; }
</style>
