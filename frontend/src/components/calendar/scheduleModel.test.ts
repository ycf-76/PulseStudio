// frontend/src/components/calendar/scheduleModel.test.ts
import { describe, expect, it } from 'vitest'
import { monthGrid, statusMeta } from './scheduleModel'

describe('monthGrid', () => {
  it('returns 42 cells starting Monday and covers February 2027', () => {
    const cells = monthGrid(2027, 2)
    expect(cells).toHaveLength(42)
    expect(cells[0].date).toBe('2027-02-01') // 2027-02-01 是周一
    expect(cells[0].inMonth).toBe(true)
    expect(cells[41].date).toBe('2027-03-14')
    expect(cells.find(c => c.date === '2027-02-28')?.inMonth).toBe(true)
  })
})

describe('statusMeta', () => {
  it('maps awaiting_confirmation and failed', () => {
    expect(statusMeta({ status: 'awaiting_confirmation' } as any)).toEqual({ label: '待确认', tone: 'review' })
    expect(statusMeta({ status: 'failed' } as any)).toEqual({ label: '失败', tone: 'fail' })
    expect(statusMeta({ status: 'published' } as any).tone).toBe('ok')
  })
})

import { toHomeTaskItem } from './scheduleModel'

describe('toHomeTaskItem', () => {
  it('maps scheduled awaiting_confirmation to running row with latest_run awaiting', () => {
    const row = toHomeTaskItem({
      kind: 'scheduled', id: 'i1', item_id: 'i1', plan_id: 'p1', platform: 'xiaohongshu',
      date: '2027-01-01', time: '09:00', topic: '早八', status: 'awaiting_confirmation',
    } as any)
    expect(row).not.toBeNull()
    expect(row!.plan_time).toBe('2027-01-01T09:00:00+08:00')
    expect(row!.status).toBe('running')
    expect(row!.latest_run?.status).toBe('awaiting_confirmation')
  })
  it('returns null for published entries', () => {
    expect(toHomeTaskItem({ kind: 'published', id: 'p', platform: 'douyin', date: '2027-01-01', time: '09:00' } as any)).toBeNull()
  })
})
