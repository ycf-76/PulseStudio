/**
 * StudioTunePanel 抽屉编辑器单测（计划 Task 10）：
 * 三段结构——预览播放器（@ended 跳下一段）/ beat 横条 / 属性面板（字幕失焦保存、
 * 参数动态表单、应用并重渲轮询）+ 底部导出与实时预览。
 * fetch 全 mock（authFetch 透传全局 fetch），契约对齐 Task 8 路由。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick } from 'vue'
import StudioTunePanel from './StudioTunePanel.vue'
import { openTune, closeTune } from './useStudioTune'

// ── 后端 mock（Task 8 契约） ─────────────────────────────
interface Call { method: string; url: string; body: any }
let calls: Call[] = []
let jobsResponses: any[] = []
let projectStatus = 200
let projectOrder: string[] | undefined

function projectPayload() {
  const tl: any = {
      canvas: { w: 320, h: 180 },
      fps: 12,
      duration: 7,
      params: { title_color: '#FF0000', bg_image: '../assets/gen/bg.png', speed: 1.2, subtitle: '你好' },
      beats: [
        { id: 'b1', title: '开场', t_start: 0, t_end: 2.4, params: { accent: '#00FF00' } },
        { id: 'b2', title: '中段', t_start: 2.4, t_end: 4.8, params: {} },
        { id: 'b3', title: '结尾', t_start: 4.8, t_end: 7, params: {} },
      ],
      speech: [
        { start: 0, end: 2, text: '第一句' },
        { start: 2.5, end: 4.6, text: '第二句' },
      ],
  }
  if (projectOrder) tl.order = projectOrder
  return {
    film_id: 'f1',
    timeline: tl,
    beats: [
      { id: 'b1', title: '开场', t_start: 0, t_end: 2.4, params: { accent: '#00FF00' }, fragment_url: '/outputs/studio/f1/beats/beat_b1.mp4', thumb_url: '/outputs/studio/f1/beats/beat_b1.jpg', stale: false },
      { id: 'b2', title: '中段', t_start: 2.4, t_end: 4.8, params: {}, fragment_url: null, thumb_url: null, stale: true },
      { id: 'b3', title: '结尾', t_start: 4.8, t_end: 7, params: {}, fragment_url: '/outputs/studio/f1/beats/beat_b3.mp4', thumb_url: null, stale: false },
    ],
    assets: ['/outputs/studio/f1/assets/gen/bg.png'],
    jobs: [],
  }
}

function jsonResponse(obj: any, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => obj }
}

beforeEach(() => {
  calls = []
  jobsResponses = []
  projectStatus = 200
  projectOrder = undefined
  closeTune()
  vi.stubGlobal('fetch', vi.fn(async (input: any, init?: any) => {
    const url = String(input)
    const method = (init?.method || 'GET').toUpperCase()
    let body: any = undefined
    if (init?.body) {
      try { body = JSON.parse(init.body) } catch { body = init.body }
    }
    calls.push({ method, url, body })
    if (url.endsWith('/jobs') && method === 'GET') {
      const job = jobsResponses.length
        ? jobsResponses.shift()
        : { id: 'j1', status: 'done', beat_ids: ['b1'], error: null }
      return jsonResponse({ jobs: [job] })
    }
    if (url.includes('/projects/f1') && method === 'GET') {
      return jsonResponse(projectPayload(), projectStatus)
    }
    if (url.endsWith('/render')) return jsonResponse({ id: 'j1', status: 'queued' })
    if (url.endsWith('/export')) return jsonResponse({ version: 2, video_url: '/outputs/studio/f1/exports/v2/final.mp4' })
    if (url.endsWith('/preview')) return jsonResponse({ scene_url: 'http://127.0.0.1:8901/scene/' })
    if (
      url.endsWith('/speech') || url.endsWith('/params') || url.endsWith('/order') ||
      /\/beats\/b\d+$/.test(url)
    ) return jsonResponse({ timeline: {} })
    return jsonResponse({ detail: 'not found' }, 404)
  }))
})

async function mountPanel() {
  openTune('f1', 's1')
  const wrapper = mount(StudioTunePanel)
  await flushPromises()
  return wrapper
}

describe('StudioTunePanel（微调抽屉编辑器）', () => {
  it('打开面板 → 渲染 beat 格与预览播放器（src 指向当前 beat 片段）', async () => {
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="tune-panel"]').exists()).toBe(true)
    const cells = wrapper.findAll('[data-testid="tune-beat"]')
    expect(cells.length).toBe(3)
    const video = wrapper.find('[data-testid="tune-video"]')
    expect(video.exists()).toBe(true)
    expect(video.attributes('src')).toContain('/outputs/studio/f1/beats/beat_b1.mp4')
    wrapper.unmount()
  })

  it('预览播完 @ended → 自动切到下一个有片段的 beat（跳过无片段）', async () => {
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="tune-video"]').attributes('src')).toContain('beat_b1')
    await wrapper.find('[data-testid="tune-video"]').trigger('ended')
    await nextTick()
    expect(wrapper.find('[data-testid="tune-video"]').attributes('src')).toContain('beat_b3')
    wrapper.unmount()
  })

  it('字幕 textarea 失焦 → PATCH /speech 携带 {index, text}', async () => {
    const wrapper = await mountPanel()
    const ta = wrapper.find('[data-testid="tune-speech-0"]')
    expect(ta.exists()).toBe(true)
    await ta.setValue('第一句改好了')
    await ta.trigger('blur')
    const call = calls.find(c => c.method === 'PATCH' && c.url.endsWith('/speech'))
    expect(call).toBeTruthy()
    expect(call!.body).toEqual({ index: 0, text: '第一句改好了' })
    wrapper.unmount()
  })

  it('应用并重渲 → 先 PATCH 后 POST /render，轮询 jobs 至 done 后片段刷新', async () => {
    const wrapper = await mountPanel()
    jobsResponses = [
      { id: 'j1', status: 'running', beat_ids: ['b1'], error: null },
      { id: 'j1', status: 'done', beat_ids: ['b1'], error: null },
    ]
    const before = wrapper.find('[data-testid="tune-video"]').attributes('src')
    // 改一个顶层参数触发 PATCH /params
    await wrapper.find('[data-testid="tune-param-subtitle"]').setValue('参数已改')
    vi.useFakeTimers()
    await wrapper.find('[data-testid="tune-apply"]').trigger('click')
    await flushPromises()
    const renderIdx = calls.findIndex(c => c.method === 'POST' && c.url.endsWith('/render'))
    expect(renderIdx).toBeGreaterThan(-1)
    const patchIdx = calls.findIndex(c => c.method === 'PATCH' && c.url.endsWith('/params'))
    expect(patchIdx).toBeGreaterThan(-1)
    expect(patchIdx).toBeLessThan(renderIdx)
    // 轮询：第一次 running → 第二次 done
    await vi.advanceTimersByTimeAsync(500)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(500)
    await flushPromises()
    vi.useRealTimers()
    const after = wrapper.find('[data-testid="tune-video"]').attributes('src')
    expect(after).toBeTruthy()
    expect(after).not.toBe(before)
    wrapper.unmount()
  })

  it('导出成片 → POST /export 且 body 携带 session_id；成功后派发 chat:studio-artifact 落卡事件', async () => {
    const dispSpy = vi.spyOn(window, 'dispatchEvent')
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="tune-export"]').trigger('click')
    await flushPromises()
    const call = calls.find(c => c.method === 'POST' && c.url.endsWith('/export'))
    expect(call).toBeTruthy()
    expect(call!.body).toEqual({ session_id: 's1' })
    expect(wrapper.text()).toContain('v2')
    expect(dispSpy).toHaveBeenCalledWith(expect.objectContaining({ type: 'chat:studio-artifact' }))
    dispSpy.mockRestore()
    wrapper.unmount()
  })

  it('↑↓ 改导出顺序 → POST /order 按显示顺序取格（order 与 beats 数组序不一致也不移错）', async () => {
    projectOrder = ['b3', 'b1', 'b2']
    const wrapper = await mountPanel()
    const cells = wrapper.findAll('[data-testid="tune-beat"]')
    expect(cells.length).toBe(3)
    // 第一格是 b3，点「下移」→ order 变 [b1, b3, b2]
    const btns = cells[0].findAll('button')
    await btns[1].trigger('click')
    await flushPromises()
    const call = calls.find(c => c.method === 'POST' && c.url.endsWith('/order'))
    expect(call).toBeTruthy()
    expect(call!.body).toEqual({ order: ['b1', 'b3', 'b2'] })
    wrapper.unmount()
  })

  it('打开场景实时预览 → POST /preview start 后 window.open(scene_url)；关面板 → stop', async () => {
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="tune-live-preview"]').trigger('click')
    await flushPromises()
    const call = calls.find(c => c.method === 'POST' && c.url.endsWith('/preview'))
    expect(call?.body).toEqual({ action: 'start' })
    expect(openSpy).toHaveBeenCalledWith('http://127.0.0.1:8901/scene/')
    closeTune()
    await flushPromises()
    const stop = calls.find(c => c.method === 'POST' && c.url.endsWith('/preview') && c.body?.action === 'stop')
    expect(stop).toBeTruthy()
    openSpy.mockRestore()
    wrapper.unmount()
  })

  it('项目 404 → 显示「不支持微调编辑」提示且不出操作入口', async () => {
    projectStatus = 404
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="tune-unsupported"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="tune-export"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
