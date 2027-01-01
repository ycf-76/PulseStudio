import type { ScheduleEntry } from '@/api/schedule'
import type { TaskItemInfo } from '@/api/taskPlan'

export interface MonthCell {
  date: string
  inMonth: boolean
}

export type StatusTone = 'idle' | 'run' | 'review' | 'ok' | 'fail'

export interface StatusMeta {
  label: string
  tone: StatusTone
}

function isoDate(d: Date): string {
  const y = d.getUTCFullYear()
  const m = String(d.getUTCMonth() + 1).padStart(2, '0')
  const day = String(d.getUTCDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

/** 月网格：周一为首列，固定 42 格 */
export function monthGrid(year: number, month: number): MonthCell[] {
  const first = new Date(Date.UTC(year, month - 1, 1))
  const offset = (first.getUTCDay() + 6) % 7 // Monday-first
  const start = new Date(first.getTime() - offset * 86400000)
  const cells: MonthCell[] = []
  for (let i = 0; i < 42; i++) {
    const d = new Date(start.getTime() + i * 86400000)
    cells.push({ date: isoDate(d), inMonth: d.getUTCMonth() === month - 1 })
  }
  return cells
}

const STATUS_META: Record<string, StatusMeta> = {
  awaiting_confirmation: { label: '待确认', tone: 'review' },
  pending: { label: '待发布', tone: 'idle' },
  running: { label: '生成中', tone: 'run' },
  published: { label: '已发布', tone: 'ok' },
  failed: { label: '失败', tone: 'fail' },
  skipped: { label: '已跳过', tone: 'idle' },
  cancelled: { label: '已取消', tone: 'idle' },
}

export function statusMeta(entry: ScheduleEntry): StatusMeta {
  if (entry.kind === 'published') return STATUS_META.published
  return STATUS_META[entry.status || ''] || { label: entry.status || '未知', tone: 'idle' }
}

/** 把 schedule 的排期条目映射成 HomeView 现有 computed 可消费的 TaskItemInfo 形状 */
export function toHomeTaskItem(entry: ScheduleEntry): TaskItemInfo | null {
  if (entry.kind !== 'scheduled') return null
  const awaiting = entry.status === 'awaiting_confirmation'
  return {
    id: entry.item_id || entry.id,
    day_index: 0,
    topic: entry.topic || '',
    keyword: null,
    plan_time: `${entry.date}T${entry.time}:00+08:00`,
    status: (awaiting ? 'running' : (entry.status as TaskItemInfo['status'])),
    retry_count: 0,
    last_error: entry.error ? { reason: entry.error } : null,
    workflow_id: null,
    latest_run: {
      id: entry.id,
      status: awaiting ? 'awaiting_confirmation' : 'running',
      workflow_id: null,
      failure_reason: null,
      detail: {},
      created_at: null,
      finished_at: null,
    },
  }
}
