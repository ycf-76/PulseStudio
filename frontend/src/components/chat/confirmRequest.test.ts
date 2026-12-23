import { describe, it, expect, beforeEach } from 'vitest'
import {
  pendingConfirm,
  requestConfirmation,
  clearConfirmation,
  clearConfirmationForSession,
  setConfirmViewSession,
  type PendingConfirm,
} from './confirmRequest'
import type { ChatMessage } from './cell-types'

function makeReq(sessionId: string, kind: PendingConfirm['kind'] = 'guardian'): PendingConfirm {
  return {
    kind,
    sessionId,
    loopStatePath: `/tmp/${sessionId}.json`,
    msg: { role: 'assistant', content: '' } as ChatMessage,
    cardProps: {},
    onAction: () => {},
  }
}

describe('confirmRequest · 确认卡注册表', () => {
  beforeEach(() => {
    clearConfirmation()
    setConfirmViewSession(null)
  })

  it('每次注册分配唯一 id，同会话二次暂停也能拿到新 id（dock 卡片 :key 依赖它）', () => {
    const first = makeReq('sess-1')
    requestConfirmation(first)
    const second = makeReq('sess-1')
    requestConfirmation(second)
    expect(first.id).toBeTypeOf('number')
    expect(second.id).toBeTypeOf('number')
    expect(second.id).not.toBe(first.id)
  })

  it('同会话二次暂停覆盖旧卡时，旧卡的身份校验式清理不会误删新卡', () => {
    const first = makeReq('sess-1')
    requestConfirmation(first)
    const second = makeReq('sess-1')
    requestConfirmation(second)
    // 模拟 onAction 内同步注册了二次暂停的新卡，之后才轮到旧卡的 clear
    clearConfirmation(first)
    // pendingConfirm 是 reactive，读回的是代理对象，按 id 断言身份
    expect(pendingConfirm.req?.id).toBe(second.id)
  })

  it('视图绑定到某会话时，其他会话的确认请求不进 dock，切回去才恢复', () => {
    setConfirmViewSession('sess-A')
    requestConfirmation(makeReq('sess-B'))
    expect(pendingConfirm.req).toBeNull()
    setConfirmViewSession('sess-B')
    expect(pendingConfirm.req?.sessionId).toBe('sess-B')
  })

  it('clearConfirmationForSession 只清指定会话的卡', () => {
    requestConfirmation(makeReq('sess-A'))
    requestConfirmation(makeReq('sess-B'))
    clearConfirmationForSession('sess-A')
    expect(pendingConfirm.req?.sessionId).toBe('sess-B')
  })

  it('用 pendingConfirm.req（reactive 代理）清理也必须生效（残留死卡根因）', () => {
    requestConfirmation(makeReq('sess-A'))
    const projected = pendingConfirm.req!
    clearConfirmation(projected)
    expect(pendingConfirm.req).toBeNull()
    // 清完后重新注册不会受旧的残留影响
    requestConfirmation(makeReq('sess-A'))
    expect(pendingConfirm.req?.sessionId).toBe('sess-A')
  })

  it('clearConfirmationForSession 必须同步清掉 dock 上的代理投影', () => {
    requestConfirmation(makeReq('sess-A'))
    expect(pendingConfirm.req?.sessionId).toBe('sess-A')
    clearConfirmationForSession('sess-A')
    expect(pendingConfirm.req).toBeNull()
  })
})
