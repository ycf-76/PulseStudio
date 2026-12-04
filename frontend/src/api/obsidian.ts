// Obsidian 集成 API：配置读写（API Key 永不回传，仅 has_api_key 布尔）、连接测试、手动同步、同步记录
import apiClient from './client'

export interface ObsidianConfig {
  enabled: boolean
  base_url: string
  insecure: boolean
  works_dir: string
  topics_dir: string
  review_dir: string
  attachments_dir: string
  ingest_dir: string | null
  has_api_key: boolean
}

export interface ObsidianSyncCounts {
  total: number
  synced: number
  failed: number
}

export interface ObsidianSyncRecord {
  pulse_id: string
  note_type: string
  note_path: string
  status: string
  last_error: string | null
  last_synced_at: string | null
}

export async function fetchObsidianConfig(): Promise<ObsidianConfig> {
  const res: any = await apiClient.get('/obsidian/config')
  return (res?.data ?? res) as ObsidianConfig
}

export async function saveObsidianConfig(payload: Partial<ObsidianConfig> & { api_key?: string }): Promise<ObsidianConfig> {
  const res: any = await apiClient.put('/obsidian/config', payload)
  return (res?.data ?? res) as ObsidianConfig
}

export async function testObsidianConnection(): Promise<{ ok: boolean; detail: string }> {
  const res: any = await apiClient.post('/obsidian/test')
  return (res?.data ?? res) as { ok: boolean; detail: string }
}

export async function triggerObsidianSync(rangeDays?: number): Promise<ObsidianSyncCounts> {
  const res: any = await apiClient.post('/obsidian/sync', { range_days: rangeDays ?? null })
  return (res?.data ?? res) as ObsidianSyncCounts
}

export async function fetchObsidianRecords(limit = 50): Promise<ObsidianSyncRecord[]> {
  const res: any = await apiClient.get('/obsidian/records', { params: { limit } })
  return (res?.data ?? res) as ObsidianSyncRecord[]
}
