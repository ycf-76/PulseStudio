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
