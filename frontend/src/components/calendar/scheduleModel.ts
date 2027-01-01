import type { ScheduleEntry } from '@/api/schedule'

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
