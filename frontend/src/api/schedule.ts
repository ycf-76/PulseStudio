import apiClient from './client'

/** 日历条目：排期条目（scheduled）或已发布记录（published） */
export interface ScheduleEntry {
  kind: 'scheduled' | 'published'
  id: string
  item_id?: string
  plan_id?: string
  platform: string
  date: string
  time: string
  topic?: string
  title?: string
  status?: string
  artifact_id?: string
  url?: string
  error?: string
  likes?: number
  collects?: number
  comments?: number
  shares?: number
}

export interface ScheduleDay {
  date: string
  items: ScheduleEntry[]
}

export interface ScheduleResponse {
  days: ScheduleDay[]
  today: ScheduleEntry[]
  upcoming: ScheduleEntry[]
}

/** GET /api/schedule：聚合排期与已发布记录（日期 YYYY-MM-DD） */
export async function getSchedule(
  start?: string,
  end?: string,
  platform?: string,
): Promise<ScheduleResponse> {
  const res = await apiClient.get('/schedule', {
    params: { start, end, platform: platform || undefined },
  })
  return res.data
}
