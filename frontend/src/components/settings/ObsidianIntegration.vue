<template>
  <div>
    <!-- 连接状态 -->
    <div style="background:#F9FAFB;border-radius:14px;padding:14px 16px;margin-bottom:16px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <div>
          <h3 style="margin:0 0 4px;color:#1A1A1A;font-size:14px;font-weight:500;">Obsidian 知识库同步</h3>
          <p style="margin:0;color:#6B7280;font-size:12px;">
            通过 Local REST API 插件把已发布作品与收藏选题沉淀进你的 vault，T+7 复盘数据自动回写。
          </p>
        </div>
        <span :style="{
          fontSize: '12px',
          padding: '3px 10px',
          borderRadius: '999px',
          background: cfg.has_api_key ? (cfg.enabled ? '#DCFCE7' : '#F3F4F6') : '#FEE2E2',
          color: cfg.has_api_key ? (cfg.enabled ? '#166534' : '#6B7280') : '#991B1B',
          whiteSpace: 'nowrap',
        }">
          {{ cfg.has_api_key ? (cfg.enabled ? '已启用' : '未启用') : '未配置 Key' }}
        </span>
      </div>
      <div style="display:flex;gap:8px;margin-top:10px;align-items:center;">
        <button :disabled="testing || !cfg.has_api_key" @click="onTest"
          style="padding:6px 14px;border:1px solid #E5E7EB;background:#FFFFFF;color:#3B6CF6;font-size:13px;cursor:pointer;border-radius:10px;">
          {{ testing ? '测试中…' : '测试连接' }}
        </button>
        <button :disabled="syncing || !cfg.has_api_key" @click="onSync"
          style="padding:6px 14px;border:1px solid #E5E7EB;background:#FFFFFF;color:#3B6CF6;font-size:13px;cursor:pointer;border-radius:10px;">
          {{ syncing ? '同步中…' : '立即同步' }}
        </button>
        <span v-if="testResult" :style="{ fontSize: '12px', color: testResult.ok ? '#16A34A' : '#DC2626' }">
          {{ testResult.detail }}
        </span>
        <span v-if="syncResult" style="font-size:12px;color:#6B7280;">
          共 {{ syncResult.total }} 条 · 成功 {{ syncResult.synced }} · 失败 {{ syncResult.failed }}
        </span>
      </div>
    </div>

    <!-- 配置表单 -->
    <div style="display:flex;flex-direction:column;gap:12px;">
      <div style="background:#F9FAFB;border-radius:14px;padding:14px 16px;">
        <label style="display:flex;justify-content:space-between;align-items:center;cursor:pointer;">
          <span style="font-size:13px;font-weight:500;color:var(--rl-text-2);">启用同步</span>
          <input type="checkbox" v-model="form.enabled" style="accent-color:#3B6CF6;width:16px;height:16px;" />
        </label>
      </div>

      <div style="background:#F9FAFB;border-radius:14px;padding:14px 16px;display:flex;flex-direction:column;gap:10px;">
        <div style="display:flex;flex-direction:column;gap:4px;">
          <label style="font-size:13px;font-weight:500;color:var(--rl-text-2);">Local REST API 地址</label>
          <input v-model="form.base_url" placeholder="https://127.0.0.1:27124 或 http://127.0.0.1:27123"
            style="padding:8px 10px;border:1px solid #E5E7EB;border-radius:8px;font-size:13px;outline:none;" />
          <label style="display:flex;align-items:center;gap:6px;cursor:pointer;margin-top:2px;">
            <input type="checkbox" v-model="form.insecure" style="accent-color:#3B6CF6;" />
            <span style="font-size:12px;color:#9CA3AF;">使用 Insecure 模式（http 27123 端口）</span>
          </label>
        </div>

        <div style="display:flex;flex-direction:column;gap:4px;">
          <label style="font-size:13px;font-weight:500;color:var(--rl-text-2);">API Key {{ cfg.has_api_key ? '（已保存，留空不修改）' : '' }}</label>
          <input v-model="apiKeyInput" type="password" placeholder="Obsidian 插件设置页显示的 Key"
            style="padding:8px 10px;border:1px solid #E5E7EB;border-radius:8px;font-size:13px;outline:none;" />
        </div>

        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
          <div style="display:flex;flex-direction:column;gap:4px;">
            <label style="font-size:12px;color:var(--rl-text-2);">作品目录</label>
            <input v-model="form.works_dir" style="padding:8px 10px;border:1px solid #E5E7EB;border-radius:8px;font-size:13px;outline:none;" />
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;">
            <label style="font-size:12px;color:var(--rl-text-2);">选题目录</label>
            <input v-model="form.topics_dir" style="padding:8px 10px;border:1px solid #E5E7EB;border-radius:8px;font-size:13px;outline:none;" />
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;">
            <label style="font-size:12px;color:var(--rl-text-2);">复盘目录</label>
            <input v-model="form.review_dir" style="padding:8px 10px;border:1px solid #E5E7EB;border-radius:8px;font-size:13px;outline:none;" />
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;">
            <label style="font-size:12px;color:var(--rl-text-2);">附件目录</label>
            <input v-model="form.attachments_dir" style="padding:8px 10px;border:1px solid #E5E7EB;border-radius:8px;font-size:13px;outline:none;" />
          </div>
        </div>

        <div style="display:flex;gap:8px;align-items:center;margin-top:4px;">
          <button :disabled="saving" @click="onSave"
            style="padding:7px 16px;border:none;background:#3B6CF6;color:#FFFFFF;font-size:13px;cursor:pointer;border-radius:10px;">
            {{ saving ? '保存中…' : '保存配置' }}
          </button>
          <span v-if="saveMsg" :style="{ fontSize: '12px', color: saveOk ? '#16A34A' : '#DC2626' }">{{ saveMsg }}</span>
        </div>
      </div>

      <!-- 最近同步记录 -->
      <div v-if="records.length" style="background:#F9FAFB;border-radius:14px;padding:14px 16px;">
        <h4 style="margin:0 0 8px;color:#1A1A1A;font-size:13px;font-weight:500;">最近同步记录</h4>
        <div style="display:flex;flex-direction:column;gap:6px;max-height:220px;overflow-y:auto;">
          <div v-for="r in records" :key="r.pulse_id"
            style="display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12px;">
            <span style="color:#6B7280;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;">{{ r.note_path }}</span>
            <span :style="{ color: r.status === 'synced' ? '#16A34A' : '#DC2626', whiteSpace: 'nowrap' }">
              {{ r.status === 'synced' ? '已同步' : '失败' }}
            </span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import {
  fetchObsidianConfig,
  saveObsidianConfig,
  testObsidianConnection,
  triggerObsidianSync,
  fetchObsidianRecords,
  type ObsidianConfig,
  type ObsidianSyncRecord,
} from '@/api/obsidian'

const cfg = reactive<ObsidianConfig>({
  enabled: false,
  base_url: 'https://127.0.0.1:27124',
  insecure: false,
  works_dir: 'PulseStudio/作品',
  topics_dir: 'PulseStudio/选题',
  review_dir: 'PulseStudio/复盘',
  attachments_dir: 'PulseStudio/附件',
  ingest_dir: null,
  has_api_key: false,
})

const form = reactive({
  enabled: false,
  base_url: 'https://127.0.0.1:27124',
  insecure: false,
  works_dir: 'PulseStudio/作品',
  topics_dir: 'PulseStudio/选题',
  review_dir: 'PulseStudio/复盘',
  attachments_dir: 'PulseStudio/附件',
})
const apiKeyInput = ref('')
const testing = ref(false)
const syncing = ref(false)
const saving = ref(false)
const testResult = ref<{ ok: boolean; detail: string } | null>(null)
const syncResult = ref<{ total: number; synced: number; failed: number } | null>(null)
const saveMsg = ref('')
const saveOk = ref(false)
const records = ref<ObsidianSyncRecord[]>([])

function applyConfig(data: ObsidianConfig) {
  Object.assign(cfg, data)
  form.enabled = data.enabled
  form.base_url = data.base_url
  form.insecure = data.insecure
  form.works_dir = data.works_dir
  form.topics_dir = data.topics_dir
  form.review_dir = data.review_dir
  form.attachments_dir = data.attachments_dir
}

onMounted(async () => {
  try {
    const data = await fetchObsidianConfig()
    applyConfig(data)
    records.value = await fetchObsidianRecords()
  } catch (e) {
    console.error('[ObsidianIntegration] load failed:', e)
  }
})

async function onSave() {
  saving.value = true
  saveMsg.value = ''
  try {
    const payload: Record<string, unknown> = { ...form }
    if (apiKeyInput.value.trim()) payload.api_key = apiKeyInput.value.trim()
    const data = await saveObsidianConfig(payload as never)
    applyConfig(data)
    apiKeyInput.value = ''
    saveOk.value = true
    saveMsg.value = '已保存'
  } catch (e: any) {
    saveOk.value = false
    saveMsg.value = e?.response?.data?.detail || '保存失败'
  } finally {
    saving.value = false
  }
}

async function onTest() {
  testing.value = true
  testResult.value = null
  try {
    testResult.value = await testObsidianConnection()
  } catch (e: any) {
    testResult.value = { ok: false, detail: e?.response?.data?.detail || '请求失败' }
  } finally {
    testing.value = false
  }
}

async function onSync() {
  syncing.value = true
  syncResult.value = null
  try {
    syncResult.value = await triggerObsidianSync()
    records.value = await fetchObsidianRecords()
  } catch (e: any) {
    console.error('[ObsidianIntegration] sync failed:', e)
  } finally {
    syncing.value = false
  }
}
</script>
