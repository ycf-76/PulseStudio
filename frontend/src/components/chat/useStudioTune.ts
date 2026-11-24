/**
 * 微调编辑抽屉的全局单例状态（计划 Task 10）：
 * VideoTaskCard「微调编辑」入口 emit tune(filmId) → openTune(filmId, sessionId)
 * → ChatView 常驻挂载的 StudioTunePanel 打开右侧抽屉。
 * 模块级 reactive：跨组件共享、无 store 依赖（面板是唯一消费者，不值得进 pinia）。
 */
import { reactive } from 'vue'

export interface StudioTuneState {
  open: boolean
  filmId: string
  /** 主聊天会话 id：导出成片时带上，media_artifact_ready 经它回写主聊天流 */
  sessionId: string
}

const state = reactive<StudioTuneState>({ open: false, filmId: '', sessionId: '' })

export function useStudioTune(): StudioTuneState {
  return state
}

export function openTune(filmId: string, sessionId: string) {
  state.filmId = filmId
  state.sessionId = sessionId
  state.open = true
}

export function closeTune() {
  state.open = false
}
