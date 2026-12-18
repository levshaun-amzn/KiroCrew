/**
 * The shared renewal settles in bounded time, and counts only the exchanges that
 * rotated the session. A read that waits on it (`readAfterRenewal`) would stay
 * pending with no message and no retry for as long as a proxy held the POST open
 * or the answer's body never ended.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { pendingRefresh, refreshOnce, REFRESH_DEADLINE_MS, sessionRotations } from './refreshOnce'

const never = <T>() => new Promise<T>(() => {})
const answer = (status: number, json: () => Promise<unknown> = async () => ({})) =>
  ({ ok: status >= 200 && status < 300, status, json } as unknown as Response)

describe('refreshOnce', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  let warn: ReturnType<typeof vi.spyOn>
  beforeEach(() => {
    vi.useFakeTimers()
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    vi.spyOn(console, 'info').mockImplementation(() => {})
    warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('settles a POST that never answers as a transient failure at its deadline, and aborts it', async () => {
    fetchMock.mockImplementation(() => never<Response>())
    const before = sessionRotations()
    const renewal = refreshOnce()
    const settled = vi.fn()
    void renewal.then(settled)

    await vi.advanceTimersByTimeAsync(REFRESH_DEADLINE_MS - 1)
    expect(settled).not.toHaveBeenCalled()
    expect(pendingRefresh()).toBe(renewal)

    await vi.advanceTimersByTimeAsync(1)
    await expect(renewal).resolves.toEqual({ ok: false, status: 0, body: null })
    expect(pendingRefresh()).toBeNull()
    expect(sessionRotations()).toBe(before)
    const init = fetchMock.mock.calls[0][1] as RequestInit
    expect(init.signal?.aborted).toBe(true)
    expect(warn).toHaveBeenCalledWith(expect.stringContaining(`no answer in ${REFRESH_DEADLINE_MS} ms`))
  })

  it('reads a rotation whose body never ends as one with no body, by the deadline', async () => {
    fetchMock.mockResolvedValue(answer(200, () => never()))
    const renewed = vi.fn()
    window.addEventListener('mc-auth-renewed', renewed)
    try {
      const before = sessionRotations()
      const renewal = refreshOnce()
      await vi.advanceTimersByTimeAsync(REFRESH_DEADLINE_MS)
      await expect(renewal).resolves.toEqual({ ok: true, status: 200, body: null })
      expect(sessionRotations()).toBe(before + 1)
      expect(renewed).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener('mc-auth-renewed', renewed)
    }
  })

  it('counts a rotation once, and a refused or failed exchange not at all', async () => {
    const before = sessionRotations()
    fetchMock.mockResolvedValueOnce(answer(200, async () => ({ session_exp: 1 })))
    await expect(refreshOnce()).resolves.toEqual({ ok: true, status: 200, body: { session_exp: 1 } })
    expect(sessionRotations()).toBe(before + 1)

    for (const status of [401, 429, 503]) {
      fetchMock.mockResolvedValueOnce(answer(status))
      await refreshOnce()
    }
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await expect(refreshOnce()).resolves.toEqual({ ok: false, status: 0, body: null })
    expect(sessionRotations()).toBe(before + 1)
    // Each exchange settled before its deadline, so no deadline is left behind.
    expect(vi.getTimerCount()).toBe(0)
  })
})
