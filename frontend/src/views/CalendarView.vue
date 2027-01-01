<template>
  <AppShell current-page="calendar">
    <main class="da-page">
      <div class="da-content-card-wrapper">
        <div class="da-content-card">
          <div class="da-topbar">
            <div class="da-topbar-main">
              <h1 class="da-topbar-title">内容日历</h1>
              <p class="da-topbar-sub">{{ monthLabel }} · {{ monthEntryCount }} 条排期与发布</p>
            </div>
            <div class="da-topbar-actions cal-actions">
              <button class="cal-btn" @click="prevMonth" title="上个月"><ChevronLeft :size="15" /></button>
              <button class="cal-btn cal-btn-text" @click="goToday">今天</button>
              <button class="cal-btn" @click="nextMonth" title="下个月"><ChevronRight :size="15" /></button>
              <select v-model="platformFilter" class="cal-select">
                <option value="">全部平台</option>
                <option v-for="(label, key) in platformLabels" :key="key" :value="key">{{ label }}</option>
              </select>
              <button class="cal-btn cal-btn-primary" @click="goTaskPlans">
                <Plus :size="14" /> 新建排期
              </button>
              <button class="cal-btn" :disabled="loading" @click="loadSchedule" title="刷新">
                <RefreshCw :size="14" :class="{ 'cal-spin': loading }" />
              </button>
            </div>
          </div>

          <div class="cal-layout">
            <section class="cal-grid-wrap">
              <div class="cal-weekdays">
                <span v-for="w in weekdays" :key="w">{{ w }}</span>
              </div>
              <div class="cal-grid">
                <button
                  v-for="cell in grid"
                  :key="cell.date"
                  class="cal-cell"
                  :class="{
                    'cal-cell-out': !cell.inMonth,
                    'cal-cell-today': cell.date === todayIso,
                    'cal-cell-active': cell.date === selectedDate,
                  }"
                  @click="selectedDate = cell.date"
                >
                  <span class="cal-cell-day">{{ Number(cell.date.slice(8, 10)) }}</span>
                  <div class="cal-cell-chips">
                    <span
                      v-for="e in (entriesByDate[cell.date] || []).slice(0, 3)"
                      :key="e.kind + e.id"
                      class="cal-chip"
                      :class="'cal-tone-' + statusMeta(e).tone"
                    >
                      {{ platformShort(e.platform) }} · {{ statusMeta(e).label }}
                    </span>
                    <span v-if="(entriesByDate[cell.date] || []).length > 3" class="cal-chip-more">
                      +{{ (entriesByDate[cell.date] || []).length - 3 }}
                    </span>
                  </div>
                </button>
              </div>
              <div v-if="!loading && monthEntryCount === 0" class="cal-month-empty">
                <p>本月暂无排期</p>
                <button class="cal-btn cal-btn-primary" @click="goTaskPlans"><Plus :size="14" /> 新建排期</button>
              </div>
            </section>

            <aside class="cal-detail">
              <div class="cal-detail-head">
                <h2>{{ selectedDate }}</h2>
                <span>{{ selectedEntries.length }} 条</span>
              </div>
              <div v-if="selectedEntries.length === 0" class="cal-detail-empty">
                当天暂无排期
              </div>
              <div v-else class="cal-detail-list">
                <article
                  v-for="e in selectedEntries"
                  :key="e.kind + e.id"
                  class="cal-row"
                  :class="'cal-row-' + statusMeta(e).tone"
                >
                  <div class="cal-row-top">
                    <span class="cal-row-time">{{ e.time }}</span>
                    <span class="cal-row-title">{{ e.topic || e.title || '未命名' }}</span>
                  </div>
                  <div class="cal-row-meta">
                    <span class="cal-row-platform">{{ platformLabel(e.platform) }}</span>
                    <span class="cal-badge" :class="'cal-tone-' + statusMeta(e).tone">{{ statusMeta(e).label }}</span>
                  </div>
                  <p v-if="e.status === 'failed' && e.error" class="cal-row-error">{{ e.error }}</p>
                  <p v-if="showMetrics(e)" class="cal-row-metrics">
                    赞 {{ e.likes || 0 }} · 藏 {{ e.collects || 0 }} · 评 {{ e.comments || 0 }}
                  </p>
                  <div class="cal-row-actions">
                    <template v-if="e.kind === 'scheduled' && e.status === 'awaiting_confirmation'">
                      <button class="cal-btn cal-btn-primary" :disabled="busyKey === rowKey(e)" @click="confirmItem(e, 'approve')">确认发布</button>
                      <button class="cal-btn" :disabled="busyKey === rowKey(e)" @click="confirmItem(e, 'reject')">打回</button>
                      <button class="cal-btn" :disabled="busyKey === rowKey(e)" @click="confirmItem(e, 'skip')">跳过</button>
                    </template>
                    <template v-else-if="e.kind === 'scheduled' && e.status === 'failed'">
                      <button class="cal-btn" :disabled="busyKey === rowKey(e)" @click="retryItem(e)">重试</button>
                    </template>
                    <template v-else-if="e.kind === 'scheduled' && e.status === 'running'">
                      <button class="cal-btn" @click="goChat">查看</button>
                    </template>
                  </div>
                </article>
              </div>
            </aside>
          </div>
        </div>
      </div>
    </main>
  </AppShell>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ChevronLeft, ChevronRight, Plus, RefreshCw } from 'lucide-vue-next'
import AppShell from '@/components/layout/AppShell.vue'
import apiClient from '@/api/client'
import { getSchedule, type ScheduleEntry } from '@/api/schedule'
import { monthGrid, statusMeta } from '@/components/calendar/scheduleModel'

const router = useRouter()

const platformLabels: Record<string, string> = {
  xiaohongshu: '小红书',
  douyin: '抖音',
  bilibili: 'B站',
  weibo: '微博',
  wechat_mp: '公众号',
  wechat: '微信',
  kuaishou: '快手',
  zhihu: '知乎',
}
const weekdays = ['一', '二', '三', '四', '五', '六', '日']

function localIso(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

const now = new Date()
const todayIso = localIso(now)
const year = ref(now.getFullYear())
const month = ref(now.getMonth() + 1)
const selectedDate = ref(todayIso)
const platformFilter = ref('')
const loading = ref(false)
const busyKey = ref('')
const entriesByDate = ref<Record<string, ScheduleEntry[]>>({})

const grid = computed(() => monthGrid(year.value, month.value))
const rangeStart = computed(() => grid.value[0].date)
const rangeEnd = computed(() => grid.value[41].date)
const monthLabel = computed(() => `${year.value} 年 ${month.value} 月`)
const selectedEntries = computed(() => entriesByDate.value[selectedDate.value] || [])
const monthEntryCount = computed(() =>
  Object.values(entriesByDate.value).reduce((sum, list) => sum + list.length, 0),
)

function platformLabel(p: string): string {
  return platformLabels[p] || p
}
function platformShort(p: string): string {
  return (platformLabels[p] || p).slice(0, 2)
}
function rowKey(e: ScheduleEntry): string {
  return `${e.kind}:${e.id}`
}
function showMetrics(e: ScheduleEntry): boolean {
  return (
    (e.kind === 'published' || e.status === 'published') &&
    (e.likes !== undefined || e.collects !== undefined || e.comments !== undefined)
  )
}

async function loadSchedule() {
  loading.value = true
  try {
    const resp = await getSchedule(rangeStart.value, rangeEnd.value, platformFilter.value || undefined)
    const map: Record<string, ScheduleEntry[]> = {}
    for (const day of resp?.days || []) {
      map[day.date] = day.items || []
    }
    entriesByDate.value = map
  } catch (e) {
    console.error('[CalendarView] load schedule error:', e)
  } finally {
    loading.value = false
  }
}

function prevMonth() {
  if (month.value === 1) {
    year.value -= 1
    month.value = 12
  } else {
    month.value -= 1
  }
  syncSelectedDate()
}
function nextMonth() {
  if (month.value === 12) {
    year.value += 1
    month.value = 1
  } else {
    month.value += 1
  }
  syncSelectedDate()
}
function goToday() {
  const d = new Date()
  year.value = d.getFullYear()
  month.value = d.getMonth() + 1
  selectedDate.value = localIso(d)
}
function syncSelectedDate() {
  const prefix = `${year.value}-${String(month.value).padStart(2, '0')}`
  if (!selectedDate.value.startsWith(prefix)) selectedDate.value = `${prefix}-01`
}

async function confirmItem(entry: ScheduleEntry, action: 'approve' | 'reject' | 'skip') {
  if (!entry.plan_id || !entry.item_id) return
  busyKey.value = rowKey(entry)
  try {
    await apiClient.post(`/task-plans/${entry.plan_id}/items/${entry.item_id}/confirm`, { action })
    await loadSchedule()
  } catch (e) {
    console.error('[CalendarView] confirm error:', e)
  } finally {
    busyKey.value = ''
  }
}
async function retryItem(entry: ScheduleEntry) {
  if (!entry.plan_id || !entry.item_id) return
  busyKey.value = rowKey(entry)
  try {
    await apiClient.post(`/task-plans/${entry.plan_id}/items/${entry.item_id}/retry`)
    await loadSchedule()
  } catch (e) {
    console.error('[CalendarView] retry error:', e)
  } finally {
    busyKey.value = ''
  }
}

function goTaskPlans() {
  router.push('/task-plans').catch(() => {})
}
function goChat() {
  router.push('/chat').catch(() => {})
}

watch([year, month, platformFilter], loadSchedule)
onMounted(loadSchedule)
</script>

<style scoped>
.cal-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.cal-btn { display: inline-flex; align-items: center; justify-content: center; gap: 4px; padding: 7px 12px; border-radius: 12px; cursor: pointer; font-size: 13px; border: 1px solid #EDEDED; background: #fff; color: #4B4B4B; transition: all .15s; white-space: nowrap; }
.cal-btn:hover { border-color: #D4D4D8; }
.cal-btn:disabled { opacity: .55; cursor: default; }
.cal-btn-primary { background: #2563EB; border-color: #2563EB; color: #fff; }
.cal-btn-primary:hover { background: #1D4ED8; border-color: #1D4ED8; }
.cal-select { padding: 7px 10px; border-radius: 12px; border: 1px solid #EDEDED; font-size: 13px; color: #4B4B4B; background: #fff; }
.cal-spin { animation: cal-spin 1s linear infinite; }
@keyframes cal-spin { to { transform: rotate(360deg); } }
.cal-layout { display: grid; grid-template-columns: minmax(0, 1fr) 360px; gap: 16px; padding: 0 24px 24px; }
@media (max-width: 1100px) { .cal-layout { grid-template-columns: 1fr; } }
.cal-weekdays { display: grid; grid-template-columns: repeat(7, 1fr); gap: 6px; margin-bottom: 6px; font-size: 12px; color: #6B7280; text-align: center; }
.cal-grid { display: grid; grid-template-columns: repeat(7, 1fr); gap: 6px; }
.cal-cell { min-height: 92px; padding: 6px; border-radius: 12px; border: 1px solid #ECEEF2; background: #fff; text-align: left; cursor: pointer; display: flex; flex-direction: column; gap: 4px; transition: border-color .15s, box-shadow .15s; }
.cal-cell:hover { border-color: #CBD5E1; }
.cal-cell-out { opacity: .45; }
.cal-cell-today .cal-cell-day { color: #2563EB; font-weight: 700; }
.cal-cell-active { border-color: #2563EB; box-shadow: 0 0 0 2px rgba(37, 99, 235, .12); }
.cal-cell-day { font-size: 12px; color: #4B4B4B; }
.cal-cell-chips { display: flex; flex-direction: column; gap: 2px; overflow: hidden; }
.cal-chip { font-size: 10px; line-height: 1.4; padding: 1px 4px; border-radius: 5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; border: 1px solid transparent; }
.cal-chip-more { font-size: 10px; color: #9CA3AF; }
.cal-tone-idle { background: #F3F4F6; color: #4B5563; border-color: #E5E7EB; }
.cal-tone-run { background: #EFF6FF; color: #2563EB; border-color: #BFDBFE; }
.cal-tone-review { background: #FFFBEB; color: #B45309; border-color: #FDE68A; }
.cal-tone-ok { background: #ECFDF5; color: #047857; border-color: #A7F3D0; }
.cal-tone-fail { background: #FEF2F2; color: #B91C1C; border-color: #FECACA; }
.cal-month-empty { display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 28px 0; color: #9A9A9A; font-size: 13px; }
.cal-detail { border: 1px solid #ECEEF2; border-radius: 14px; background: #fff; padding: 14px; display: flex; flex-direction: column; gap: 10px; max-height: 620px; overflow-y: auto; }
.cal-detail-head { display: flex; align-items: baseline; justify-content: space-between; }
.cal-detail-head h2 { font-size: 15px; font-weight: 600; color: #1F2937; margin: 0; }
.cal-detail-head span { font-size: 12px; color: #9CA3AF; }
.cal-detail-empty { color: #9CA3AF; font-size: 13px; padding: 24px 0; text-align: center; }
.cal-detail-list { display: flex; flex-direction: column; gap: 10px; }
.cal-row { border: 1px solid #ECEEF2; border-radius: 12px; padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; }
.cal-row-top { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.cal-row-time { font-size: 12px; color: #6B7280; font-variant-numeric: tabular-nums; flex-shrink: 0; }
.cal-row-title { font-size: 13px; color: #1F2937; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cal-row-meta { display: flex; align-items: center; gap: 6px; }
.cal-row-platform { font-size: 11px; color: #6B7280; }
.cal-badge { font-size: 11px; padding: 1px 8px; border-radius: 999px; border: 1px solid transparent; }
.cal-row-error { font-size: 11px; color: #B91C1C; margin: 0; }
.cal-row-metrics { font-size: 11px; color: #6B7280; margin: 0; }
.cal-row-actions { display: flex; gap: 6px; flex-wrap: wrap; }
.cal-row-actions:empty { display: none; }
</style>
